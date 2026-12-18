from datetime import datetime, time

from yoyaku.models import Customer, Holiday, Reservation, User, db
from yoyaku import create_app


def reserve(client, day, start="10:00", staff_id=1, menu_id=1, duration=60, **extra):
    data = {
        "customer_id": "1", "staff_id": str(staff_id), "menu_id": str(menu_id),
        "date": day.isoformat(), "start_time": start, "duration_min": str(duration),
        "price": "", "status": "confirmed", "note": "",
    }
    data.update(extra)
    return client.post("/reservations/new", data=data)


def test_requires_login(client):
    res = client.get("/calendar/day")
    assert res.status_code == 302
    assert "/login" in res.headers["Location"]


def test_setup_when_no_users(tmp_path):
    app = create_app({
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'empty.db'}",
        "SECRET_KEY": "t", "TESTING_NO_CSRF": True,
    })
    c = app.test_client()
    assert c.get("/").headers["Location"].endswith("/setup")
    res = c.post("/setup", data={"username": "owner", "password": "longpassword"})
    assert res.status_code == 302
    with app.app_context():
        assert User.query.filter_by(username="owner", is_admin=True).count() == 1
    # 2 回目以降は作れない
    assert "/login" in c.get("/setup").headers["Location"]


def test_csrf_rejected(app):
    app.config["TESTING_NO_CSRF"] = False
    c = app.test_client()
    res = c.post("/login", data={"username": "admin", "password": "password123"})
    assert res.status_code == 400


def test_wrong_password(client):
    res = client.post("/login", data={"username": "admin", "password": "nope"})
    assert res.status_code == 200
    assert "違います" in res.get_data(as_text=True)


def test_create_reservation_and_calendar(admin_client, app, day):
    res = reserve(admin_client, day)
    assert res.status_code == 302
    with app.app_context():
        r = Reservation.query.one()
        assert r.start_at == datetime.combine(day, time(10, 0))
        assert r.end_at == datetime.combine(day, time(11, 0))
        assert r.price == 4000  # 空欄ならメニューの料金
    for view in ("day", "week", "month"):
        html = admin_client.get(f"/calendar/{view}?date={day.isoformat()}").get_data(as_text=True)
        assert "山田 花子" in html


def test_double_booking_blocked(admin_client, app, day):
    assert reserve(admin_client, day, "10:00").status_code == 302
    res = reserve(admin_client, day, "10:30")
    assert res.status_code == 400
    assert "予約が入っています" in res.get_data(as_text=True)
    # 別の担当者なら OK、ちょうど終わる時刻からも OK
    assert reserve(admin_client, day, "10:30", staff_id=2).status_code == 302
    assert reserve(admin_client, day, "11:00").status_code == 302
    with app.app_context():
        assert Reservation.query.count() == 3


def test_cancelled_frees_slot(admin_client, app, day):
    reserve(admin_client, day, "10:00")
    admin_client.post("/reservations/1/status", data={"status": "cancelled"})
    assert reserve(admin_client, day, "10:00").status_code == 302
    # 取り消した予約を戻そうとすると重複になるので戻せない
    admin_client.post("/reservations/1/status", data={"status": "confirmed"})
    with app.app_context():
        assert db.session.get(Reservation, 1).status == "cancelled"


def test_outside_business_hours(admin_client, day):
    res = reserve(admin_client, day, "18:30")  # 19:30 終了
    assert res.status_code == 400
    assert "営業時間" in res.get_data(as_text=True)
    assert reserve(admin_client, day, "09:30").status_code == 400


def test_holiday_blocked(admin_client, app, day):
    with app.app_context():
        db.session.add(Holiday(date=day, note="臨時"))
        db.session.commit()
    res = reserve(admin_client, day)
    assert res.status_code == 400
    assert "休業日" in res.get_data(as_text=True)


def test_admin_force_but_staff_cannot(admin_client, app, day):
    reserve(admin_client, day, "10:00")
    assert reserve(admin_client, day, "10:00", force="1").status_code == 302
    admin_client.post("/logout")
    admin_client.post("/login", data={"username": "staff", "password": "password123"})
    assert reserve(admin_client, day, "10:00", force="1").status_code == 400


def test_new_customer_inline(admin_client, app, day):
    res = reserve(admin_client, day, customer_id="", new_customer_name="田中 一郎",
                  new_customer_phone="080-0000-0000")
    assert res.status_code == 302
    with app.app_context():
        c = Customer.query.filter_by(name="田中 一郎").one()
        assert c.reservations[0].staff.name == "佐藤"


def test_failed_reservation_does_not_create_customer(admin_client, app, day):
    reserve(admin_client, day, "10:00")
    res = reserve(admin_client, day, "10:00", customer_id="", new_customer_name="重複 太郎")
    assert res.status_code == 400
    with app.app_context():
        assert Customer.query.filter_by(name="重複 太郎").count() == 0


def test_edit_reservation_excludes_itself(admin_client, app, day):
    reserve(admin_client, day, "10:00")
    res = admin_client.post("/reservations/1/edit", data={
        "customer_id": "1", "staff_id": "1", "menu_id": "2", "date": day.isoformat(),
        "start_time": "10:00", "duration_min": "90", "price": "7000", "status": "confirmed",
        "note": "延長",
    })
    assert res.status_code == 302
    with app.app_context():
        r = db.session.get(Reservation, 1)
        assert r.end_at.time() == time(11, 30)
        assert r.note == "延長"


def test_search_and_customer_pages(admin_client, day):
    reserve(admin_client, day)
    html = admin_client.get("/reservations?q=ヤマダ").get_data(as_text=True)
    assert "山田 花子" in html
    assert "山田 花子" in admin_client.get("/customers?q=090").get_data(as_text=True)
    assert "カット" in admin_client.get("/customers/1").get_data(as_text=True)


def test_delete_admin_only(staff_client, app, day):
    reserve(staff_client, day)
    assert staff_client.post("/reservations/1/delete").status_code == 403
    assert staff_client.get("/settings/users").status_code == 403


def test_settings_pages(admin_client):
    for path in ("/settings/menus", "/settings/staff", "/settings/hours", "/settings/users",
                 "/reservations/new", "/customers/new", "/account/password"):
        assert admin_client.get(path).status_code == 200, path


def test_business_hours_update(admin_client, app, day):
    data = {}
    for wd in range(7):
        data[f"open_{wd}"] = "09:00"
        data[f"close_{wd}"] = "20:00"
    admin_client.post("/settings/hours", data=data)
    assert reserve(admin_client, day, "09:00").status_code == 302
    # 開店 >= 閉店は保存されない
    data["open_0"] = "21:00"
    res = admin_client.post("/settings/hours", data=data, follow_redirects=True)
    assert "正しく入力" in res.get_data(as_text=True)


def test_open_redirect_blocked(client):
    res = client.post("/login?next=//evil.example.com",
                      data={"username": "admin", "password": "password123"})
    assert res.headers["Location"] == "/"
