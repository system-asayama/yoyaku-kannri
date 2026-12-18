"""アプリの現在時刻（サーバーのタイムゾーンに関係なく日本時間で扱う）。"""
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("APP_TIMEZONE", "Asia/Tokyo"))


def now() -> datetime:
    """タイムゾーン情報を外した現地時刻（DB には現地時刻で保存する）。"""
    return datetime.now(TZ).replace(tzinfo=None, microsecond=0)


def today() -> date:
    return now().date()
