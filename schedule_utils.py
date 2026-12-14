"""
schedule_utils.py — التحكم في أوقات عمل البوت
================================================
يخلّي البوت يشتغل في أوقات محددة بس (زي 8 الصبح لـ 11 بالليل مثلًا)
ودعم أيام محددة من الأسبوع، بتوقيت مصر (أو أي توقيت تختاره).
"""
from __future__ import annotations

from datetime import datetime

try:
    from zoneinfo import ZoneInfo
except ImportError:  # py<3.9
    ZoneInfo = None

DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _now(tz_name: str) -> datetime:
    if ZoneInfo:
        try:
            return datetime.now(ZoneInfo(tz_name))
        except Exception:
            pass
    return datetime.now()


def _hm(s: str) -> int:
    """'08:30' -> 510 دقيقة"""
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def allowed_now(cfg: dict) -> tuple[bool, str]:
    """(مسموح؟, السبب/الوقت الحالي المنسّق)"""
    sc = cfg or {}
    if not sc.get("enabled"):
        return True, "الجدول مقفول — شغال 24 ساعة"

    tz = sc.get("timezone", "Africa/Cairo")
    now = _now(tz)
    cur = now.hour * 60 + now.minute
    day = now.weekday()

    for w in sc.get("windows", []):
        days = [DAYS[d.lower()] for d in w.get("days", ["mon","tue","wed","thu","fri","sat","sun"])
                if d.lower() in DAYS]
        if day not in days:
            continue
        start, end = _hm(w["start"]), _hm(w["end"])
        if start <= end:
            if start <= cur <= end:
                return True, now.strftime("%H:%M")
        else:  # عبر منتصف الليل مثلًا 22:00 → 02:00
            if cur >= start or cur <= end:
                return True, now.strftime("%H:%M")

    nxt = sc.get("next_start_hint", "")
    return False, f"برا أوقات العمل (دلوقتي {now.strftime('%H:%M')} {tz})" + (f" — {nxt}" if nxt else "")
