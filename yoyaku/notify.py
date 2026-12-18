"""メール通知。

送信先の設定（環境変数）:
  SMTP_HOST, SMTP_PORT(587), SMTP_USER, SMTP_PASSWORD, SMTP_FROM,
  SMTP_SECURITY(starttls / ssl / none)
SMTP_HOST がなければ送らずに記録だけ残す（status=skipped）。
"""
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from flask import current_app, has_request_context, render_template, request, url_for

from . import settings
from .models import NotificationLog, db

EVENT_LABELS = {
    "received": "予約受付",
    "confirmed": "予約確定",
    "changed": "予約変更",
    "cancelled": "キャンセル",
    "reminder": "前日のお知らせ",
    "shop_new": "新しいWeb予約（お店あて）",
    "shop_cancelled": "お客様のキャンセル（お店あて）",
    "test": "テスト送信",
}


def _absolute(endpoint, fallback_path, **values) -> str:
    """メールに書く URL。PUBLIC_BASE_URL があればそれを、なければ今のアクセス先を使う。"""
    base = current_app.config.get("PUBLIC_BASE_URL")
    if has_request_context():
        path = url_for(endpoint, **values)
        return (base.rstrip("/") if base else request.url_root.rstrip("/")) + path
    # 定期実行（リマインド）など、画面へのアクセスがないとき
    return base.rstrip("/") + fallback_path if base else ""


def public_url(reservation) -> str:
    """お客様用ページの URL。作れないときは空文字。"""
    if not reservation.public_token:
        return ""
    token = reservation.public_token
    return _absolute("public.booking_status", f"/book/r/{token}", token=token)


def admin_url(reservation) -> str:
    rid = reservation.id
    return _absolute("main.reservation_detail", f"/reservations/{rid}", rid=rid)


def _deliver(to_addr, subject, body):
    cfg = current_app.config
    if cfg.get("MAIL_BACKEND") == "memory":
        current_app.extensions.setdefault("outbox", []).append(
            {"to": to_addr, "subject": subject, "body": body}
        )
        return
    host = cfg.get("SMTP_HOST")
    msg = EmailMessage()
    shop = settings.get("shop_name")
    sender = cfg.get("SMTP_FROM") or cfg.get("SMTP_USER")
    msg["From"] = formataddr((shop, sender))
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid()
    if settings.get("notify_email"):
        msg["Reply-To"] = settings.get("notify_email")
    msg.set_content(body)

    port = int(cfg.get("SMTP_PORT") or 587)
    security = (cfg.get("SMTP_SECURITY") or "starttls").lower()
    if security == "ssl":
        server = smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context())
    else:
        server = smtplib.SMTP(host, port, timeout=15)
    with server:
        if security == "starttls":
            server.starttls(context=ssl.create_default_context())
        if cfg.get("SMTP_USER"):
            server.login(cfg["SMTP_USER"], cfg.get("SMTP_PASSWORD") or "")
        server.send_message(msg)


def mail_configured() -> bool:
    cfg = current_app.config
    return cfg.get("MAIL_BACKEND") == "memory" or bool(
        cfg.get("SMTP_HOST") and (cfg.get("SMTP_FROM") or cfg.get("SMTP_USER"))
    )


def send_mail(to_addr, subject, body, event, reservation=None) -> NotificationLog:
    """1 通送って記録する。失敗しても例外は出さない。"""
    log = NotificationLog(
        reservation_id=reservation.id if reservation is not None else None,
        event=event, to_addr=to_addr, subject=subject, body=body, status="sent",
    )
    if not mail_configured():
        log.status = "skipped"
        log.error = "メール送信の設定（SMTP_HOST・SMTP_FROM）がありません。"
    else:
        try:
            _deliver(to_addr, subject, body)
        except Exception as exc:  # noqa: BLE001  送信の失敗で画面を止めない
            current_app.logger.exception("メール送信に失敗しました: %s", to_addr)
            log.status = "failed"
            log.error = str(exc)[:1000]
    db.session.add(log)
    db.session.commit()
    return log


def _render(event, **ctx):
    text = render_template(f"mail/{event}.txt", **ctx)
    subject, _, body = text.strip().partition("\n")
    return subject.removeprefix("件名:").strip(), body.strip() + "\n"


def _context(reservation):
    s = settings.get_all()
    return {
        "r": reservation,
        "s": s,
        "url": public_url(reservation),
        "admin_url": admin_url(reservation),
    }


def notify_customer(event, reservation) -> NotificationLog | None:
    """お客様にメールする。宛先がない・通知しない設定なら None。"""
    email = (reservation.customer.email or "").strip()
    if not email or not settings.get("notify_customer"):
        return None
    reservation.ensure_token()
    db.session.commit()
    subject, body = _render(event, **_context(reservation))
    return send_mail(email, subject, body, event, reservation)


def notify_shop(event, reservation) -> NotificationLog | None:
    email = (settings.get("notify_email") or "").strip()
    if not email:
        return None
    subject, body = _render(event, **_context(reservation))
    return send_mail(email, subject, body, event, reservation)


def result_message(log) -> str:
    """画面に出す一言。"""
    if log is None:
        return ""
    if log.status == "sent":
        return f"{log.to_addr} にメールを送りました。"
    if log.status == "skipped":
        return "メール送信の設定がないため、メールは送っていません（通知履歴に内容が残っています）。"
    return f"{log.to_addr} へのメール送信に失敗しました。通知履歴を確認してください。"
