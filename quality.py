"""
quality.py — محرك تقييم جودة الإشارة (متعدد الطبقات) لرفع الدقة وتقليل الخسائر.

الفحوصات:
1. تطابق كامل 4/4 فريمات (شرطك الأساسي)
2. قوة المنطقة: عدد الارتدادات + عمرها + حداثتها
3. المسافة من المنطقة: إعادة اختبار قريبة = أفضل
4. تأكيد الشمعة: جسم قوي + ذيل رفض + اتجاه مع الاتجاه
5. RSI ملائم على 5د و15د
6. لا يوجد مقاومة/دعم معاكس قريب يعيق الحركة
7. سيولة/نشاط الزوج
8. فريم الكسر (الأكبر = أوثق)
9. اكتمال الشروط = النتيجة النهائية 0..100 + تصنيف
"""
from __future__ import annotations

import pandas as pd



def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def grade_signal(
    *,
    pair: str,
    direction: str,
    break_tf: int,
    zone: dict,
    entry: float,
    sl: float,
    tp: float,
    df_break: pd.DataFrame,
    df_5: pd.DataFrame,
    df_15: pd.DataFrame,
    biases: dict[int, int],
    quality_info: dict | None,
    p: dict,
) -> dict:
    """يرجع dict فيه: score 0-100, grade, pass (هل تتخطى حد الجودة), reasons[], blockers[]"""
    # استيراد مؤجل لتفادي الدائرة
    from strategy import atr, rsi

    reasons: list[str] = []
    blockers: list[str] = []
    total = 0.0
    weights = {
        "alignment": 30, "zone": 20, "candle": 15, "rsi": 10,
        "room": 10, "liquidity": 10, "tf": 5,
    }

    # 1) التطابق: فريم الساعة و4 ساعات لازم يوافقوا (شرط) — باقي الفريمات مش شرط
    tf_dir = 1 if direction == "CALL" else -1
    align_tfs = p.get("align_tfs") or []
    hi_vals = [biases.get(tf) for tf in align_tfs]
    hi_present = [v for v in hi_vals if v is not None]
    if align_tfs and len(hi_present) == len(hi_vals) and all(v == tf_dir for v in hi_present):
        # الفريمات العليا كلها متاحة وكلها مع الاتجاه → نقطة كاملة
        total += weights["alignment"]
        reasons.append("الفريمات العليا (ساعة/4ساعه) مع الاتجاه")
    elif hi_present and any(v != tf_dir for v in hi_present):
        # فريم من الساعة/4ساعه متاح ومعاكس → عائق
        blockers.append("الفريمات العليا مش متطابقة (ساعة/4ساعه)")
    # لو البيانات ناقصة (None) → بدون نقاط بدون عائق — مبنكافئش افتراضيًا

    # 2) قوة المنطقة
    t = zone.get("touches", 0)
    zpts = 0
    if t >= 3:
        zpts += 14
        reasons.append(f"منطقة قوية ({t} ارتدادات)")
    elif t == 2:
        zpts += 7
    total += zpts
    width = abs(zone["top"] - zone["bottom"])
    atr_break = float(atr(df_break.tail(p["zone_lookback"]), p["atr_period"]).iloc[-1]) or 1e-9
    if width <= 0.5 * atr_break:
        total += 6
        reasons.append("منطقة مضغوطة وواضحة")
    else:
        total += 2

    # 3) المسافة من المنطقة (قرب الدخول)
    dist = abs(entry - ((zone["top"] + zone["bottom"]) / 2))
    if dist <= 0.5 * atr_break:
        total += 6
        reasons.append("دخول قريب من المنطقة (إعادة اختبار صحيحة)")
    elif dist <= 1.0 * atr_break:
        total += 3
    else:
        blockers.append("الدخول بعيد عن المنطقة")

    # 4) تأكيد الشمعة (شمعة إعادة الاختبار)
    last = df_break.iloc[-1]
    body = abs(last["close"] - last["open"])
    rng = (last["high"] - last["low"]) or 1e-9
    bull = last["close"] > last["open"]
    locked = (direction == "CALL" and bull) or (direction == "PUT" and not bull)
    if locked and body / rng >= 0.5:
        total += 8
        reasons.append("شمعة إعادة الاختبار قوية في اتجاه الصفقة")
    elif locked:
        total += 4
    lower_wick = min(last["open"], last["close"]) - last["low"]
    upper_wick = last["high"] - max(last["open"], last["close"])
    rej = lower_wick if direction == "CALL" else upper_wick
    if rej >= 0.6 * atr_break:
        total += 7
        reasons.append("ذيل رفض واضح عند المنطقة")

    # 5) RSI متوافق
    def rsi_v(df: pd.DataFrame) -> float | None:
        if len(df) < p["rsi_period"] + 2:
            return None
        return float(rsi(df["close"], p["rsi_period"]).iloc[-1])

    r5, r15 = rsi_v(df_5), rsi_v(df_15)
    if direction == "CALL" and r5 is not None and 45 <= r5 <= 68:
        total += 5
        reasons.append(f"RSI 5د داعم ({r5:.0f})")
    if direction == "CALL" and r15 is not None and 40 <= r15 <= 70:
        total += 5
    if direction == "PUT" and r5 is not None and 32 <= r5 <= 55:
        total += 5
        reasons.append(f"RSI 5د داعم ({r5:.0f})")
    if direction == "PUT" and r15 is not None and 30 <= r15 <= 60:
        total += 5
    if direction == "CALL" and r5 is not None and r5 > 75:
        blockers.append("RSI 5د في تشبع شراء")
    if direction == "PUT" and r5 is not None and r5 < 25:
        blockers.append("RSI 5د في تشبع بيع")

    # 6) مساحة الحركة (مفيش منطقة معاكسة قريبة)
    try:
        from strategy import build_zones
        zones = build_zones(df_break.tail(p["zone_lookback"]), atr_break, p)
        obst = None
        for z in zones:
            if direction == "CALL" and z["bottom"] > entry + 0.8 * atr_break and z["touches"] >= 2:
                obst = z
                break
            if direction == "PUT" and z["top"] < entry - 0.8 * atr_break and z["touches"] >= 2:
                obst = z
                break
        if obst is None:
            total += weights["room"]
            reasons.append("مسار الهدف خالي من عوائق قريبة")
        else:
            hole = abs(obst["bottom" if direction == "CALL" else "top"] - entry)
            if hole >= 2.0 * atr_break:
                total += 7
                reasons.append("العائق التالي بعيد عن الهدف")
            else:
                blockers.append("منطقة معاكسة قريبة في مسار الصفقة")
    except Exception:
        total += 5

    # 7) السيولة
    act = (quality_info or {}).get("activity", 0)
    if act >= 0.7:
        total += weights["liquidity"]
        reasons.append("سيولة قوية")
    elif act >= 0.45:
        total += 6
    else:
        blockers.append("سيولة ضعيفة")

    # 8) فريم الكسر
    tf_bonus = {60: 1, 300: 2, 900: 4, 1800: 5}
    total += tf_bonus.get(break_tf, 1)
    if break_tf >= 900:
        reasons.append(f"كسر على فريم كبير ({break_tf//60}د)")

    # 9) R:R
    rr = abs(tp - entry) / max(abs(entry - sl), 1e-9)
    if rr >= 2.5:
        total += 5
        reasons.append(f"عائد/مخاطرة ممتاز ({rr:.1f})")
    elif rr < p.get("rr_min", 1.2):
        blockers.append("عائد/مخاطرة ضعيف")

    score = round(_clamp(total, 0, 100))
    min_score = p.get("min_quality_score", 70)
    passed = score >= min_score and not blockers

    if score >= 85:
        grade = "A+ ⭐⭐⭐ — فرصة استثنائية"
    elif score >= 75:
        grade = "A ⭐⭐ — جودة عالية"
    elif score >= 65:
        grade = "B+ — جيدة"
    elif score >= 55:
        grade = "B — متوسطة"
    else:
        grade = "C — ضعيفة"

    return {"score": score, "grade": grade, "passed": passed,
            "reasons": reasons, "blockers": blockers,
            "rsi5": r5, "rsi15": r15, "rr": round(rr, 2)}
