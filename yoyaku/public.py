"""お客様向けの Web 予約（ログイン不要）。"""
import re
from datetime import date, datetime, timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy import func

from . import settings
from .clock import now, today
from .models import ACTIVE_STATUSES, Customer, Menu, Reservation, Staff, db
from .notify import notify_customer, notify_shop
from .services import available_slots

bp = Blueprint("public", __name__, url_prefix="/book")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9\-() ]{8,18}[0-9]$")
STRIP_DAYS = 7
MAX_FUTURE_PER_EMAIL = 5


# ---------------------------------------------------------------- helpers

def _public_menus():
    return (Menu.query.filter_by(active=True, public=True)
            .order_by(Menu.sort_order, Menu.id).all())


def _public_staff():
    return (Staff.query.filter_by(active=True, public=True)
            .order_by(Staff.sort_order, Staff.id).all())


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _choice():
    """URL の menu_id / staff_id を確かめる。staff は None なら指名なし。"""
    menu = db.session.get(Menu, _int(request.values.get("menu_id")) or 0)
    if menu is None or not (menu.active and menu.public):
        return None, None, False
    staff_id = _int(request.values.get("staff_id"))
    staff = None
    if staff_id:
        staff = db.session.get(Staff, staff_id)
        if staff is None or not (staff.active and staff.public):
            return menu, None, False
    return menu, staff, True


def _window(s):
    """予約を受け付ける期間: (最初の日時, 最後の日の翌日)。"""
    earliest = now() + timedelta(hours=max(0, s["lead_hours"]))
    last_day = today() + timedelta(days=max(1, s["max_days"]))
    return earliest, last_day + timedelta(days=1)


def _slots(menu, staff, day_from, day_to, s):
    earliest, window_end = _window(s)
    day_from = max(day_from, earliest.date())
    day_to = min(day_to, window_end)
    candidates = [staff] if staff else _public_staff()
    return available_slots(
        menu, candidates, day_from, day_to,
        interval_min=s["slot_interval"], earliest=earliest,
    )


def _normalize_name(name: str) -> str:
    return re.sub(r"\s+", "", name)


def _find_or_create_customer(name, kana, phone, email):
    """同じ名前で、メールか電話が一致するお客様がいればその人にする。"""
    key = _normalize_name(name)
    candidates = Customer.query.filter(
        (func.lower(Customer.email) == email.lower()) | (Customer.phone == phone)
    ).all()
    for c in candidates:
        if _normalize_name(c.name) == key:
            if not c.email:
                c.email = email
            if not c.phone:
                c.phone = phone
            if not c.kana and kana:
                c.kana = kana
            return c
    c = Customer(name=name, kana=kana, phone=phone, email=email)
    db.session.add(c)
    return c


@bp.before_request
def _enabled():
    if request.endpoint == "public.booking_status" or request.endpoint == "public.booking_cancel":
        return None  # 受付を止めても、予約済みの確認・キャンセルはできるようにする
    if not settings.get("booking_enabled"):
        return render_template("public/closed.html", s=settings.get_all()), 503
    return None


# ---------------------------------------------------------------- pages

@bp.route("/")
def booking_start():
    s = settings.get_all()
    return render_template(
        "public/start.html", s=s, menus=_public_menus(), staff_list=_public_staff(),
        selected_menu=request.args.get("menu_id", ""),
        selected_staff=request.args.get("staff_id", ""),
    )


@bp.route("/slots")
def booking_slots():
    s = settings.get_all()
    menu, staff, ok = _choice()
    if not ok:
        flash("メニューを選んでください。", "error")
        return redirect(url_for("public.booking_start"))

    earliest, window_end = _window(s)
    first_day = earliest.date()
    try:
        week_start = date.fromisoformat(request.args.get("week") or request.args.get("date", ""))
    except ValueError:
        week_start = first_day
    week_start = max(first_day, week_start)
    week_end = week_start + timedelta(days=STRIP_DAYS)

    slots = _slots(menu, staff, week_start, week_end, s)
    try:
        selected = date.fromisoformat(request.args.get("date", ""))
    except ValueError:
        selected = min(slots) if slots else week_start
    if not (week_start <= selected < week_end):
        selected = min(slots) if slots else week_start

    days = [week_start + timedelta(days=i) for i in range(STRIP_DAYS)]
    days = [d for d in days if d < window_end]
    prev_week = week_start - timedelta(days=STRIP_DAYS)
    return render_template(
        "public/slots.html", s=s, menu=menu, staff=staff,
        days=days, slots=slots, selected=selected,
        prev_week=max(prev_week, first_day) if week_start > first_day else None,
        next_week=week_end if week_end < window_end else None,
    )


@bp.route("/form", methods=["GET", "POST"])
def booking_form():
    s = settings.get_all()
    menu, staff, ok = _choice()
    try:
        start_at = datetime.fromisoformat(request.values.get("start", ""))
    except ValueError:
        start_at = None
    if not ok or start_at is None:
        flash("もう一度、メニューと日時を選んでください。", "error")
        return redirect(url_for("public.booking_start"))

    def slot_free_staff():
        day_slots = _slots(menu, staff, start_at.date(), start_at.date() + timedelta(days=1), s)
        for st, free in day_slots.get(start_at.date(), []):
            if st == start_at:
                return free
        return []

    if not slot_free_staff():
        flash("その時間は予約が埋まったか、予約できない時間です。別の時間を選んでください。", "error")
        return redirect(url_for("public.booking_slots", menu_id=menu.id,
                                staff_id=staff.id if staff else "", date=start_at.date()))

    form = request.form if request.method == "POST" else {}
    if request.method == "POST":
        name = form.get("name", "").strip()
        kana = form.get("kana", "").strip()
        phone = form.get("phone", "").strip()
        email = form.get("email", "").strip()
        note = form.get("note", "").strip()
        errors = []
        if form.get("website"):  # ロボット除け（人には見えない欄）
            abort(400)
        if not name or len(name) > 100:
            errors.append("お名前を入力してください。")
        if len(kana) > 100:
            errors.append("フリガナが長すぎます。")
        if not PHONE_RE.match(phone):
            errors.append("電話番号を正しく入力してください。")
        if not EMAIL_RE.match(email) or len(email) > 255:
            errors.append("メールアドレスを正しく入力してください。")
        if email and form.get("email_confirm", "").strip() != email:
            errors.append("確認用のメールアドレスが一致しません。")
        if len(note) > 1000:
            errors.append("ご要望は 1000 文字以内で入力してください。")
        if not errors:
            future = (Reservation.query.join(Customer)
                      .filter(func.lower(Customer.email) == email.lower(),
                              Reservation.status.in_(ACTIVE_STATUSES),
                              Reservation.start_at >= now()).count())
            if future >= MAX_FUTURE_PER_EMAIL:
                errors.append("ご予約の数が上限に達しています。お店に直接お問い合わせください。")

        if not errors:
            # 同時に同じ枠が取られないよう、担当者の行をロックしてから空きを確かめ直す
            candidates = [staff] if staff else _public_staff()
            (Staff.query.filter(Staff.id.in_([c.id for c in candidates]))
             .with_for_update().all())
            free = slot_free_staff()
            if not free:
                db.session.rollback()
                flash("申し訳ありません。その時間はたった今埋まりました。別の時間を選んでください。", "error")
                return redirect(url_for("public.booking_slots", menu_id=menu.id,
                                        staff_id=staff.id if staff else "", date=start_at.date()))
            customer = _find_or_create_customer(name, kana, phone, email)
            r = Reservation(
                customer=customer, staff=free[0], menu=menu,
                start_at=start_at, end_at=start_at + timedelta(minutes=menu.duration_min),
                status="tentative" if s["booking_requires_approval"] else "confirmed",
                price=menu.price, note=note, source="web",
            )
            r.ensure_token()
            db.session.add(r)
            db.session.commit()
            notify_customer("received", r)
            notify_shop("shop_new", r)
            return redirect(url_for("public.booking_status", token=r.public_token, done=1))
        for e in errors:
            flash(e, "error")

    return render_template(
        "public/form.html", s=s, menu=menu, staff=staff, start_at=start_at,
        end_at=start_at + timedelta(minutes=menu.duration_min), form=form,
    ), (400 if request.method == "POST" else 200)


def _get_by_token(token):
    if len(token) < 16:
        abort(404)
    r = Reservation.query.filter_by(public_token=token).first()
    if r is None:
        abort(404)
    return r


def _can_cancel(r, s):
    return (r.status in ("tentative", "confirmed")
            and r.start_at - now() >= timedelta(hours=max(0, s["cancel_hours"])))


@bp.route("/r/<token>")
def booking_status(token):
    s = settings.get_all()
    r = _get_by_token(token)
    return render_template(
        "public/status.html", s=s, r=r, can_cancel=_can_cancel(r, s),
        done=request.args.get("done") == "1",
    )


@bp.route("/r/<token>/cancel", methods=["POST"])
def booking_cancel(token):
    s = settings.get_all()
    r = _get_by_token(token)
    if not _can_cancel(r, s):
        flash("このご予約は Web からはキャンセルできません。お店にご連絡ください。", "error")
        return redirect(url_for("public.booking_status", token=token))
    r.status = "cancelled"
    db.session.commit()
    notify_customer("cancelled", r)
    notify_shop("shop_cancelled", r)
    flash("ご予約をキャンセルしました。", "success")
    return redirect(url_for("public.booking_status", token=token))
