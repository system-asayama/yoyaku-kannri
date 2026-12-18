"""データモデル。"""
import secrets
from datetime import time

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from werkzeug.security import check_password_hash, generate_password_hash

from .clock import now

db = SQLAlchemy()

WEEKDAYS = ["月", "火", "水", "木", "金", "土", "日"]

# 予約ステータス: (値, 表示名)
STATUSES = [
    ("tentative", "仮予約"),
    ("confirmed", "確定"),
    ("visited", "来店済み"),
    ("cancelled", "キャンセル"),
    ("no_show", "無断キャンセル"),
]
STATUS_LABELS = dict(STATUSES)
# 枠を占有するステータス（重複チェックの対象）
ACTIVE_STATUSES = ("tentative", "confirmed", "visited")


class User(db.Model):
    """管理画面にログインするユーザー。"""

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    display_name = db.Column(db.String(64), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    is_admin = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=now)

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class Staff(db.Model):
    """予約を担当するスタッフ（担当者・部屋・席なども表せる）。"""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), nullable=False)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    active = db.Column(db.Boolean, nullable=False, default=True)
    # Web 予約で選べるか
    public = db.Column(db.Boolean, nullable=False, default=True)


class Menu(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    duration_min = db.Column(db.Integer, nullable=False, default=60)
    price = db.Column(db.Integer, nullable=False, default=0)
    sort_order = db.Column(db.Integer, nullable=False, default=0)
    active = db.Column(db.Boolean, nullable=False, default=True)
    # Web 予約で選べるか
    public = db.Column(db.Boolean, nullable=False, default=True)
    description = db.Column(db.Text, nullable=False, default="")


class Customer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    kana = db.Column(db.String(100), nullable=False, default="")
    phone = db.Column(db.String(32), nullable=False, default="")
    email = db.Column(db.String(255), nullable=False, default="")
    note = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=now)

    reservations = db.relationship(
        "Reservation",
        back_populates="customer",
        order_by="Reservation.start_at.desc()",
    )


class Reservation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    customer_id = db.Column(db.Integer, db.ForeignKey("customer.id"), nullable=False)
    staff_id = db.Column(db.Integer, db.ForeignKey("staff.id"), nullable=False)
    menu_id = db.Column(db.Integer, db.ForeignKey("menu.id"), nullable=False)
    start_at = db.Column(db.DateTime, nullable=False, index=True)
    end_at = db.Column(db.DateTime, nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False, default="confirmed")
    price = db.Column(db.Integer, nullable=False, default=0)
    note = db.Column(db.Text, nullable=False, default="")
    # staff: 管理画面から登録 / web: お客様が Web 予約
    source = db.Column(db.String(16), nullable=False, default="staff")
    # お客様用ページ（確認・キャンセル）の URL に使う推測できない文字列
    public_token = db.Column(db.String(64), unique=True, index=True)
    reminder_sent_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, nullable=False, default=now)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=now, onupdate=now
    )

    customer = db.relationship("Customer", back_populates="reservations")
    staff = db.relationship("Staff")
    menu = db.relationship("Menu")

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    def ensure_token(self) -> str:
        if not self.public_token:
            self.public_token = secrets.token_urlsafe(24)
        return self.public_token


class BusinessHour(db.Model):
    """曜日ごとの営業時間（weekday: 0=月 … 6=日）。"""

    weekday = db.Column(db.Integer, primary_key=True)
    open_time = db.Column(db.Time, nullable=False, default=time(10, 0))
    close_time = db.Column(db.Time, nullable=False, default=time(19, 0))
    closed = db.Column(db.Boolean, nullable=False, default=False)


class Holiday(db.Model):
    """臨時休業日。"""

    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, unique=True, nullable=False)
    note = db.Column(db.String(100), nullable=False, default="")


class Setting(db.Model):
    """お店の設定（キーと値）。"""

    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text, nullable=False, default="")


class NotificationLog(db.Model):
    """送ったメールの記録。"""

    id = db.Column(db.Integer, primary_key=True)
    reservation_id = db.Column(db.Integer, db.ForeignKey("reservation.id", ondelete="SET NULL"))
    event = db.Column(db.String(32), nullable=False)
    to_addr = db.Column(db.String(255), nullable=False)
    subject = db.Column(db.String(255), nullable=False)
    body = db.Column(db.Text, nullable=False)
    # sent / failed / skipped（メール送信の設定がない）
    status = db.Column(db.String(16), nullable=False)
    error = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=now, index=True)

    reservation = db.relationship("Reservation")


# 既存のデータベースに後から足した列（create_all は既存の表に列を足さないため）
_ADDED_COLUMNS = [
    ("staff", "public", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("menu", "public", "BOOLEAN NOT NULL DEFAULT TRUE"),
    ("menu", "description", "TEXT NOT NULL DEFAULT ''"),
    ("reservation", "source", "VARCHAR(16) NOT NULL DEFAULT 'staff'"),
    ("reservation", "public_token", "VARCHAR(64)"),
    ("reservation", "reminder_sent_at", "TIMESTAMP"),
]


def upgrade_schema() -> None:
    """足りない列を追加する（MVP 版のデータベースからの更新用）。"""
    insp = inspect(db.engine)
    with db.engine.begin() as conn:
        for table, column, ddl in _ADDED_COLUMNS:
            existing = {c["name"] for c in insp.get_columns(table)}
            if column not in existing:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
                if column == "public_token":
                    conn.execute(text(
                        "CREATE UNIQUE INDEX IF NOT EXISTS ix_reservation_public_token "
                        "ON reservation (public_token)"
                    ))


def ensure_defaults() -> None:
    """営業時間の初期値を用意する（月〜土 10:00-19:00、日曜休み）。"""
    if BusinessHour.query.count() == 0:
        for wd in range(7):
            db.session.add(BusinessHour(weekday=wd, closed=(wd == 6)))
        db.session.commit()
