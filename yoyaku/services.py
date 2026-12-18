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


def available_slots(menu, staff_list, day_from: date, day_to: date, *,
                    interval_min: int, earliest: datetime, exclude_id=None):
    """Web 予約で選べる開始時刻を日ごとに返す。

    戻り値: {日付: [(開始日時, [空いている担当者, ...]), ...]}
    day_to は含まない。earliest より前の枠は出さない。
    """
    from datetime import timedelta

    duration = timedelta(minutes=menu.duration_min)
    step = timedelta(minutes=max(5, interval_min))
    staff_ids = [s.id for s in staff_list]
    result = {}
    if not staff_ids or day_from >= day_to:
        return result

    range_start = datetime.combine(day_from, datetime.min.time())
    range_end = datetime.combine(day_to, datetime.min.time())
    q = Reservation.query.filter(
        Reservation.staff_id.in_(staff_ids),
        Reservation.status.in_(ACTIVE_STATUSES),
        Reservation.start_at < range_end,
        Reservation.end_at > range_start,
    )
    if exclude_id is not None:
        q = q.filter(Reservation.id != exclude_id)
    busy = {}
    for r in q:
        busy.setdefault(r.staff_id, []).append((r.start_at, r.end_at))

    holidays = {
        h.date for h in Holiday.query.filter(Holiday.date >= day_from, Holiday.date < day_to)
    }
    hours = {bh.weekday: bh for bh in BusinessHour.query.all()}

    day = day_from
    while day < day_to:
        bh = hours.get(day.weekday())
        if day not in holidays and bh is not None and not bh.closed:
            close_at = datetime.combine(day, bh.close_time)
            start = datetime.combine(day, bh.open_time)
            slots = []
            while start + duration <= close_at:
                if start >= earliest:
                    end = start + duration
                    free = [
                        s for s in staff_list
                        if not any(b0 < end and b1 > start for b0, b1 in busy.get(s.id, ()))
                    ]
                    if free:
                        slots.append((start, free))
                start += step
            if slots:
                result[day] = slots
        day += timedelta(days=1)
    return result
