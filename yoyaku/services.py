"""予約のルール（営業時間・休業日・重複）を確認する処理。"""
from datetime import date, datetime

from .models import ACTIVE_STATUSES, db, BusinessHour, Holiday, Reservation


def business_hours_for(day: date):
    """その日の (開店, 閉店) を返す。休みなら None。"""
    if Holiday.query.filter_by(date=day).first():
        return None
    bh = db.session.get(BusinessHour, day.weekday())
    if bh is None or bh.closed:
        return None
    return bh.open_time, bh.close_time


def find_conflicts(staff_id, start_at, end_at, exclude_id=None):
    """同じ担当者で時間が重なる有効な予約を返す。"""
    q = Reservation.query.filter(
        Reservation.staff_id == staff_id,
        Reservation.status.in_(ACTIVE_STATUSES),
        Reservation.start_at < end_at,
        Reservation.end_at > start_at,
    )
    if exclude_id is not None:
        q = q.filter(Reservation.id != exclude_id)
    return q.order_by(Reservation.start_at).all()


def validate_reservation(staff_id, start_at: datetime, end_at: datetime,
                         status: str, exclude_id=None):
    """予約がルールに合っているか確認し、エラーメッセージの一覧を返す。

    キャンセル・無断キャンセルの予約は枠を使わないので、営業時間と重複は確認しない。
    """
    errors = []
    if end_at <= start_at:
        errors.append("終了時刻は開始時刻より後にしてください。")
        return errors
    if status not in ACTIVE_STATUSES:
        return errors

    if start_at.date() != end_at.date():
        errors.append("日をまたぐ予約は登録できません。")
        return errors

    hours = business_hours_for(start_at.date())
    if hours is None:
        errors.append(f"{start_at:%Y/%m/%d} は休業日です。")
    else:
        open_t, close_t = hours
        if start_at.time() < open_t or end_at.time() > close_t:
            errors.append(
                f"営業時間（{open_t:%H:%M}〜{close_t:%H:%M}）の範囲で予約してください。"
            )

    for c in find_conflicts(staff_id, start_at, end_at, exclude_id):
        errors.append(
            f"{c.staff.name} さんは {c.start_at:%H:%M}〜{c.end_at:%H:%M} に"
            f"「{c.customer.name}」様の予約が入っています。"
        )
    return errors
