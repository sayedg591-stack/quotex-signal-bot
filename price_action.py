"""
price_action.py — نماذج البرايس أكشن + علم نفس الشموع
=======================================================
زائد قوة لإشارة موجودة أصلاً (مش شرط للدخول):
• كل نمط متوافق مع اتجاه الصفقة → نقاط تُضاف على درجة الجودة (بحد أقصى 12)
• أي نمط معاكس قوي → تحذير في رسالة الإشارة (من غير ما يمنعها)
"""
from __future__ import annotations

import pandas as pd

# أوزان النماذج (مجموعها بيتسقّط على 12 كحد أقصى)
_W = {
    "engulf": 3, "star": 3, "soldiers": 3,
    "pierce": 2, "pin": 2, "maru": 2, "tweezer": 2,
    "inside": 1, "harami": 1,
    "bigbody": 2, "close": 1, "wick": 1, "mom": 1, "expand": 1,
}


def scan(df: pd.DataFrame, direction: str, p: dict | None = None) -> dict:
    """يفحص آخر شموع ويبحث عن نماذج البرايس أكشن وعلم نفس الشموع.
    يرجع: {"bonus": int, "findings": [أسباب متوافقة], "against": [تحذيرات معاكسة]}"""
    if df is None or len(df) < 30:
        return {"bonus": 0, "findings": [], "against": []}

    bull = direction == "CALL"
    t = df.tail(25)
    o = [float(x) for x in t["open"]]
    h = [float(x) for x in t["high"]]
    l = [float(x) for x in t["low"]]
    c = [float(x) for x in t["close"]]

    o1, h1, l1, c1 = o[-1], h[-1], l[-1], c[-1]
    o2, h2, l2, c2 = o[-2], h[-2], l[-2], c[-2]
    o3, h3, l3, c3 = o[-3], h[-3], l[-3], c[-3]
    b1, b2, b3 = abs(c1 - o1), abs(c2 - o2), abs(c3 - o3)
    r1, r2 = h1 - l1, h2 - l2

    bodies = [abs(c[i] - o[i]) for i in range(len(o))]
    ranges_ = [h[i] - l[i] for i in range(len(o))]
    avg_body = sum(bodies[:-1]) / max(len(bodies) - 1, 1)
    avg_range = sum(ranges_[:-1]) / max(len(ranges_) - 1, 1)

    up_wick1, dn_wick1 = h1 - max(o1, c1), min(o1, c1) - l1   # الشوكة العليا/السفلية
    fav1 = (c1 > o1) if bull else (c1 < o1)                    # شمعة في اتجاهنا
    opp1 = (c1 < o1) if bull else (c1 > o1)                    # شمعة عكسنا
    fav2 = (c2 > o2) if bull else (c2 < o2)
    opp2 = (c2 < o2) if bull else (c2 > o2)
    fav3 = (c3 > o3) if bull else (c3 < o3)

    # مسافة الإغلاق داخل الشمعة (1 = إغلاق على الطرف المتطرف)
    rng1 = r1 if r1 > 1e-12 else 1e-12
    close_pos = (c1 - l1) / rng1 if bull else (h1 - c1) / rng1

    findings: list[str] = []
    against: list[str] = []
    score = 0

    def add(key: str, text: str) -> None:
        nonlocal score
        score += _W.get(key, 1)
        findings.append(text)

    # ============ نماذج الاتجاه (متوافقة مع صفقتنا) ============
    # 1) ابتلاع صاعد/هابط
    if fav1 and opp2 and b1 > b2 > 0:
        if (bull and c1 >= o2 and o1 <= c2) or ((not bull) and c1 <= o2 and o1 >= c2):
            add("engulf", "🌱 ابتلاع صاعد/هابط (Engulfing) — بلع شمعة العكس")

    # 2) نجمة الصباح/المساء (3 شموع انعكاس)
    opp3 = (c3 < o3) if bull else (c3 > o3)
    mid_small = b2 < 0.45 * max(b3, 1e-12)
    if opp3 and mid_small and fav1:
        mid_pt = (o3 + c3) / 2
        if (bull and c1 > mid_pt and c1 > o3) or ((not bull) and c1 < mid_pt and c1 < o3):
            add("star", "⭐ نجمة انعكاس (Morning/Evening Star)")

    # 3) ثلاثة جنود/غربان متتاليين
    if fav1 and fav2 and fav3:
        if (bull and c1 > c2 > c3 and o1 < o2 < o3 + (h3 - l3)) or \
           ((not bull) and c1 < c2 < c3):
            add("soldiers", "🎖3 شموع متتالية قوية (جنود/غربان)")

    # 4) اختراق خط الوسط / خط الاختراق
    if fav1 and opp2 and b2 > 0:
        mid2 = (o2 + c2) / 2
        if bull and o1 < c2 and c1 > mid2 and c1 < o2:
            add("pierce", "🌤 خط الاختراق (Piercing Line)")
        if (not bull) and o1 > c2 and c1 < mid2 and c1 > o2:
            add("pierce", "☁️ غطاء سحابة داكنة (Dark Cloud)")

    # 5) Pin Bar / مطرقة / نجمة ساق
    fav_wick = dn_wick1 if bull else up_wick1
    opp_wick = up_wick1 if bull else dn_wick1
    if fav_wick >= 2.0 * b1 and b1 > 0 and opp_wick <= 0.8 * b1 and r1 > 0:
        add("pin", "📌 رفض شرائي/بيعي قوي (Pin Bar)")

    # 6) ماروبوزو (سيطرة كاملة على الشمعة)
    if fav1 and b1 >= 0.9 * r1 and r1 > 0:
        add("maru", "💪 ماروبوزو — سيطرة كاملة على الشمعة")

    # 7) ملقط (Tweezer) عند الطرف
    if abs(l1 - l2) <= 0.12 * max(b1, b2, 1e-12) and fav1 and fav2:
        add("tweezer", "🪏 ملقط ارتداد (Tweezer Bottom/Top)")

    # 8) شمعة داخلية (ضغط قبل تصعيد)
    if r1 < 0.6 * r2 and r2 > 0:
        add("inside", "📦 شمعة داخلية — ضغط قبل التصعيد")

    # 9) هرمي (Harami)
    if b1 < 0.5 * b2 and min(o1, c1) > min(o2, c2) and max(o1, c1) < max(o2, c2):
        add("harami", "🎎 نمط هرمي — تراجع في التقلب")

    # ============ علم نفس الشموع ============
    # 10) جسم ضخم = اقتناع عالي
    if avg_body > 0 and b1 >= 1.8 * avg_body and fav1:
        add("bigbody", "🔥 جسم شمعة ضخم — قوة اقتناع عالية")

    # 11) إغلاق مسيطر (قريب من الطرف المواتي)
    if fav1 and close_pos >= 0.7 and r1 > 0:
        add("close", "🚪 إغلاق مسيطر — المشترين/البائعين قفلوا بقوة")

    # 12) ارتداد رافع (رفض للأسفل/للأعلى)
    if b1 > 0 and fav_wick >= 1.5 * b1 and fav_wick > opp_wick:
        add("wick", "🪝 ارتداد رافع — رفض واضطراب في الاتجاه المعاكس")

    # 13) زخم متتالي
    if fav1 and fav2 and fav3:
        add("mom", "🔁 زخم متتالي — 3 شموع في نفس الاتجاه")

    # 14) اتساع نطاق = دخول سيولة
    if avg_range > 0 and r1 >= 1.5 * avg_range:
        add("expand", "📈 اتساع نطاق الشمعة — دخول سيولة")

    # ============ إشارات معاكسة (تحذير فقط) ============
    if opp1 and b1 > b2 > 0 and ((not bull and c1 >= o2 and o1 <= c2) or (bull and c1 <= o2 and o1 >= c2)):
        against.append("🔴 ابتلاع معاكس قوي ظهر معنا")
    fav_wick_opp = up_wick1 if bull else dn_wick1
    if fav_wick_opp >= 2.0 * b1 and b1 > 0:
        against.append("⚠️ رفض معاكس قوي على الشمعة الأخيرة")
    if opp1 and opp2 and ((c3 < o3) if bull else (c3 > o3)):
        against.append("⛔ 3 شموع معاكسة في اتجاه معاكس لصفقتنا")
    if r1 > 0 and b1 / r1 < 0.1:
        against.append("⚖️ دوجي — تردد في السوق (خطر انعكاس)")

    return {"bonus": min(score, 12), "findings": findings, "against": against}
