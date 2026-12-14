"""
features.py — مؤشرات جودة الزوج:
- السيولة/النشاط: مقارنة مدى الحركة الحقيقي (مدى الشمعة / ATR) بمدى نظري متوقع من تقلب الأسعار.
- فلترة أزواج السيولة الضعيفة (اللي المفروض متتحللش).

في نسخة المنصة (كيوتكس) ممكن نضيف نسبة العائد (payout) عبر pyquotex،
وفي نسخة الأسعار العالمية بنعتمد على السيولة الفعلية من الشموع.
"""
from __future__ import annotations

import pandas as pd

from strategy import atr


def activity_score(df1: pd.DataFrame) -> float:
    """0..1 — نسبة 'امتلاء الحركة': مدى الشموع الحقيقي مقابل مدى نظري من التقلب.
    قريب من 1 أو أعلى = سوق نشط وسيولته محترمة. أقل من 0.45 = حركة ضعيفة/متقطعة.
    """
    if len(df1) < 60:
        return 0.0
    win = df1.tail(120).copy()
    # فلترة الشموع الفاضية (السوق قافل — high==low أو حجم صفر)
    win["rng"] = (win["high"] - win["low"]).abs()
    win = win[win["rng"] > 1e-9]
    if len(win) < 20:
        return 0.0
    ran = win["rng"]
    real = float(ran.median())
    # المدى النظري المتوقع لو الحركة مستمرة: متوسط |التغير| × عامل
    moves = win["close"].diff().abs().dropna()
    expected = float(moves.median()) * 1.6 if len(moves) else 0.0
    if expected <= 0:
        return 0.0
    return min(real / expected, 2.0)


def volume_proxy(df1: pd.DataFrame) -> float:
    """سيولة تقريبية: متغير الحركة (ATR نسبي) — أزواج رئيسية أعلى من كروسات غريبة."""
    if len(df1) < 60:
        return 0.0
    a = float(atr(df1.tail(120), 14).iloc[-1])
    price = float(df1["close"].iloc[-1])
    if price <= 0:
        return 0.0
    return a / price * 10_000          # نقاط حركة لكل دقيقة (pips تقريبية)


def pair_quality(df1: pd.DataFrame, thresholds: dict) -> tuple[bool, dict]:
    """هل الزوج مستوفي شروط الجودة (سيولة/نشاط)؟ + تفاصيل للرسالة."""
    act = activity_score(df1)
    vol = volume_proxy(df1)
    info = {"activity": round(act, 2), "volume_pips": round(vol, 2)}
    ok = act >= thresholds.get("min_activity", 0.45) and vol >= thresholds.get("min_volume_pips", 1.0)
    return ok, info
