"""前日リマインド。`flask --app app send-reminders` で定期的に実行する。"""
from datetime import datetime, time, timedelta

from sqlalchemy import update

from . import settings
from .clock import now
from .models import Reservation, db
from .notify import notify_customer


def send_due_reminders(current=None) -> int:
    """明日の予約のうち、まだ送っていないものにリマインドを送る。送った件数を返す。"""
    current = current or now()
    if not settings.get("reminder_enabled") or not settings.get("notify_customer"):
        return 0
    if current.hour < settings.get("reminder_hour"):
        return 0
    tomorrow = current.date() + timedelta(days=1)
    targets = Reservation.query.filter(
        Reservation.status == "confirmed",
        Reservation.reminder_sent_at.is_(None),
        Reservation.start_at >= datetime.combine(tomorrow, time.min),
        Reservation.start_at < datetime.combine(tomorrow + timedelta(days=1), time.min),
    ).all()
    sent = 0
    for r in targets:
        if not r.customer.email:
            continue
        # 複数の実行が重なっても 1 回だけ送るよう、先に印を付けて取り合う
        claimed = db.session.execute(
            update(Reservation)
            .where(Reservation.id == r.id, Reservation.reminder_sent_at.is_(None))
            .values(reminder_sent_at=current, updated_at=Reservation.updated_at)
        ).rowcount
        db.session.commit()
        if not claimed:
            continue
        db.session.refresh(r)
        log = notify_customer("reminder", r)
        if log is not None and log.status == "sent":
            sent += 1
        elif log is not None and log.status == "failed":
            # 失敗したら次の実行でもう一度送る
            r.reminder_sent_at = None
            db.session.commit()
    return sent
