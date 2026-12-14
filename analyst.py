"""
analyst.py — "رأي المحلل المستقل"
==================================
تحليل منفصل تماماً عن محرك الإشارات — بيقرأ الشارت بعين تانية:
1. هيكل السوق (قمم/قيعان أعلى أم أدنى) على 15د و30د
2. الزخم (ميل EMA + ميل RSI) على 5د و15د
3. الدايفرجنس (تعارض السعر مع RSI)
4. القرب من المستويات الكبيرة (30د)
5. نظام التقلب (هادئ/عادي/عنيف)

بيرجع رأي مكتوب: يدعم الإشارة / محايد / يعارضها + الجملة التحليلية.
الفكرة: لو المحلل المستقل اللي بيقرأ الشارت بطريقة مختلفة بيوافق —
ده تعزيز منطقي للإشارة. لو بيعارض — الإشارة عندها نقطة عمياء.
"""
from __future__ import annotations

import pandas as pd

from strategy import atr, ema, rsi


def _swings(df: pd.DataFrame, k: int = 2) -> tuple[list[float], list[float]]:
    highs, lows = [], []
    h, l = df["high"].values, df["low"].values
    for i in range(k, len(df) - k):
        if h[i] == h[i - k:i + k + 1].max():
            highs.append(float(h[i]))
        if l[i] == l[i - k:i + k + 1].min():
            lows.append(float(l[i]))
    return highs, lows


def _structure(df: pd.DataFrame) -> str:
    """هيكل السوق: صاعد/هابط/عرضي على أساس القمم والقيعان."""
    highs, lows = _swings(df, 2)
    if len(highs) < 3 or len(lows) < 3:
        return "غير واضح"
    hh = highs[-1] > highs[-2] > highs[-3]
    hl = lows[-1] > lows[-2] > lows[-3]
    lh = highs[-1] < highs[-2] < highs[-3]
    ll = lows[-1] < lows[-2] < lows[-3]
    if hh and hl:
        return "صاعد (قمم وقيعان أعلى)"
    if lh and ll:
        return "هابط (قمم وقيعان أدنى)"
    if hh and ll:
        return "متوسع (تقلب عنيف)"
    return "عرضي"


def _momentum(df: pd.DataFrame) -> tuple[str, float]:
    """ميل EMA20 + ميل RSI على آخر 10 شموع."""
    if len(df) < 30:
        return "غير كافي", 0.0
    e = ema(df["close"], 20)
    slope = float(e.iloc[-1] - e.iloc[-10]) / max(float(df["close"].iloc[-1]), 1e-9) * 1000
    r = rsi(df["close"], 14)
    rslope = float(r.iloc[-1] - r.iloc[-6])
    if slope > 0.3 and rslope > 2:
        return "زخم صاعد", slope
    if slope < -0.3 and rslope < -2:
        return "زخم هابط", slope
    if slope > 0:
        return "ميل صاعدي خفيف", slope
    if slope < 0:
        return "ميل هابطي خفيف", slope
    return "محايد", slope


def _divergence(df: pd.DataFrame, direction: str) -> str | None:
    """دايفرجنس على آخر قمتين/قاعين: السعر يكسر لكن RSI لا."""
    if len(df) < 40:
        return None
    r = rsi(df["close"], 14)
    highs, lows = _swings(df, 2)
    try:
        if direction == "CALL" and len(lows) >= 2:
            last_low = lows[-1]
            prev_low = lows[-2]
            i_last = df.index[df["low"] == last_low][0]
            i_prev = df.index[df["low"] == prev_low][0]
            if last_low < prev_low and r.loc[i_last] > r.loc[i_prev] + 3:
                return "دايفرجنس إيجابي (السعر بكسر لكن RSI بيقاوم) — يدعم الصعود"
        if direction == "PUT" and len(highs) >= 2:
            last_high = highs[-1]
            prev_high = highs[-2]
            i_last = df.index[df["high"] == last_high][0]
            i_prev = df.index[df["high"] == prev_high][0]
            if last_high > prev_high and r.loc[i_last] < r.loc[i_prev] - 3:
                return "دايفرجنس سلبي (السعر بيكسر لكن RSI بيقاوم) — يدعم الهبوط"
    except Exception:
        pass
    return None


def _volatility_regime(df: pd.DataFrame) -> str:
    if len(df) < 300:
        return "غير كافي"
    a = atr(df, 14)
    recent = float(a.iloc[-30:].mean())
    base = float(a.iloc[-300:].mean())
    if base <= 0:
        return "غير كافي"
    ratio = recent / base
    if ratio > 1.35:
        return f"مرتفع ({ratio:.1f}x)"
    if ratio < 0.7:
        return f"هادئ ({ratio:.1f}x)"
    return f"عادي ({ratio:.1f}x)"


def _nearest_major_level(df30: pd.DataFrame, price: float) -> tuple[float, str] | None:
    highs, lows = _swings(df30, 2)
    levels = sorted(set([round(h, 5) for h in highs + lows]))
    if not levels:
        return None
    nearest = min(levels, key=lambda x: abs(x - price))
    dist_pct = abs(nearest - price) / max(price, 1e-9) * 100
    side = "فوق" if nearest > price else "تحت"
    return round(dist_pct, 3), side


def independent_read(pair: str, direction: str, entry: float,
                     cbtf: dict[int, pd.DataFrame]) -> dict:
    """يحلل الشارت من جديد ويرجع رأي مستقل."""
    df5 = cbtf.get(300)
    df15 = cbtf.get(900)
    df30 = cbtf.get(1800)

    parts: list[str] = []
    score = 0
    checks = 0

    # 1) هيكل السوق على 15 و30
    s15 = _structure(df15) if df15 is not None and len(df15) > 10 else "غير كافي"
    s30 = _structure(df30) if df30 is not None and len(df30) > 10 else "غير كافي"
    parts.append(f"هيكل 15د: {s15} | 30د: {s30}")
    for s in (s15, s30):
        checks += 1
        if "صاعد" in s and direction == "CALL":
            score += 1
        elif "هابط" in s and direction == "PUT":
            score += 1
        elif s in ("غير واضح", "غير كافي"):
            score += 0.4

    # 2) الزخم على 5
    m5, slope = _momentum(df5) if df5 is not None else ("غير كافي", 0)
    parts.append(f"زخم 5د: {m5}")
    checks += 1
    if "صاعد" in m5 and direction == "CALL":
        score += 1
    elif "هابط" in m5 and direction == "PUT":
        score += 1
    elif "محايد" in m5 or "خفيف" in m5:
        score += 0.4

    # 3) دايفرجنس
    div = _divergence(df5, direction) if df5 is not None else None
    if div:
        parts.append(div)
        checks += 1
        score += 1

    # 4) القرب من مستوى كبير على 30د
    if df30 is not None and len(df30) > 15:
        lvl = _nearest_major_level(df30, entry)
        if lvl:
            dist, side = lvl
            checks += 1
            if dist < 0.05:
                parts.append(f"⚠️ السعر قريب جداً من مستوى كبير {side} ({dist:.2f}%)")
            elif dist > 0.3:
                parts.append(f"مسار مفتوح (أقرب مستوى كبير {side} على {dist:.2f}%)")
                score += 1
            else:
                parts.append(f"مستوى كبير {side} على {dist:.2f}%")
                score += 0.5

    # 5) التقلب
    vol = _volatility_regime(df5) if df5 is not None else "غير كافي"
    parts.append(f"تقلب: {vol}")
    if "هادئ" in vol:
        checks += 1  # تقلب هادئ = حركة بطيئة غير مناسبة للمدة القصيرة
    if "مرتفع" in vol:
        checks += 1
        score += 0.5

    ratio = score / max(checks, 1)
    if ratio >= 0.75:
        verdict, icon = "يدعم الإشارة بقوة", "🟢"
    elif ratio >= 0.55:
        verdict, icon = "يدعم الإشارة جزئياً", "🟡"
    elif ratio >= 0.35:
        verdict, icon = "محايد — قراءة مختلطة", "⚪"
    else:
        verdict, icon = "يعارض الإشارة", "🔴"

    return {"verdict": verdict, "icon": icon,
            "text": " • ".join(parts),
            "score": round(ratio * 100)}
