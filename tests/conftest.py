import sys
from datetime import date, time, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from yoyaku import create_app  # noqa: E402
from yoyaku.models import BusinessHour, Customer, Menu, Staff, User, db  # noqa: E402


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path / 'test.db'}",
        "SECRET_KEY": "test",
        "TESTING": True,
        "TESTING_NO_CSRF": True,
        "MAIL_BACKEND": "memory",
    })
    with app.app_context():
        # 毎日 10:00-19:00 営業にしておく
        for bh in BusinessHour.query.all():
            bh.closed = False
            bh.open_time, bh.close_time = time(10, 0), time(19, 0)
        admin = User(username="admin", display_name="管理者", is_admin=True)
        admin.set_password("password123")
        staff_user = User(username="staff", display_name="スタッフ")
        staff_user.set_password("password123")
        db.session.add_all([
            admin, staff_user,
            Staff(name="佐藤"), Staff(name="鈴木"),
            Menu(name="カット", duration_min=60, price=4000),
            Menu(name="カラー", duration_min=90, price=7000),
            Customer(name="山田 花子", kana="ヤマダ ハナコ", phone="090-1111-2222",
                     email="hanako@example.com"),
        ])
        db.session.commit()
    yield app


@pytest.fixture
def client(app):
    return app.test_client()


def login(client, username="admin"):
    return client.post("/login", data={"username": username, "password": "password123"})


@pytest.fixture
def admin_client(client):
    login(client, "admin")
    return client


@pytest.fixture
def staff_client(client):
    login(client, "staff")
    return client


@pytest.fixture
def day():
    from yoyaku.clock import today

    return today() + timedelta(days=7)


@pytest.fixture
def outbox(app):
    return app.extensions.setdefault("outbox", [])
