"""お店の設定の読み書き。"""
from .models import Setting, db

# キー: (既定値, 種類)
DEFAULTS = {
    "shop_name": ("予約", "str"),
    "shop_phone": ("", "str"),
    "shop_address": ("", "str"),
    # Web 予約
    "booking_enabled": (False, "bool"),
    "booking_requires_approval": (True, "bool"),  # 仮予約で受けて、お店が確定する
    "booking_message": ("", "str"),               # 予約ページの最初に出す案内
    "slot_interval": (30, "int"),                 # 予約できる開始時刻の間隔（分）
    "lead_hours": (2, "int"),                     # 何時間後から予約できるか
    "max_days": (60, "int"),                      # 何日先まで予約できるか
    "cancel_hours": (24, "int"),                  # 何時間前までお客様がキャンセルできるか
    # 通知
    "notify_customer": (True, "bool"),            # お客様にメールを送る
    "notify_email": ("", "str"),                  # お店への通知の宛先（空なら送らない）
    "reminder_enabled": (True, "bool"),           # 前日のリマインド
    "reminder_hour": (10, "int"),                 # 前日の何時以降に送るか
}


def _convert(raw, kind):
    if kind == "bool":
        return raw in ("1", "true", "True")
    if kind == "int":
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None
    return raw


def get(key):
    default, kind = DEFAULTS[key]
    row = db.session.get(Setting, key)
    if row is None:
        return default
    value = _convert(row.value, kind)
    return default if value is None else value


def get_all() -> dict:
    rows = {r.key: r.value for r in Setting.query.all()}
    out = {}
    for key, (default, kind) in DEFAULTS.items():
        value = _convert(rows[key], kind) if key in rows else None
        out[key] = default if value is None else value
    return out


def set_many(values: dict) -> None:
    for key, value in values.items():
        if key not in DEFAULTS:
            raise KeyError(key)
        if isinstance(value, bool):
            value = "1" if value else "0"
        row = db.session.get(Setting, key)
        if row is None:
            db.session.add(Setting(key=key, value=str(value)))
        else:
            row.value = str(value)
    db.session.commit()
