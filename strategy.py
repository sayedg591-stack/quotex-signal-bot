"""
محرك الاستراتيجية (v3) — كسر متعدد الفريمات + إعادة اختبار
============================================================
التحليل بيشتغل على الأربع فريمات (1د / 5د / 15د / 30د):
1) الاتجاه: كل فريم بيحدد اتجاهه بـ EMA (20/50 للصغير، 9/21 للكبير).
   - فريم عاكس = إلغاء.
   - لازم الفريمات الأساسية (1/5/15) تتفق مع اتجاه الكسر على الأقل.
2) الكسر: بيتم فحص **كل فريم** — لو حصل كسر على أي فريم، ده هو "فريم الكسر".
   - تجميع: لو أكتر من فريم اتكسروا في نفس المنطقة → نأخد أعلى فريم (أقوى).
3) إعادة الاختبار: على فريم الكسر نفسه (الشمعة اللي بتلمس المنطقة وتقفل براها).
4) المدة التقديرية: بتتحدد من فريم الكسر (أساس) × سلوك الزوج التاريخي (تعديل):
   - كسر 1د → النطاق الأساسي قصير | 5د → متوسط | 15د → أطول | 30د → الأطول
   - مع تعديل حسب سرعة الزوج الفعلية في قطع مسافة الهدف.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import pandas as pd
from quality import grade_signal
from breakout_verdict import assess_breakout
import learning
import price_action

TF_LABELS = {60: "1د", 300: "5د", 900: "15د", 1800: "30د", 3600: "1س", 14400: "4س"}


# ------------------------------- مؤشرات -------------------------------

def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def ema_params(tf: int, p: dict) -> tuple[int, int]:
    if tf >= p.get("htf_from", 900):
        return p.get("ema_fast_htf", 9), p.get("ema_slow_htf", 21)
    return p["ema_fast"], p["ema_slow"]


def rsi(s: pd.Series, n: int = 14) -> pd.Series:
    d = s.diff()
    gain = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, 1e-12)
    return 100 - (100 / (1 + rs))


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def add_indicators(df: pd.DataFrame, p: dict, tf: int = 60) -> pd.DataFrame:
    df = df.copy()
    f, s = ema_params(tf, p)
    df["ema_f"] = ema(df["close"], f)
    df["ema_s"] = ema(df["close"], s)
    df["rsi"] = rsi(df["close"], p["rsi_period"])
    df["atr"] = atr(df, p["atr_period"])
    return df


# ------------------------- 1) اتجاه كل فريم -------------------------

def trend_bias(df: pd.DataFrame, p: dict, tf: int = 60) -> int:
    f, s = ema_params(tf, p)
    if len(df) < s + 3:
        return 0
    d = add_indicators(df, p, tf)
    last = d.iloc[-1]
    if last["ema_f"] > last["ema_s"] and last["close"] > last["ema_f"]:
        return 1
    if last["ema_f"] < last["ema_s"] and last["close"] < last["ema_f"]:
        return -1
    return 0


def biases_all(cbtf: dict[int, pd.DataFrame], p: dict) -> dict[int, int]:
    return {tf: trend_bias(df, p, tf) for tf, df in cbtf.items()}




def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    """مؤشر قوة الاتجاه (ADX): فوق 25 = ترند قوي، أقل من 20 = تذبذب."""
    up = df["high"].diff()
    down = -df["low"].diff()
    plus_dm = ((up > down) & (up > 0)) * up
    minus_dm = ((down > up) & (down > 0)) * down
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - df["close"].shift()).abs(),
                    (df["low"] - df["close"].shift()).abs()], axis=1).max(axis=1)
    atr_n = tr.ewm(alpha=1 / n, adjust=False).mean()
    plus_di = 100 * (plus_dm.ewm(alpha=1 / n, adjust=False).mean() / atr_n.replace(0, 1e-12))
    minus_di = 100 * (minus_dm.ewm(alpha=1 / n, adjust=False).mean() / atr_n.replace(0, 1e-12))
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-12)
    return dx.ewm(alpha=1 / n, adjust=False).mean()


# ---------------------- 2) مناطق الدعم/المقاومة ----------------------

def _pivot_prices(df: pd.DataFrame, k: int) -> list[float]:
    h, l = df["high"].values, df["low"].values
    pts = []
    for i in range(k, len(df) - k):
        if h[i] == h[i - k:i + k + 1].max():
            pts.append(float(h[i]))
        if l[i] == l[i - k:i + k + 1].min():
            pts.append(float(l[i]))
    return pts


def build_zones(df: pd.DataFrame, atr_last: float, p: dict) -> list[dict]:
    tol = max(p["zone_tol_atr"] * atr_last, 1e-12)
    zones: list[dict] = []
    for price in sorted(_pivot_prices(df, p["pivot_k"])):
        placed = False
        for z in zones:
            if z["bottom"] - tol <= price <= z["top"] + tol:
                z["top"] = max(z["top"], price)
                z["bottom"] = min(z["bottom"], price)
                z["touches"] += 1
                placed = True
                break
        if not placed:
            zones.append({"top": price, "bottom": price, "touches": 1})
    for z in zones:
        z["id"] = round((z["top"] + z["bottom"]) / 2, 5)
    out = [z for z in zones if z["touches"] >= p["min_touches"]]
    return [z for z in out if (z["top"] - z["bottom"]) <= p["zone_max_width_atr"] * atr_last]


# ------------------ 3) فحص الكسر على كل فريم ------------------

# ==================== محرك خطوط الترند المائلة ====================
# ترند صاعد: خط يربط قيعان صاعدة (اتجاه موجب) — كسره لأسفل = إشارة هبوط
# ترند هابط: خط يربط قمم هابطة (اتجاه سالب) — كسره لأعلى = إشارة صعود
# شرط الصلاحية: 3 لمسات على الأقل + الخط قريب من السعر الحالي.

def _pivots_with_idx(df: pd.DataFrame, k: int) -> tuple[list, list]:
    highs, lows = [], []
    h, l = df["high"].values, df["low"].values
    for i in range(k, len(df) - k):
        if h[i] == h[i - k:i + k + 1].max():
            highs.append((i, float(h[i])))
        if l[i] == l[i - k:i + k + 1].min():
            lows.append((i, float(l[i])))
    return highs, lows


def _count_touches(pts: list, slope: float, intercept: float, tol: float) -> int:
    n = 0
    for x, y in pts:
        if abs((slope * x + intercept) - y) <= tol:
            n += 1
    return n


def _dedupe_lines(lines: list, tol: float, last_x: int = 0) -> list:
    """إزالة الخطوط شبه المتطابقة: نفس النوع + قيمة متقاربة عند آخر شمعة + ميل متقارب."""
    out = []
    for ln in lines:
        dup = False
        v_now = ln["slope"] * last_x + ln["intercept"]
        for o in out:
            o_now = o["slope"] * last_x + o["intercept"]
            same_kind = ln["kind"] == o["kind"]
            close_val = abs(v_now - o_now) <= tol * 1.5
            close_slope = abs(ln["slope"] - o["slope"]) <= 1e-7
            if same_kind and close_val and close_slope:
                dup = True
                break
        if not dup:
            out.append(ln)
    return out


def find_trendlines(df: pd.DataFrame, atr_last: float, p: dict) -> list[dict]:
    """يكشف خطوط الترند النشطة القريبة من السعر الحالي."""
    k = p.get("tl_pivot_k", 2)
    tol = p.get("tl_tol_atr", 0.35) * atr_last
    min_touches = p.get("tl_min_touches", 3)
    lookback = p.get("tl_lookback", 120)
    max_dist = p.get("tl_max_dist_atr", 2.5)

    if len(df) < 30:
        return []
    w = df.tail(lookback).reset_index(drop=True)
    highs, lows = _pivots_with_idx(w, k)
    last_x = len(w) - 1
    price_now = float(w["close"].iloc[-1])
    cands = []

    # ترند صاعد من القيعان (support)
    for i in range(len(lows) - 1):
        for j in range(i + 1, len(lows)):
            (x1, y1), (x2, y2) = lows[i], lows[j]
            if x2 - x1 < 8:
                continue
            slope = (y2 - y1) / (x2 - x1)
            if slope <= 0:
                continue
            intercept = y1 - slope * x1
            touches = _count_touches(lows, slope, intercept, tol)
            if touches >= min_touches:
                line_now = slope * last_x + intercept
                if abs(price_now - line_now) <= max_dist * atr_last:
                    cands.append({"kind": "support", "slope": slope,
                                  "intercept": intercept, "touches": touches})

    # ترند هابط من القمم (resistance)
    for i in range(len(highs) - 1):
        for j in range(i + 1, len(highs)):
            (x1, y1), (x2, y2) = highs[i], highs[j]
            if x2 - x1 < 8:
                continue
            slope = (y2 - y1) / (x2 - x1)
            if slope >= 0:
                continue
            intercept = y1 - slope * x1
            touches = _count_touches(highs, slope, intercept, tol)
            if touches >= min_touches:
                line_now = slope * last_x + intercept
                if abs(price_now - line_now) <= max_dist * atr_last:
                    cands.append({"kind": "resistance", "slope": slope,
                                  "intercept": intercept, "touches": touches})

    # نرتّب بالأكتر لمسات ونشيل المكرر
    cands.sort(key=lambda c: -c["touches"])
    cands = _dedupe_lines(cands, tol, last_x)
    # نرجّع بحد أقصى 2 خطوط لكل نوع
    sup = [c for c in cands if c["kind"] == "support"][:2]
    res = [c for c in cands if c["kind"] == "resistance"][:2]
    return sup + res


def scan_trendline_breaks(cbtf: dict[int, pd.DataFrame], p: dict) -> list[dict]:
    """كشف كسر خطوط الترند على آخر شمعة مغلقة في كل فريم."""
    if not p.get("tl_enabled", True):
        return []
    found = []
    for tf, df in cbtf.items():
        if len(df) < 40:
            continue
        window = df.tail(max(p.get("zone_lookback", 200), p.get("tl_lookback", 120)))
        a = atr(window, p["atr_period"]).iloc[-1]
        atr_last = float(a) if a == a and a > 0 else 1e-9
        lines = find_trendlines(df, atr_last, p)
        if not lines:
            continue

        last, prev = df.iloc[-1], df.iloc[-2]
        c, pc = float(last["close"]), float(prev["close"])
        buf = p.get("break_buffer_atr", 0.05) * atr_last
        n = len(df)

        for ln in lines:
            # القيمة المتوقعة للخط عند شمعة الإغلاق وشمعة ما قبلها
            w_len = min(len(df), p.get("tl_lookback", 120))
            offset = n - w_len  # الخط محسوب على نافذة منزاحة
            line_now = ln["slope"] * (w_len - 1) + ln["intercept"]
            line_prev = ln["slope"] * (w_len - 2) + ln["intercept"]

            if ln["kind"] == "support" and pc >= line_prev - buf and c < line_now - buf:
                found.append({"tf": tf, "direction": "PUT", "kind": "trendline",
                              "tl_kind": "صاعد", "line_price": line_now,
                              "slope": ln["slope"], "touches": ln["touches"],
                              "break_price": c, "candle_time": last["time"]})
                break
            if ln["kind"] == "resistance" and pc <= line_prev + buf and c > line_now + buf:
                found.append({"tf": tf, "direction": "CALL", "kind": "trendline",
                              "tl_kind": "هابط", "line_price": line_now,
                              "slope": ln["slope"], "touches": ln["touches"],
                              "break_price": c, "candle_time": last["time"]})
                break

    found.sort(key=lambda x: -x["tf"])
    return found



def scan_breaks(cbtf: dict[int, pd.DataFrame], p: dict) -> list[dict]:
    """يفحص آخر شمعة مغلقة في كل فريم: هل فيه كسر لأنهي منطقة؟
    بيرجع قائمة {tf, direction, zone, break_price} مرتبة من الفريم الأعلى للأدنى.
    """
    found = []
    for tf, df in cbtf.items():
        if len(df) < max(p["zone_lookback_need"], p["atr_period"] + 5):
            continue
        window = df.tail(p["zone_lookback"])
        if len(window) < 20:
            continue
        a = atr(window, p["atr_period"]).iloc[-1]
        atr_last = float(a) if a == a and a > 0 else 1e-9
        zones = build_zones(window, atr_last, p)
        if not zones:
            continue
        last, prev = df.iloc[-1], df.iloc[-2]
        c, pc = float(last["close"]), float(prev["close"])
        buf = p["break_buffer_atr"] * atr_last
        for z in zones:
            if pc <= z["top"] and c > z["top"] + buf:
                found.append({"tf": tf, "direction": "CALL", "zone": z,
                              "break_price": c, "candle_time": last["time"]})
                break
            if pc >= z["bottom"] and c < z["bottom"] - buf:
                found.append({"tf": tf, "direction": "PUT", "zone": z,
                              "break_price": c, "candle_time": last["time"]})
                break
    found.sort(key=lambda x: -x["tf"])
    return found


# --------------- 4) إعادة الاختبار على فريم الكسر ---------------

def check_retest(df_tf: pd.DataFrame, st: dict, p: dict) -> str:
    """يفحص شمعة مغلقة جديدة على فريم الكسر:
    RETEST (نجحت إعادة الاختبار) / INVALID / MISSED / PENDING
    """
    if len(df_tf) < 3:
        return "PENDING"
    window = df_tf.tail(p["zone_lookback"])
    a = atr(window, p["atr_period"]).iloc[-1]
    atr_last = float(a) if a == a and a > 0 else 1e-9
    last = df_tf.iloc[-1]
    c = float(last["close"])
    touch = p["retest_touch_atr"] * atr_last
    inv = p["invalidate_atr"] * atr_last

    if st["direction"] == "CALL":
        if c < st["zone_bottom"] - inv:
            return "INVALID"
        if c > st["break_price"] + p["missed_atr"] * atr_last:
            return "MISSED"
        if last["low"] <= st["zone_top"] + touch and c > st["zone_top"] and c > last["open"]:
            return "RETEST"
    else:
        if c > st["zone_top"] + inv:
            return "INVALID"
        if c < st["break_price"] - p["missed_atr"] * atr_last:
            return "MISSED"
        if last["high"] >= st["zone_bottom"] - touch and c < st["zone_bottom"] and c < last["open"]:
            return "RETEST"
    return "PENDING"




def check_trendline_retest(df_tf: pd.DataFrame, st: dict, p: dict) -> str:
    """إعادة اختبار خط الترند على فريم الكسر: RETEST / INVALID / MISSED / PENDING."""
    if len(df_tf) < 10:
        return "PENDING"
    window = df_tf.tail(max(p.get("zone_lookback", 200), p.get("tl_lookback", 120)))
    a = atr(window, p["atr_period"]).iloc[-1]
    atr_last = float(a) if a == a and a > 0 else 1e-9
    tol = p.get("retest_touch_atr", 0.25) * atr_last
    inv = p.get("invalidate_atr", 0.6) * atr_last

    # قيمة الخط عند آخر شمعة (نستخدم الميل المحفوظ + نقطة الكسر)
    w_len = min(len(df_tf), p.get("tl_lookback", 120))
    # نُعيد حساب موقع الخط: بنعرف أنه عدّى من (w_len-1-k, line) — نبني من الميل والكسر
    slope = st.get("slope", 0)
    # نقطة مرجعية: سعر الخط وقت الكسر
    line_break = st.get("line_price", st["break_price"])
    # نُقدّر حركة الخط لكل شمعة جديدة (الميل)
    bars_since_break = (df_tf["time"].iloc[-1] - df_tf["time"].iloc[st.get("break_idx", len(df_tf)-1)]).total_seconds() / 60 if len(df_tf) > 1 else 0
    line_now = line_break + slope * bars_since_break

    last = df_tf.iloc[-1]
    c = float(last["close"])

    if st["direction"] == "CALL":
        if c < line_now - inv:
            return "INVALID"
        if c > st["break_price"] + p.get("missed_atr", 1.2) * atr_last:
            return "MISSED"
        if last["low"] <= line_now + tol and c > line_now:
            return "RETEST"
    else:
        if c > line_now + inv:
            return "INVALID"
        if c < st["break_price"] - p.get("missed_atr", 1.2) * atr_last:
            return "MISSED"
        if last["high"] >= line_now - tol and c < line_now:
            return "RETEST"
    return "PENDING"


# ------------------ 5) المدة حسب فريم الكسر ------------------

def estimate_duration(df_tf: pd.DataFrame, break_tf: int, direction: str, dist: float, p: dict) -> int:
    """المدة (5–30د) = أساس من فريم الكسر:
       كسر 1د → 5-10 | 5د → 10-15 | 15د → 15-22 | 30د → 22-30
       + تعديل بسيط حسب سرعة الزوج الفعلية في قطع مسافة الهدف (تاريخ فريم الكسر).
    """
    base_ranges = p["duration_by_break_tf"]
    lo, hi = base_ranges.get(str(break_tf), base_ranges.get("60", [5, 10]))
    lo, hi = min(lo, p["max_duration"]), min(hi, p["max_duration"])
    if dist <= 0 or len(df_tf) < 60:
        return lo

    horizon = p["max_duration"] + 5
    hi_arr, lo_arr, cl = df_tf["high"].values, df_tf["low"].values, df_tf["close"].values
    n = len(cl)
    times = []
    start_from = max(1, n - 160)
    for i in range(start_from, n - 1):
        tgt = cl[i] + dist if direction == "CALL" else cl[i] - dist
        reach = None
        for j in range(i + 1, min(i + 1 + horizon, n)):
            if (hi_arr[j] >= tgt) if direction == "CALL" else (lo_arr[j] <= tgt):
                reach = j - i
                break
        times.append(reach if reach is not None else horizon)

    times.sort()
    med = times[len(times) // 2]          # وسيط عدد شموع فريم الكسر
    # تحويل لعدد دقائق (شمعة فريم الكسر = break_tf ثانية)
    med_minutes = med * break_tf / 60.0
    # تعديل محدود ليدخل في نطاق الفريم الأساسي
    est = (lo + hi) / 2 + (med_minutes - (lo + hi) / 2) * p.get("duration_blend", 0.35)
    est = min(max(est, lo), hi)
    est = min(max(est, p["min_duration"]), p["max_duration"])
    return int(round(est))


# ------------------ 6) برايس أكشن وتعزيز الثقة ------------------

def pattern_notes(df: pd.DataFrame, direction: str, atr_last: float) -> tuple[list[str], list[str]]:
    sup, warn = [], []
    if len(df) < 3:
        return sup, warn
    last, prev = df.iloc[-1], df.iloc[-2]
    body = abs(last["close"] - last["open"])
    rng = (last["high"] - last["low"]) or 1e-12
    upper = last["high"] - max(last["open"], last["close"])
    lower = min(last["open"], last["close"]) - last["low"]
    bull = last["close"] > last["open"]

    if direction == "CALL":
        if (not (prev["close"] > prev["open"])) and bull \
                and last["close"] >= prev["open"] and last["open"] <= prev["close"]:
            sup.append("شمعة ابتلاع صاعدة")
        if lower > 1.8 * max(body, 1e-12) and lower > upper:
            sup.append("ذيل سفلي طويل = رفض من المنطقة")
        if bull and body / rng > 0.6:
            sup.append("جسم قوي صاعد")
        if df.tail(3).pipe(lambda d: d["close"].iloc[-1] - d["close"].iloc[0]) > 0.5 * atr_last:
            sup.append("3 شموع صاعدة متتالية")
    else:
        if (prev["close"] > prev["open"]) and (not bull) \
                and last["close"] <= prev["open"] and last["open"] >= prev["close"]:
            sup.append("شمعة ابتلاع هابطة")
        if upper > 1.8 * max(body, 1e-12) and upper > lower:
            sup.append("ذيل علوي طويل = رفض من المنطقة")
        if (not bull) and body / rng > 0.6:
            sup.append("جسم قوي هابط")
        if df.tail(3).pipe(lambda d: d["close"].iloc[0] - d["close"].iloc[-1]) > 0.5 * atr_last:
            sup.append("3 شموع هابطة متتالية")
    if rng < 0.45 * atr_last:
        warn.append("شمعة ضيقة (سيولة قليلة)")
    return sup, warn


def rsi_note(df5: pd.DataFrame, direction: str, p: dict) -> str | None:
    if len(df5) < p["rsi_period"] + 2:
        return None
    val = float(rsi(df5["close"], p["rsi_period"]).iloc[-1])
    if direction == "CALL" and 50 < val < 70:
        return f"RSI على 5د داعم ({val:.0f})"
    if direction == "PUT" and 30 < val < 50:
        return f"RSI على 5د داعم ({val:.0f})"
    return None


def score_signal(zone: dict, support_notes: list[str], warn_notes: list[str],
                 has_rsi: bool, break_tf: int) -> tuple[float, str]:
    t = zone["touches"]
    score = 1.0 if t == 2 else (1.5 if t == 3 else 2.0)
    score += min(len(support_notes), 3) * 0.75
    score += 0.5 if has_rsi else 0.0
    score += {60: 0.0, 300: 0.4, 900: 0.8, 1800: 1.2}.get(break_tf, 0.0)  # كسر على فريم أكبر أوثق
    score -= 0.5 * len(warn_notes)
    score = max(0.0, min(score, 5.0))
    label = "قوية ⭐⭐⭐" if score >= 3.5 else ("متوسطة ⭐⭐" if score >= 2 else "عادية ⭐")
    return round(score, 1), label




# ---------------- تقدير الستوب/الهدف من حركة السعر الفعلية ----------------

def _pct(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = int(q * (len(s) - 1))
    return s[idx]



def estimate_duration_v2(df1: pd.DataFrame, break_tf: int, p: dict) -> int:
    """المدة قبل حساب الخروج: نطاق من فريم الكسر + تعديل بمتقلب الزوج (ATR5/ATR1)."""
    lo, hi = p["duration_by_break_tf"].get(str(break_tf), p["duration_by_break_tf"]["60"])
    atr1 = atr(df1, p["atr_period"]).iloc[-1]
    # تعديل بسيط: لو السوق متقلب في الوقت الحالي نضيف القليل
    recent = atr(df1.tail(60), p["atr_period"]).iloc[-1]
    long_ = atr(df1.tail(300), p["atr_period"]).iloc[-1] if len(df1) >= 300 else recent
    if recent and long_ and long_ > 0:
        ratio = float(recent / long_)
        if ratio > 1.2:      # تقلب عالي → وقت أطول
            lo, hi = lo + 2, hi + 3
        elif ratio < 0.8:    # هدوء → وقت أقصر
            lo, hi = max(5, lo - 2), max(8, hi - 3)
    est = (lo + hi) // 2
    est = int(min(max(est, p["min_duration"]), p["max_duration"]))
    # شموع 5 دقائق كاملة بس: 5/10/15/20/25/30 (مش 9-14-19)
    est = int(round(est / 5.0)) * 5
    return int(max(5, min(int(p["max_duration"]), est)))


def estimate_win_probability(df1: pd.DataFrame, direction: str, duration_min: int) -> tuple[float, float, float]:
    """احتمال النجاح في تداول ثنائي بمدة ثابتة (نهج كيوتكس):
    من تاريخ الزوج — لو دخلنا في كل لحظة بنفس الاتجاه لمدة duration_min،
    كام مرة انتهت الصفقة في اتجاهنا؟ + متوسط أقصى حركة مواتية/معاكسة.
    بيرجع (win_prob, avg_fav, avg_adv) كنسبة من السعر.
    """
    n = len(df1)
    horizon = max(int(duration_min), 3)
    if n < 100:
        return 0.5, 0.0, 0.0
    start = max(1, n - 500)
    cl, hi, lo = df1["close"].values, df1["high"].values, df1["low"].values
    wins, favs, advs = 0, [], []
    for i in range(start, n - horizon):
        entry = cl[i]
        end_px = cl[i + horizon]
        if direction == "CALL":
            wins += end_px > entry
            favs.append(hi[i + 1:i + horizon + 1].max() - entry)
            advs.append(entry - lo[i + 1:i + horizon + 1].min())
        else:
            wins += end_px < entry
            favs.append(entry - lo[i + 1:i + horizon + 1].min())
            advs.append(hi[i + 1:i + horizon + 1].max() - entry)
    total = len(favs) or 1
    prob = wins / total
    fav = sum(favs) / total / max(cl[-1], 1e-9)
    adv = sum(advs) / total / max(cl[-1], 1e-9)
    return prob, fav, adv


# -------------------------- التنسيق الرئيسي --------------------------

def _consume(ps: dict, st: dict, p: dict) -> None:
    """يعلّم المنطقة إنها 'مُستهلكة' — عشان ميتكتشفش تاني لمدة معينة."""
    import time as _t
    consumed = ps.setdefault("consumed", {})
    zkey = f"{st['break_tf']}|{st.get('id')}|{st['direction']}"
    consumed[zkey] = _t.time()
    # تنظيف قديم
    cutoff = _t.time() - 7200
    for k in list(consumed):
        if consumed[k] < cutoff:
            consumed.pop(k, None)


def _minute_atr(df1: pd.DataFrame, p: dict) -> float:
    w = df1.tail(p["zone_lookback"])
    a = atr(w, p["atr_period"]).iloc[-1]
    return float(a) if a == a and a > 0 else 0.0


def _align_bias(cbtf: dict, biases: dict, tf: int, p: dict):
    """اتجاه فريم التطابق المطلوب (ساعة/4ساعه) — بيتحسب مرة ويتسجل في الحالة.
    بيرجع None لو البيانات ناقصة (مش متاح ≠ رفض — بنكمل ساعتها)."""
    if tf in biases:
        return biases[tf]
    try:
        from data_feed import resample
        df_hi = resample(cbtf[60], tf)
        if len(df_hi) < 24:
            biases[tf] = None
        else:
            cbtf[tf] = df_hi
            biases[tf] = trend_bias(df_hi, p, tf)
    except Exception:
        biases[tf] = None
    return biases[tf]


def analyze_pair(pair: str, cbtf: dict[int, pd.DataFrame], ps: dict, p: dict,
                 quality: dict | None = None) -> tuple[list[dict], dict]:
    """الدورة الكاملة لزوج واحد. cbtf = {فريم: شموع}.
    بيرجع (أحداث, حالة محدثة)."""
    events: list[dict] = []
    tf_break = p["execution_tf"]
    df1 = cbtf[tf_break]

    if len(df1) < max(p["ema_slow"], p["zone_lookback_need"]) + 5:
        return events, ps

    now = time.time()
    biases = biases_all(cbtf, p)

    # ---------- كسر جديد؟ (فحص كل الفريمات: مناطق أفقية + خطوط ترند) ----------
    if not ps.get("break"):
        zone_breaks = scan_breaks(cbtf, p)
        tl_breaks = scan_trendline_breaks(cbtf, p)
        # ندمجهم ونرتّب بالفريم الأعلى
        breaks = zone_breaks + tl_breaks
        breaks.sort(key=lambda x: -x["tf"])
        for b in breaks:
            tf_dir = 1 if b["direction"] == "CALL" else -1
            # شرط التطابق: كل الفريمات من5د ل4س لازم تتوافق مع الإشارة وقت التأكيد
            is_tl = b.get("kind") == "trendline"
            zone_info = b["zone"] if "zone" in b else {
                "top": b["line_price"], "bottom": b["line_price"],
                "touches": b["touches"], "id": round(b["line_price"], 5)}
            # منع إعادة اكتشاف نفس الكسر (بعد إلغاء/بطلان) لمدة ساعة
            consumed = ps.get("consumed", {})
            zkey = f"{b['tf']}|{zone_info['id']}|{b['direction']}"
            if now - consumed.get(zkey, 0) < p.get("zone_consumed_minutes", 60) * 60:
                continue

            ps["break"] = {
                "direction": b["direction"],
                "break_tf": b["tf"],
                "kind": b.get("kind", "zone"),
                "tl_kind": b.get("tl_kind"),
                "slope": b.get("slope", 0),
                "line_price": b.get("line_price"),
                "zone_top": zone_info["top"], "zone_bottom": zone_info["bottom"],
                "touches": zone_info["touches"],
                "break_price": b["break_price"],
                "break_ts": b["candle_time"].timestamp(),
                "expiry": now + p["retest_expiry_minutes"] * 60,
                "id": zone_info["id"],
            }
            events.append({"type": "BREAK", "pair": pair, "direction": b["direction"],
                           "break_tf": b["tf"], "kind": b.get("kind", "zone"),
                           "tl_kind": b.get("tl_kind"),
                           "zone": zone_info, "biases": biases,
                           "touches": zone_info["touches"],
                           "break_price": b["break_price"], "quality": quality})
            break

    # ---------- إعادة اختبار/إلغاء/فوات على فريم الكسر ----------
    st = ps.get("break")
    if st:
        if now > st["expiry"]:
            _consume(ps, st, p)
            ps["break"] = None
            events.append({"type": "EXPIRED", "pair": pair})
        else:
            btf = st["break_tf"]
            df_tf = cbtf.get(btf)
            if df_tf is not None:
                # نفحص بس لو فيه شمعة جديدة على فريم الكسر
                last_ts = df_tf["time"].iloc[-1].timestamp()
                if last_ts > st.get("last_retest_check", 0):
                    st["last_retest_check"] = last_ts
                    if st.get("kind") == "trendline":
                        res = check_trendline_retest(df_tf, st, p)
                    else:
                        res = check_retest(df_tf, st, p)
                    tf_dir = 1 if st["direction"] == "CALL" else -1
                    if res == "RETEST":
                        # شرط التطابق: كل الفريمات من5د ل4س لازم يوافقوا الإشارة
                        # (بيانات ناقصة على أي فريم = ما اتأكدناش → بنرفض)
                        align_fail = False
                        for atf in (p.get("align_tfs") or []):
                            ab = _align_bias(cbtf, biases, atf, p)
                            if ab != tf_dir:
                                align_fail = True
                                break
                        if align_fail:
                            _consume(ps, st, p)
                            ps["break"] = None
                            _ev_c = {"type": "CANCELED", "pair": pair,
                                     "why": "كل الفريمات (5د→4س) لازم مع اتجاه الإشارة"}
                            try:    # بيانات للسجل الافتراضي (shadow) — لو فشلت مايتأثرش أي حاجة
                                _ev_c["shadow"] = _shadow_info(pair, cbtf, st, p, "align")
                            except Exception:
                                pass
                            events.append(_ev_c)
                        else:
                            bv = assess_breakout(direction=st["direction"], break_tf=btf,
                                                 st=st, df_tf=df_tf, df1=cbtf[60],
                                                 biases=biases, p=p)
                            if bv.get("verdict") == "false":
                                _consume(ps, st, p)
                                ps["break"] = None
                                events.append({"type": "FILTERED", "pair": pair,
                                               "zone": {"id": st.get("id")},
                                               "reason": "كسر كاذب: " + " | ".join(
                                                   r.replace("✖ ", "") for r in bv.get("reasons", [])[:2]),
                                               "breakout": bv})
                            else:
                                sig = _make_signal(pair, cbtf, ps, st, p, biases, quality, bv=bv)
                                events.append(sig)
                                _consume(ps, st, p)
                                ps["break"] = None
                    elif res in ("INVALID", "MISSED"):
                        _consume(ps, st, p)
                        ps["break"] = None
                        events.append({"type": res, "pair": pair,
                                       "why": "رجوع جوه المنطقة" if res == "INVALID" else "السعر ابتعد"})
                    else:
                        ps["break"] = st
    return events, ps


def _shadow_info(pair: str, cbtf: dict, st: dict, p: dict, blocker: str) -> dict:
    """بيانات كسر اتلغى قبل ما يتحوّل لإشارة — للسجل الافتراضي (قياس أثر الفلتر)."""
    btf = st["break_tf"]
    df_tf = cbtf[btf]
    return {
        "pair": pair, "direction": st["direction"], "kind": st.get("kind", "zone"),
        "entry": float(df_tf.iloc[-1]["close"]), "break_tf": btf,
        "duration": estimate_duration_v2(cbtf[60], btf, p),
        "adx": round(float(adx(df_tf, 14).iloc[-1]), 1) if len(df_tf) > 30 else 0.0,
        "blockers": [blocker],
    }


def _make_signal(pair: str, cbtf: dict[int, pd.DataFrame], ps: dict, st: dict,
                 p: dict, biases: dict, quality: dict | None, bv: dict | None = None) -> dict:
    btf = st["break_tf"]
    df_tf = cbtf[btf]
    df1 = cbtf[60]
    last = df_tf.iloc[-1]
    entry = float(last["close"])
    atr1 = _minute_atr(df1, p) or 1e-9
    atr_break = float(atr(df_tf.tail(p["zone_lookback"]), p["atr_period"]).iloc[-1]) or atr1

    direction = st["direction"]

    # 1) المدة (حسب فريم الكسر + تقلب الزوج)
    duration = estimate_duration_v2(df1, btf, p)

    # 2) احتمال النجاح في تداول ثنائي بنفس المدة (نهج كيوتكس)
    win_prob, avg_fav, avg_adv = estimate_win_probability(df1, direction, duration)

    # 3) مستويات مرجعية للعرض/الحماية (مش شرط النتيجة)
    fav_dist = max(avg_fav * entry, 0.8 * atr1)
    adv_dist = max(avg_adv * entry, 1.0 * atr1)
    zone_edge = st["zone_bottom"] if direction == "CALL" else st["zone_top"]
    if direction == "CALL":
        sl = min(entry - adv_dist, zone_edge - 0.15 * atr1)
        tp = entry + fav_dist
    else:
        sl = max(entry + adv_dist, zone_edge + 0.15 * atr1)
        tp = entry - fav_dist
    risk = abs(entry - sl) or atr1

    rr = abs(tp - entry) / risk
    support, warn = pattern_notes(df_tf, direction, atr_break)
    rn = rsi_note(cbtf.get(300, df1), direction, p)
    score, label = score_signal(st, support, warn, rn is not None, btf)

    # فحص الكسر الحقيقي/الكاذب — الحكم النهائي + الأسباب
    if bv is None:
        bv = assess_breakout(direction=direction, break_tf=btf, st=st,
                             df_tf=df_tf, df1=df1, biases=biases, p=p)

    # قوة الترند على فريم الكسر — فلتر إضافي
    adx_val = float(adx(df_tf, 14).iloc[-1]) if len(df_tf) > 30 else 0.0

    # تقييم الجودة الصارم 0-100
    qd = grade_signal(
        pair=pair, direction=direction, break_tf=btf,
        zone={"top": st["zone_top"], "bottom": st["zone_bottom"], "touches": st["touches"]},
        entry=entry, sl=sl, tp=tp,
        df_break=df_tf, df_5=cbtf.get(300, df1), df_15=cbtf.get(900, df1),
        biases=biases, quality_info=quality, p=p,
    )

    # فلاتر الإعدادات اللي كانت متسجلة في الكود بدون تطبيق — دلوقتي شغالة:
    min_adx_v = float(p.get("min_adx") or 0)
    if min_adx_v and adx_val < min_adx_v:
        qd.setdefault("blockers", []).append(
            f"ADX {adx_val:.0f} أقل من {min_adx_v:.0f} — ترند ضعيف")
    # نافذة الضعف12-15 UTC (14-17 القاهرة): تاريخيًا44% فوز فقط — دخول جديد ممنوع
    _bh = p.get("blocked_hours_utc") or []
    _hu = datetime.now(timezone.utc).hour
    if _hu in _bh:
        qd.setdefault("blockers", []).append(
            f"الساعة {_hu}:00 UTC نافذة ضعف — دخول جديد ممنوع (14:00-17:00 القاهرة)")
    # min_win_prob متقف عليه: القياس ده مبيتنبأش بالربح (مجاله0.46-0.55)
    # وعتبة0.58 كانت هتقفل83% من الإشارات — ADX شغال وده الكافي
    qd["passed"] = qd.get("score", 0) >= p.get("min_quality_score", 70) and not qd.get("blockers")

    # نماذج البرايس أكشن + علم نفس الشموع — زائد قوة للجودة (مش شرط دخول)
    try:
        pa = price_action.scan(df_tf, direction, p)
    except Exception:
        pa = {"bonus": 0, "findings": [], "against": []}
    if pa.get("findings"):
        bonus = min(int(pa.get("bonus", 0)), 12)
        qd["score"] = int(min(100, qd.get("score", 0) + bonus))
        s = qd["score"]
        qd["grade"] = ("A+ ⭐⭐⭐ — فرصة استثنائية" if s >= 85 else
                       "A ⭐⭐ — جودة عالية" if s >= 75 else
                       "B+ — جيدة" if s >= 65 else
                       "B — متوسطة" if s >= 55 else "C — ضعيفة")
        # نفس معادلة الجودة: الدرجة + مفيش عوائق
        qd["passed"] = qd["score"] >= p.get("min_quality_score", 70) and not qd.get("blockers")

    ev = {
        "type": "SIGNAL", "pair": pair, "direction": direction,
        "kind": st.get("kind", "zone"), "tl_kind": st.get("tl_kind"),
        "entry": entry, "sl": sl, "tp": tp, "rr": rr,
        "duration": duration, "break_tf": btf,
        "zone": {"top": st["zone_top"], "bottom": st["zone_bottom"], "touches": st["touches"]},
        "notes": support, "warnings": (warn or []) + list(pa.get("against", [])[:2]),
        "rsi_note": rn,
        "score": score, "label": label, "biases": biases, "quality": quality,
        "quality_detail": qd,
        "qscore": qd["score"], "qgrade": qd["grade"],
        "breakout": bv,
        "win_prob": round(win_prob, 3),
        "adx": round(adx_val, 1),
        "atr1": round(float(atr1), 8),
        "pa": list(pa.get("findings", [])),
        "pa_bonus": int(pa.get("bonus", 0) or 0),
    }

    # بصمة الإشارة للتعلّم من الأنماط
    ev["features"] = learning.features_from_signal(ev)
    # فلتر صارم: الإشارة الضعيفة ماتتبعتش
    if not qd["passed"]:
        ev["type"] = "FILTERED"
        ev["reason"] = f"جودة {qd['score']}/100 أقل من الحد ({p.get('min_quality_score', 70)}) أو يوجد عائق: " +                        ("، ".join(qd["blockers"]) if qd["blockers"] else "—")
    return ev
