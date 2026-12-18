"""画面とルーティング。"""
import calendar as pycal
from datetime import date, datetime, time, timedelta
from functools import wraps

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import or_

from .models import (
    ACTIVE_STATUSES,
    STATUSES,
    WEEKDAYS,
    BusinessHour,
    Customer,
    Holiday,
    Menu,
    NotificationLog,
    Reservation,
    Staff,
    User,
    db,
)
from . import notify, settings
from .clock import now, today
from .services import business_hours_for, validate_reservation

bp = Blueprint("main", __name__)


# ---------------------------------------------------------------- helpers

def current_user():
    uid = session.get("user_id")
    return db.session.get(User, uid) if uid else None


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if user is None or not user.is_admin:
            abort(403)
        return view(*args, **kwargs)

    return wrapper


def parse_date(value, default=None):
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return default


def parse_time(value):
    try:
        return datetime.strptime(value, "%H:%M").time()
    except (TypeError, ValueError):
        return None


def parse_int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def get_or_404(model, ident):
    obj = db.session.get(model, ident)
    if obj is None:
        abort(404)
    return obj


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return url_for("main.index")


def reservations_between(start: date, end: date, include_cancelled=False):
    """[start, end) の日付範囲の予約。"""
    q = Reservation.query.filter(
        Reservation.start_at >= datetime.combine(start, time.min),
        Reservation.start_at < datetime.combine(end, time.min),
    )
    if not include_cancelled:
        q = q.filter(Reservation.status.in_(ACTIVE_STATUSES))
    return q.order_by(Reservation.start_at).all()


@bp.app_template_filter("yen")
def yen(value):
    return f"¥{value:,}"


@bp.app_template_filter("wd")
def weekday_label(d):
    return WEEKDAYS[d.weekday()]


@bp.app_template_global()
def status_list():
    return STATUSES


# ---------------------------------------------------------------- auth

@bp.route("/setup", methods=["GET", "POST"])
def setup():
    """最初の管理者を作る（ユーザーが 1 人もいないときだけ）。"""
    if db.session.query(User.id).first() is not None:
        return redirect(url_for("main.login"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        display_name = request.form.get("display_name", "").strip() or username
        password = request.form.get("password", "")
        if not username or len(password) < 8:
            flash("ユーザー名と 8 文字以上のパスワードを入力してください。", "error")
        else:
            user = User(username=username, display_name=display_name, is_admin=True)
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            session.clear()
            session["user_id"] = user.id
            flash("管理者を作成しました。まずメニューと担当者を登録してください。", "success")
            return redirect(url_for("main.settings_menus"))
    return render_template("setup.html")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        user = User.query.filter_by(username=request.form.get("username", "").strip()).first()
        if user and user.check_password(request.form.get("password", "")):
            session.clear()
            session["user_id"] = user.id
            return redirect(safe_next(request.args.get("next")))
        flash("ユーザー名またはパスワードが違います。", "error")
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("main.login"))


# ---------------------------------------------------------------- calendar

@bp.route("/")
def index():
    return redirect(url_for("main.calendar_day"))


SLOT_MIN = 30
PX_PER_MIN = 1.6


@bp.route("/calendar/day")
def calendar_day():
    day = parse_date(request.args.get("date"), today())
    staff_list = Staff.query.filter_by(active=True).order_by(Staff.sort_order, Staff.id).all()
    hours = business_hours_for(day)
    reservations = reservations_between(day, day + timedelta(days=1))

    # 表示範囲: 営業時間（休みの日は全担当の予約に合わせ、なければ 9-18）
    if hours:
        start_t, end_t = hours
    else:
        start_t, end_t = time(9, 0), time(18, 0)
    start_min = start_t.hour * 60 + start_t.minute
    end_min = end_t.hour * 60 + end_t.minute
    for r in reservations:
        start_min = min(start_min, r.start_at.hour * 60 + r.start_at.minute)
        end_min = max(end_min, r.end_at.hour * 60 + r.end_at.minute)
    start_min -= start_min % SLOT_MIN
    if end_min % SLOT_MIN:
        end_min += SLOT_MIN - end_min % SLOT_MIN

    slots = [
        f"{m // 60:02d}:{m % 60:02d}" for m in range(start_min, end_min, SLOT_MIN)
    ]
    columns = []
    for s in staff_list:
        items = []
        for r in reservations:
            if r.staff_id != s.id:
                continue
            top = (r.start_at.hour * 60 + r.start_at.minute - start_min) * PX_PER_MIN
            height = (r.end_at - r.start_at).total_seconds() / 60 * PX_PER_MIN
            items.append({"r": r, "top": top, "height": height})
        columns.append({"staff": s, "items": items})

    return render_template(
        "calendar_day.html",
        day=day,
        hours=hours,
        slots=slots,
        slot_px=SLOT_MIN * PX_PER_MIN,
        columns=columns,
        total=len(reservations),
        holiday=Holiday.query.filter_by(date=day).first(),
        prev_day=day - timedelta(days=1),
        next_day=day + timedelta(days=1),
        today=today(),
    )


@bp.route("/calendar/week")
def calendar_week():
    base = parse_date(request.args.get("date"), today())
    start = base - timedelta(days=base.weekday())
    days = [start + timedelta(days=i) for i in range(7)]
    by_day = {d: [] for d in days}
    for r in reservations_between(start, start + timedelta(days=7)):
        by_day[r.start_at.date()].append(r)
    closed = {d: business_hours_for(d) is None for d in days}
    return render_template(
        "calendar_week.html",
        days=days,
        by_day=by_day,
        closed=closed,
        prev_week=start - timedelta(days=7),
        next_week=start + timedelta(days=7),
        today=today(),
    )


@bp.route("/calendar/month")
def calendar_month():
    base = parse_date(request.args.get("date"), today())
    first = base.replace(day=1)
    weeks = pycal.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
    grid_start, grid_end = weeks[0][0], weeks[-1][-1] + timedelta(days=1)
    by_day = {}
    for r in reservations_between(grid_start, grid_end):
        by_day.setdefault(r.start_at.date(), []).append(r)
    closed = {d: business_hours_for(d) is None for w in weeks for d in w}
    prev_month = (first - timedelta(days=1)).replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    return render_template(
        "calendar_month.html",
        first=first,
        weeks=weeks,
        by_day=by_day,
        closed=closed,
        weekdays=WEEKDAYS,
        prev_month=prev_month,
        next_month=next_month,
        today=today(),
    )


# ---------------------------------------------------------------- reservations

@bp.route("/reservations")
def reservation_list():
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    date_from = parse_date(request.args.get("from"))
    date_to = parse_date(request.args.get("to"))
    staff_id = parse_int(request.args.get("staff_id"))

    query = Reservation.query.join(Customer)
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(Customer.name.ilike(like), Customer.kana.ilike(like),
                Customer.phone.ilike(like), Reservation.note.ilike(like))
        )
    if status:
        query = query.filter(Reservation.status == status)
    if staff_id:
        query = query.filter(Reservation.staff_id == staff_id)
    if date_from:
        query = query.filter(Reservation.start_at >= datetime.combine(date_from, time.min))
    if date_to:
        query = query.filter(
            Reservation.start_at < datetime.combine(date_to + timedelta(days=1), time.min)
        )
    if not (q or status or date_from or date_to or staff_id):
        # 何も指定がなければ今日以降
        query = query.filter(Reservation.start_at >= datetime.combine(today(), time.min))
    reservations = query.order_by(Reservation.start_at).limit(500).all()
    return render_template(
        "reservation_list.html",
        reservations=reservations,
        staff_list=Staff.query.order_by(Staff.sort_order, Staff.id).all(),
        args=request.args,
    )


def _flash_mail(log):
    if log is None:
        return
    flash(notify.result_message(log), "success" if log.status == "sent" else "error")


def _reservation_form_context(reservation=None, form=None):
    return {
        "reservation": reservation,
        "form": form or {},
        "customers": Customer.query.order_by(Customer.kana, Customer.name).all(),
        "staff_list": Staff.query.filter_by(active=True).order_by(Staff.sort_order, Staff.id).all(),
        "menus": Menu.query.filter_by(active=True).order_by(Menu.sort_order, Menu.id).all(),
    }


def _save_reservation(reservation):
    """フォームの内容を検証して保存する。エラーがあれば一覧を返す。"""
    f = request.form
    errors = []

    customer = None
    customer_id = parse_int(f.get("customer_id"))
    new_name = f.get("new_customer_name", "").strip()
    if customer_id:
        customer = db.session.get(Customer, customer_id)
    elif new_name:
        customer = Customer(
            name=new_name,
            kana=f.get("new_customer_kana", "").strip(),
            phone=f.get("new_customer_phone", "").strip(),
            email=f.get("new_customer_email", "").strip(),
        )
    if customer is None:
        errors.append("お客様を選ぶか、新しいお客様の名前を入力してください。")

    staff = db.session.get(Staff, parse_int(f.get("staff_id"), 0))
    if staff is None:
        errors.append("担当者を選んでください。")
    menu = db.session.get(Menu, parse_int(f.get("menu_id"), 0))
    if menu is None:
        errors.append("メニューを選んでください。")

    day = parse_date(f.get("date"))
    start_t = parse_time(f.get("start_time"))
    duration = parse_int(f.get("duration_min"))
    if day is None or start_t is None:
        errors.append("日付と開始時刻を入力してください。")
    if duration is None or duration <= 0:
        errors.append("所要時間（分）を正しく入力してください。")
    price = parse_int(f.get("price"), menu.price if menu else 0)
    if price is None or price < 0:
        errors.append("料金を正しく入力してください。")

    status = f.get("status", "confirmed")
    if status not in dict(STATUSES):
        errors.append("ステータスが不正です。")

    if errors:
        return errors

    start_at = datetime.combine(day, start_t)
    end_at = start_at + timedelta(minutes=duration)
    errors = validate_reservation(
        staff.id, start_at, end_at, status, exclude_id=reservation.id
    )
    if errors and not (f.get("force") and current_user().is_admin):
        return errors

    if customer.id is None:
        db.session.add(customer)
    reservation.customer = customer
    reservation.staff = staff
    reservation.menu = menu
    reservation.start_at = start_at
    reservation.end_at = end_at
    reservation.status = status
    reservation.price = price
    reservation.note = f.get("note", "").strip()
    if reservation.id is None:
        db.session.add(reservation)
    db.session.commit()
    return []


@bp.route("/reservations/new", methods=["GET", "POST"])
def reservation_new():
    if request.method == "POST":
        reservation = Reservation()
        errors = _save_reservation(reservation)
        if not errors:
            flash("予約を登録しました。", "success")
            if request.form.get("notify") == "1" and reservation.status in ("tentative", "confirmed"):
                _flash_mail(notify.notify_customer("received", reservation))
            return redirect(url_for("main.calendar_day", date=reservation.start_at.date()))
        db.session.rollback()
        for e in errors:
            flash(e, "error")
        return render_template(
            "reservation_form.html", show_force=True,
            **_reservation_form_context(form=request.form),
        ), 400

    form = {
        "date": request.args.get("date", today().isoformat()),
        "start_time": request.args.get("time", ""),
        "staff_id": request.args.get("staff_id", ""),
        "customer_id": request.args.get("customer_id", ""),
        "status": "confirmed",
        "notify": "1",
    }
    return render_template("reservation_form.html", **_reservation_form_context(form=form))


@bp.route("/reservations/<int:rid>")
def reservation_detail(rid):
    r = get_or_404(Reservation, rid)
    logs = (NotificationLog.query.filter_by(reservation_id=rid)
            .order_by(NotificationLog.created_at.desc()).all())
    return render_template(
        "reservation_detail.html", r=r, logs=logs, event_labels=notify.EVENT_LABELS,
        public_url=notify.public_url(r) if r.public_token else "",
    )


@bp.route("/reservations/<int:rid>/edit", methods=["GET", "POST"])
def reservation_edit(rid):
    reservation = get_or_404(Reservation, rid)
    if request.method == "POST":
        before = (reservation.start_at, reservation.end_at, reservation.staff_id,
                  reservation.menu_id)
        errors = _save_reservation(reservation)
        if not errors:
            flash("予約を更新しました。", "success")
            after = (reservation.start_at, reservation.end_at, reservation.staff_id,
                     reservation.menu_id)
            if (before != after and request.form.get("notify") == "1"
                    and reservation.status in ("tentative", "confirmed")):
                reservation.reminder_sent_at = None
                db.session.commit()
                _flash_mail(notify.notify_customer("changed", reservation))
            return redirect(url_for("main.reservation_detail", rid=rid))
        db.session.rollback()
        for e in errors:
            flash(e, "error")
        return render_template(
            "reservation_form.html", show_force=True,
            **_reservation_form_context(reservation, request.form),
        ), 400

    form = {
        "customer_id": str(reservation.customer_id),
        "staff_id": str(reservation.staff_id),
        "menu_id": str(reservation.menu_id),
        "date": reservation.start_at.date().isoformat(),
        "start_time": reservation.start_at.strftime("%H:%M"),
        "duration_min": int((reservation.end_at - reservation.start_at).total_seconds() // 60),
        "price": reservation.price,
        "status": reservation.status,
        "note": reservation.note,
        "notify": "1",
    }
    return render_template(
        "reservation_form.html", **_reservation_form_context(reservation, form)
    )


@bp.route("/reservations/<int:rid>/status", methods=["POST"])
def reservation_status(rid):
    reservation = get_or_404(Reservation, rid)
    status = request.form.get("status")
    if status not in dict(STATUSES):
        abort(400)
    errors = validate_reservation(
        reservation.staff_id, reservation.start_at, reservation.end_at, status,
        exclude_id=reservation.id,
    )
    # 取り消し→復活のときだけ重複を確認する（営業時間の変更で過去の予約が弾かれないように）
    conflicts = [e for e in errors if "予約が入っています" in e]
    if reservation.status not in ACTIVE_STATUSES and conflicts:
        for e in conflicts:
            flash(e, "error")
    else:
        old = reservation.status
        reservation.status = status
        db.session.commit()
        flash(f"ステータスを「{reservation.status_label}」にしました。", "success")
        if request.form.get("notify") == "1":
            event = None
            if old == "tentative" and status == "confirmed":
                event = "confirmed"
            elif old in ("tentative", "confirmed") and status == "cancelled":
                event = "cancelled"
            if event:
                _flash_mail(notify.notify_customer(event, reservation))
    return redirect(safe_next(request.form.get("next")) if request.form.get("next")
                    else url_for("main.reservation_detail", rid=rid))


@bp.route("/reservations/<int:rid>/delete", methods=["POST"])
@admin_required
def reservation_delete(rid):
    reservation = get_or_404(Reservation, rid)
    day = reservation.start_at.date()
    db.session.delete(reservation)
    db.session.commit()
    flash("予約を削除しました。", "success")
    return redirect(url_for("main.calendar_day", date=day))


# ---------------------------------------------------------------- customers

@bp.route("/customers")
def customer_list():
    q = request.args.get("q", "").strip()
    query = Customer.query
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(Customer.name.ilike(like), Customer.kana.ilike(like),
                Customer.phone.ilike(like), Customer.email.ilike(like))
        )
    customers = query.order_by(Customer.kana, Customer.name).limit(500).all()
    return render_template("customer_list.html", customers=customers, q=q)


def _fill_customer(customer):
    f = request.form
    name = f.get("name", "").strip()
    if not name:
        return ["名前を入力してください。"]
    customer.name = name
    customer.kana = f.get("kana", "").strip()
    customer.phone = f.get("phone", "").strip()
    customer.email = f.get("email", "").strip()
    customer.note = f.get("note", "").strip()
    return []


@bp.route("/customers/new", methods=["GET", "POST"])
def customer_new():
    customer = Customer()
    if request.method == "POST":
        errors = _fill_customer(customer)
        if not errors:
            db.session.add(customer)
            db.session.commit()
            flash("お客様を登録しました。", "success")
            return redirect(url_for("main.customer_detail", cid=customer.id))
        for e in errors:
            flash(e, "error")
    return render_template("customer_form.html", customer=customer)


@bp.route("/customers/<int:cid>")
def customer_detail(cid):
    customer = get_or_404(Customer, cid)
    visits = sum(1 for r in customer.reservations if r.status == "visited")
    no_shows = sum(1 for r in customer.reservations if r.status == "no_show")
    return render_template(
        "customer_detail.html", customer=customer, visits=visits, no_shows=no_shows,
        now=now(),
    )


@bp.route("/customers/<int:cid>/edit", methods=["GET", "POST"])
def customer_edit(cid):
    customer = get_or_404(Customer, cid)
    if request.method == "POST":
        errors = _fill_customer(customer)
        if not errors:
            db.session.commit()
            flash("お客様の情報を更新しました。", "success")
            return redirect(url_for("main.customer_detail", cid=cid))
        db.session.rollback()
        for e in errors:
            flash(e, "error")
    return render_template("customer_form.html", customer=customer)


# ---------------------------------------------------------------- settings

@bp.route("/settings/menus", methods=["GET", "POST"])
def settings_menus():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        duration = parse_int(request.form.get("duration_min"))
        price = parse_int(request.form.get("price"), 0)
        if not name or not duration or duration <= 0 or price is None or price < 0:
            flash("メニュー名・所要時間・料金を正しく入力してください。", "error")
        else:
            db.session.add(Menu(
                name=name, duration_min=duration, price=price,
                sort_order=parse_int(request.form.get("sort_order"), 0),
                description=request.form.get("description", "").strip(),
            ))
            db.session.commit()
            flash("メニューを追加しました。", "success")
        return redirect(url_for("main.settings_menus"))
    menus = Menu.query.order_by(Menu.sort_order, Menu.id).all()
    return render_template("settings_menus.html", menus=menus)


@bp.route("/settings/menus/<int:mid>", methods=["POST"])
def settings_menu_update(mid):
    menu = get_or_404(Menu, mid)
    name = request.form.get("name", "").strip()
    duration = parse_int(request.form.get("duration_min"))
    price = parse_int(request.form.get("price"))
    if not name or not duration or duration <= 0 or price is None or price < 0:
        flash("メニュー名・所要時間・料金を正しく入力してください。", "error")
    else:
        menu.name = name
        menu.duration_min = duration
        menu.price = price
        menu.sort_order = parse_int(request.form.get("sort_order"), 0)
        menu.active = request.form.get("active") == "1"
        menu.public = request.form.get("public") == "1"
        menu.description = request.form.get("description", "").strip()
        db.session.commit()
        flash("メニューを更新しました。", "success")
    return redirect(url_for("main.settings_menus"))


@bp.route("/settings/staff", methods=["GET", "POST"])
def settings_staff():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        if not name:
            flash("名前を入力してください。", "error")
        else:
            db.session.add(Staff(name=name, sort_order=parse_int(request.form.get("sort_order"), 0)))
            db.session.commit()
            flash("担当者を追加しました。", "success")
        return redirect(url_for("main.settings_staff"))
    staff_list = Staff.query.order_by(Staff.sort_order, Staff.id).all()
    return render_template("settings_staff.html", staff_list=staff_list)


@bp.route("/settings/staff/<int:sid>", methods=["POST"])
def settings_staff_update(sid):
    staff = get_or_404(Staff, sid)
    name = request.form.get("name", "").strip()
    if not name:
        flash("名前を入力してください。", "error")
    else:
        staff.name = name
        staff.sort_order = parse_int(request.form.get("sort_order"), 0)
        staff.active = request.form.get("active") == "1"
        staff.public = request.form.get("public") == "1"
        db.session.commit()
        flash("担当者を更新しました。", "success")
    return redirect(url_for("main.settings_staff"))


@bp.route("/settings/hours", methods=["GET", "POST"])
def settings_hours():
    hours = {bh.weekday: bh for bh in BusinessHour.query.all()}
    if request.method == "POST":
        errors = []
        for wd in range(7):
            bh = hours[wd]
            closed = request.form.get(f"closed_{wd}") == "1"
            open_t = parse_time(request.form.get(f"open_{wd}"))
            close_t = parse_time(request.form.get(f"close_{wd}"))
            if not closed and (open_t is None or close_t is None or open_t >= close_t):
                errors.append(f"{WEEKDAYS[wd]}曜日の営業時間を正しく入力してください。")
                continue
            bh.closed = closed
            if open_t and close_t:
                bh.open_time, bh.close_time = open_t, close_t
        if errors:
            db.session.rollback()
            for e in errors:
                flash(e, "error")
        else:
            db.session.commit()
            flash("営業時間を保存しました。", "success")
        return redirect(url_for("main.settings_hours"))

    holidays = Holiday.query.filter(Holiday.date >= today()).order_by(Holiday.date).all()
    return render_template(
        "settings_hours.html",
        hours=[hours[wd] for wd in range(7)],
        weekdays=WEEKDAYS,
        holidays=holidays,
    )


@bp.route("/settings/holidays", methods=["POST"])
def settings_holiday_add():
    day = parse_date(request.form.get("date"))
    if day is None:
        flash("日付を入力してください。", "error")
    elif Holiday.query.filter_by(date=day).first():
        flash("その日はすでに休業日です。", "error")
    else:
        db.session.add(Holiday(date=day, note=request.form.get("note", "").strip()))
        db.session.commit()
        n = len(reservations_between(day, day + timedelta(days=1)))
        msg = f"{day:%Y/%m/%d} を休業日にしました。"
        if n:
            msg += f"この日には予約が {n} 件あります。確認してください。"
        flash(msg, "success" if not n else "error")
    return redirect(url_for("main.settings_hours"))


@bp.route("/settings/holidays/<int:hid>/delete", methods=["POST"])
def settings_holiday_delete(hid):
    db.session.delete(get_or_404(Holiday, hid))
    db.session.commit()
    flash("休業日を取り消しました。", "success")
    return redirect(url_for("main.settings_hours"))


@bp.route("/settings/users", methods=["GET", "POST"])
@admin_required
def settings_users():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not username or len(password) < 8:
            flash("ユーザー名と 8 文字以上のパスワードを入力してください。", "error")
        elif User.query.filter_by(username=username).first():
            flash("そのユーザー名は使われています。", "error")
        else:
            user = User(
                username=username,
                display_name=request.form.get("display_name", "").strip() or username,
                is_admin=request.form.get("is_admin") == "1",
            )
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            flash("ユーザーを追加しました。", "success")
        return redirect(url_for("main.settings_users"))
    return render_template("settings_users.html", users=User.query.order_by(User.id).all())


@bp.route("/settings/users/<int:uid>/password", methods=["POST"])
@admin_required
def settings_user_password(uid):
    user = get_or_404(User, uid)
    password = request.form.get("password", "")
    if len(password) < 8:
        flash("パスワードは 8 文字以上にしてください。", "error")
    else:
        user.set_password(password)
        db.session.commit()
        flash(f"{user.display_name} さんのパスワードを変更しました。", "success")
    return redirect(url_for("main.settings_users"))


@bp.route("/settings/users/<int:uid>/delete", methods=["POST"])
@admin_required
def settings_user_delete(uid):
    user = get_or_404(User, uid)
    if user.id == current_user().id:
        flash("自分自身は削除できません。", "error")
    else:
        db.session.delete(user)
        db.session.commit()
        flash("ユーザーを削除しました。", "success")
    return redirect(url_for("main.settings_users"))


@bp.route("/account/password", methods=["GET", "POST"])
def account_password():
    user = current_user()
    if request.method == "POST":
        if not user.check_password(request.form.get("current", "")):
            flash("今のパスワードが違います。", "error")
        elif len(request.form.get("password", "")) < 8:
            flash("新しいパスワードは 8 文字以上にしてください。", "error")
        else:
            user.set_password(request.form["password"])
            db.session.commit()
            flash("パスワードを変更しました。", "success")
            return redirect(url_for("main.index"))
    return render_template("account_password.html")


# ---------------------------------------------------------------- Web 予約・通知の設定

def _bounded_int(name, low, high, errors, label):
    value = parse_int(request.form.get(name))
    if value is None or not (low <= value <= high):
        errors.append(f"{label}は {low}〜{high} の数で入力してください。")
    return value


@bp.route("/settings/booking", methods=["GET", "POST"])
@admin_required
def settings_booking():
    if request.method == "POST":
        f = request.form
        errors = []
        values = {
            "shop_name": f.get("shop_name", "").strip() or "予約",
            "shop_phone": f.get("shop_phone", "").strip(),
            "shop_address": f.get("shop_address", "").strip(),
            "booking_enabled": f.get("booking_enabled") == "1",
            "booking_requires_approval": f.get("booking_requires_approval") == "1",
            "booking_message": f.get("booking_message", "").strip(),
            "slot_interval": _bounded_int("slot_interval", 5, 240, errors, "開始時刻の間隔"),
            "lead_hours": _bounded_int("lead_hours", 0, 720, errors, "受付の締め切り"),
            "max_days": _bounded_int("max_days", 1, 365, errors, "受付期間"),
            "cancel_hours": _bounded_int("cancel_hours", 0, 720, errors, "キャンセルの締め切り"),
            "notify_customer": f.get("notify_customer") == "1",
            "notify_email": f.get("notify_email", "").strip(),
            "reminder_enabled": f.get("reminder_enabled") == "1",
            "reminder_hour": _bounded_int("reminder_hour", 0, 23, errors, "リマインドの時刻"),
        }
        if values["notify_email"] and "@" not in values["notify_email"]:
            errors.append("お店の通知先メールアドレスを正しく入力してください。")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template(
                "settings_booking.html", s={**settings.get_all(), **values},
                mail_ready=notify.mail_configured(),
            ), 400
        settings.set_many(values)
        flash("Web予約・通知の設定を保存しました。", "success")
        return redirect(url_for("main.settings_booking"))
    return render_template(
        "settings_booking.html", s=settings.get_all(), mail_ready=notify.mail_configured(),
    )


@bp.route("/settings/booking/test-mail", methods=["POST"])
@admin_required
def settings_test_mail():
    to = request.form.get("to", "").strip()
    if "@" not in to:
        flash("送り先のメールアドレスを入力してください。", "error")
    else:
        subject, _, body = render_template("mail/test.txt", s=settings.get_all()).strip().partition("\n")
        log = notify.send_mail(to, subject.removeprefix("件名:").strip(), body.strip() + "\n", "test")
        _flash_mail(log)
    return redirect(url_for("main.settings_booking"))


@bp.route("/settings/notifications")
def settings_notifications():
    page = max(1, parse_int(request.args.get("page"), 1))
    per = 50
    q = NotificationLog.query.order_by(NotificationLog.created_at.desc(), NotificationLog.id.desc())
    status = request.args.get("status", "")
    if status:
        q = q.filter(NotificationLog.status == status)
    logs = q.offset((page - 1) * per).limit(per + 1).all()
    return render_template(
        "settings_notifications.html", logs=logs[:per], has_next=len(logs) > per, page=page,
        status=status, event_labels=notify.EVENT_LABELS, mail_ready=notify.mail_configured(),
    )


@bp.route("/settings/notifications/<int:nid>")
def settings_notification_detail(nid):
    return render_template(
        "settings_notification_detail.html", l=get_or_404(NotificationLog, nid),
        event_labels=notify.EVENT_LABELS,
    )
