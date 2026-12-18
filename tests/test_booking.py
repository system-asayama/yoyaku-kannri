"""Web 予約・メール通知・リマインドのテスト。"""
import sqlite3
from datetime import datetime, time, timedelta

from yoyaku import create_app, settings
from yoyaku.clock import now, today
from yoyaku.models import Customer, Menu, NotificationLog, Reservation, Staff, db
from yoyaku.reminders import send_due_reminders
from yoyaku.services import available_slots


def enable_booking(app, **extra):
    with app.app_context():
        settings.set_many({"booking_enabled": True, "notify_email": "shop@example.com",
                           "lead_hours": 0, **extra})


def book(client, day, start="10:00", staff_id="", **extra):
    data = {
        "menu_id": "1", "staff_id": str(staff_id), "start": f"{day.isoformat()}T{start}",
        "name": "田中 一郎", "kana": "タナカ イチロウ", "phone": "080-1234-5678",
        "email": "ichiro@example.com", "email_confirm": "ichiro@example.com", "note": "初めてです",
    }
    data.update(extra)
    return client.post("/book/form", data=data)


def add_reservation(app, day, start=time(10, 0), staff_id=1, status="confirmed", minutes=60):
    with app.app_context():
        s = datetime.combine(day, start)
        r = Reservation(customer_id=1, staff_id=staff_id, menu_id=1, start_at=s,
                        end_at=s + timedelta(minutes=minutes), status=status, price=4000)
        db.session.add(r)
        db.session.commit()
        return r.id


def test_closed_by_default(client):
    res = client.get("/book/")
    assert res.status_code == 503
    assert "受け付けていません" in res.get_data(as_text=True)


def test_public_pages_need_no_login(client, app, day):
    enable_booking(app)
    assert client.get("/book/").status_code == 200
    res = client.get(f"/book/slots?menu_id=1&date={day.isoformat()}")
    assert res.status_code == 200
    assert "10:00" in res.get_data(as_text=True)
    # 管理画面は引き続きログインが必要
    assert client.get("/calendar/day").status_code == 302


def test_full_web_booking_flow(client, app, day, outbox):
    enable_booking(app)
    res = book(client, day)
    assert res.status_code == 302
    assert "/book/r/" in res.headers["Location"]
    with app.app_context():
        r = Reservation.query.one()
        assert r.source == "web" and r.status == "tentative"
        assert r.customer.email == "ichiro@example.com"
        token = r.public_token
    assert [m["to"] for m in outbox] == ["ichiro@example.com", "shop@example.com"]
    assert "確定前" in outbox[0]["subject"]
    assert f"/book/r/{token}" in outbox[0]["body"]
    assert "要確認" in outbox[1]["subject"]

    page = client.get(f"/book/r/{token}").get_data(as_text=True)
    assert "キャンセルする" in page

    # 埋まった枠は表示されない（担当者 2 人なので 1 人ぶん残る）
    assert client.get(f"/book/slots?menu_id=1&staff_id=1&date={day}").get_data(as_text=True).count('>10:00<') == 0

    res = client.post(f"/book/r/{token}/cancel")
    assert res.status_code == 302
    with app.app_context():
        assert Reservation.query.one().status == "cancelled"
    assert outbox[-2]["subject"].endswith("キャンセルしました")
    assert outbox[-1]["to"] == "shop@example.com"


def test_auto_confirm_setting(client, app, day, outbox):
    enable_booking(app, booking_requires_approval=False)
    book(client, day)
    with app.app_context():
        assert Reservation.query.one().status == "confirmed"
    assert "確定しました" in outbox[0]["subject"]


def test_no_preference_assigns_free_staff(client, app, day):
    enable_booking(app)
    add_reservation(app, day, staff_id=1)
    assert book(client, day).status_code == 302
    with app.app_context():
        web = Reservation.query.filter_by(source="web").one()
        assert web.staff_id == 2
    # 2 人とも埋まったら予約できない
    res = book(client, day, email="x@example.com", email_confirm="x@example.com")
    assert res.status_code == 302 and "/book/slots" in res.headers["Location"]
    with app.app_context():
        assert Reservation.query.count() == 2


def test_existing_customer_is_reused(client, app, day):
    enable_booking(app)
    book(client, day, name="山田　花子", phone="090-1111-2222",
         email="other@example.com", email_confirm="other@example.com")
    with app.app_context():
        assert Customer.query.count() == 1
        assert Reservation.query.one().customer_id == 1


def test_validation_and_honeypot(client, app, day):
    enable_booking(app)
    res = book(client, day, email_confirm="typo@example.com", phone="abc")
    assert res.status_code == 400
    html = res.get_data(as_text=True)
    assert "一致しません" in html and "電話番号" in html
    assert book(client, day, website="http://spam").status_code == 400
    with app.app_context():
        assert Reservation.query.count() == 0


def test_outside_hours_and_window_rejected(client, app, day):
    enable_booking(app, max_days=3)
    res = book(client, day)  # 7 日後は受付期間外
    assert res.status_code == 302 and "/book/slots" in res.headers["Location"]
    enable_booking(app, max_days=60)
    res = book(client, day, start="18:30")  # 19:30 終了で営業時間外
    assert "/book/slots" in res.headers["Location"]


def test_hidden_menu_and_staff(client, app, day):
    enable_booking(app)
    with app.app_context():
        db.session.get(Menu, 2).public = False
        db.session.get(Staff, 2).public = False
        db.session.commit()
    html = client.get("/book/").get_data(as_text=True)
    assert "カット" in html and "カラー" not in html
    assert client.get("/book/slots?menu_id=2").status_code == 302
    book(client, day)
    with app.app_context():
        assert Reservation.query.one().staff_id == 1


def test_available_slots_respects_lead_time(app, day):
    with app.app_context():
        menu = db.session.get(Menu, 1)
        staff = Staff.query.all()
        earliest = datetime.combine(day, time(15, 0))
        slots = available_slots(menu, staff, day, day + timedelta(days=1),
                                interval_min=30, earliest=earliest)
        times = [s.strftime("%H:%M") for s, _ in slots[day]]
        assert times[0] == "15:00" and times[-1] == "18:00"


def test_cancel_deadline(client, app, outbox):
    enable_booking(app, cancel_hours=48)
    soon = today() + timedelta(days=1)
    rid = add_reservation(app, soon, start=time(18, 0))
    with app.app_context():
        r = db.session.get(Reservation, rid)
        token = r.ensure_token()
        db.session.commit()
    assert "キャンセルする" not in client.get(f"/book/r/{token}").get_data(as_text=True)
    client.post(f"/book/r/{token}/cancel")
    with app.app_context():
        assert db.session.get(Reservation, rid).status == "confirmed"
    assert client.get("/book/r/short").status_code == 404
    assert client.get("/book/r/" + "x" * 32).status_code == 404


def test_staff_confirm_sends_mail(admin_client, app, day, outbox):
    rid = add_reservation(app, day, status="tentative")
    admin_client.post(f"/reservations/{rid}/status", data={"status": "confirmed", "notify": "1"})
    assert len(outbox) == 1 and "確定しました" in outbox[0]["subject"]
    assert outbox[0]["to"] == "hanako@example.com"
    # 通知しない指定ならメールなし
    admin_client.post(f"/reservations/{rid}/status", data={"status": "cancelled"})
    assert len(outbox) == 1
    html = admin_client.get(f"/reservations/{rid}").get_data(as_text=True)
    assert "予約確定" in html  # 通知履歴


def test_staff_create_and_change_send_mail(admin_client, app, day, outbox):
    base = {"customer_id": "1", "staff_id": "1", "menu_id": "1", "date": day.isoformat(),
            "start_time": "10:00", "duration_min": "60", "price": "", "status": "confirmed",
            "note": "", "notify": "1"}
    admin_client.post("/reservations/new", data=base)
    assert "確定しました" in outbox[-1]["subject"]
    # 時間を変えたら変更メール
    admin_client.post("/reservations/1/edit", data={**base, "start_time": "13:00"})
    assert "変更" in outbox[-1]["subject"] and "13:00" in outbox[-1]["body"]
    # メモだけの変更では送らない
    n = len(outbox)
    admin_client.post("/reservations/1/edit", data={**base, "start_time": "13:00", "note": "メモ"})
    assert len(outbox) == n


def test_reminders(app, outbox):
    tomorrow = today() + timedelta(days=1)
    add_reservation(app, tomorrow, start=time(11, 0))
    add_reservation(app, tomorrow, start=time(14, 0), status="tentative")  # 仮予約には送らない
    with app.app_context():
        morning = datetime.combine(today(), time(8, 0))
        assert send_due_reminders(morning) == 0  # 10 時前
        noon = datetime.combine(today(), time(12, 0))
        assert send_due_reminders(noon) == 1
        assert send_due_reminders(noon) == 0  # 2 回は送らない
    assert len(outbox) == 1 and "明日" in outbox[0]["subject"]


def test_cli_send_reminders(app):
    runner = app.test_cli_runner()
    result = runner.invoke(args=["send-reminders"])
    assert result.exit_code == 0 and "リマインド" in result.output


def test_mail_skipped_without_smtp(app, day):
    app.config["MAIL_BACKEND"] = None
    app.config.pop("SMTP_HOST", None)
    enable_booking(app)
    c = app.test_client()
    book(c, day)
    with app.app_context():
        logs = NotificationLog.query.all()
        assert {l.status for l in logs} == {"skipped"}
        assert len(logs) == 2


def test_booking_settings_page(admin_client, app):
    assert admin_client.get("/settings/booking").status_code == 200
    res = admin_client.post("/settings/booking", data={
        "shop_name": "テスト美容室", "booking_enabled": "1", "slot_interval": "15",
        "lead_hours": "1", "max_days": "30", "cancel_hours": "12", "reminder_hour": "9",
        "notify_email": "shop@example.com", "notify_customer": "1",
    })
    assert res.status_code == 302
    with app.app_context():
        s = settings.get_all()
        assert s["shop_name"] == "テスト美容室" and s["booking_enabled"] and s["slot_interval"] == 15
        assert not s["booking_requires_approval"]
    bad = admin_client.post("/settings/booking", data={"slot_interval": "0", "lead_hours": "1",
                                                       "max_days": "30", "cancel_hours": "1",
                                                       "reminder_hour": "9"})
    assert bad.status_code == 400
    assert admin_client.post("/settings/booking/test-mail", data={"to": "a@example.com"}).status_code == 302
    assert admin_client.get("/settings/notifications").status_code == 200


def test_staff_user_cannot_change_booking_settings(staff_client):
    assert staff_client.get("/settings/booking").status_code == 403
    assert staff_client.get("/settings/notifications").status_code == 200


def test_upgrade_from_mvp_schema(tmp_path):
    """MVP 版の表（新しい列なし）からでも起動して列が足される。"""
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE staff (id INTEGER PRIMARY KEY, name VARCHAR(64) NOT NULL,
            sort_order INTEGER NOT NULL, active BOOLEAN NOT NULL);
        CREATE TABLE menu (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL,
            duration_min INTEGER NOT NULL, price INTEGER NOT NULL, sort_order INTEGER NOT NULL,
            active BOOLEAN NOT NULL);
        CREATE TABLE reservation (id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL,
            staff_id INTEGER NOT NULL, menu_id INTEGER NOT NULL, start_at DATETIME NOT NULL,
            end_at DATETIME NOT NULL, status VARCHAR(16) NOT NULL, price INTEGER NOT NULL,
            note TEXT NOT NULL, created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL);
        INSERT INTO staff VALUES (1, '佐藤', 0, 1);
    """)
    con.commit()
    con.close()
    app = create_app({"SQLALCHEMY_DATABASE_URI": f"sqlite:///{path}", "SECRET_KEY": "t"})
    with app.app_context():
        staff = db.session.get(Staff, 1)
        assert staff.public is True
        cols = {c[1] for c in db.session.execute(db.text("PRAGMA table_info(reservation)"))}
        assert {"source", "public_token", "reminder_sent_at"} <= cols


def test_reminder_link_uses_public_base_url(app, outbox):
    app.config["PUBLIC_BASE_URL"] = "https://yoyaku.example.com/"
    rid = add_reservation(app, today() + timedelta(days=1))
    with app.app_context():
        assert send_due_reminders(datetime.combine(today(), time(12, 0))) == 1
        token = db.session.get(Reservation, rid).public_token
    assert f"https://yoyaku.example.com/book/r/{token}" in outbox[0]["body"]
