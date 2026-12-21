"""
pullback.py — استراتيجية "الارتداد مع الترند" (Trend Pullback) لفريم 5 دقايق.

الفكرة (مبنية على أساس منطقي، مش على نتيجة مثبتة — النتايج الفعلية هتتقاس في سجل المرشحين):
  1) الاتجاه الكبير: ساعة + 4 ساعات + فريم الدخول (5د) كلهم في نفس الاتجاه.
  2) تراجع: السعر لمس منطقة EMA21 (±عرض ATR) خلال آخر كام شمعة، من غير ما يكسر الاتجاه.
  3) تأكيد الاستئناف: آخر شمعة 5د مقفولة اتجاهها مع الترند، جسمها كفاية، وأقفلت فوق/تحت EMA9.
  4) قوة اتجاه: ADX كفاية + RSI مش متشبع ضد الاتجاه.
  5) حماية: سقف يومي للصفقات، ووقف بعد خسارات ورا بعض.

بيطلّع أحداث بنفس شكل strategy.analyze_pair (SIGNAL / FILTERED) فبيدخل في نفس خط الإرسال والتتبع والسجل.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

import learning
from strategy import ema, rsi, atr, adx, trend_bias, _minute_atr

DEFAULTS = {
    "enabled": True,
    "entry_tf": 300,
    "duration_min": 10,
    "duration_options": [5, 10, 15, 20, 30, 45, 60],   # المدة بتتختار لكل إشارة من 5 دقايق لساعة (كلهم بيتسجلوا كمرشحين لقياس الأنسب بالأرقام)
    "duration_lookback_min": 600,   # بنقيس آخر كام دقيقة عشان نختار أنسب مدة لنفس الاتجاه
    "duration_min_samples": 30,
    "session_end_hm": "20:00",      # الصفقة لازم تخلص قبل نهاية الجلسة (توقيت القاهرة)
    "entry_delay_allow_min": 10,    # هامش للتأخير بين توليد الإشارة والدخول الفعلي
    "loss_cooldown_minutes": 60,    # بعد خسارة على زوج: مفيش إشارة جديدة على نفس الزوج لمدة ساعة
    "confirm_distance_atr": 0.15,   # السعر لازم يبعد عن نقطة الدخول لصالح الصفقة قبل الإرسال
    "send_lead_seconds": 30,        # الإشارة بتتبعت قبل شمعة الدخول بالمهلة دي
    "pairs": [],                # فاضي = كل الأزواج
    "max_data_lag_sec": 240,    # لو آخر شمعة دقيقة أقدم من كده البيانات متأخرة → مفيش إشارة
    "ema_slow": 21, "ema_fast": 9,
    "touch_atr": 0.30,        # القرب من EMA21 (بوحدة ATR) يتحسب لمس
    "lookback_candles": 4,    # اللمس لازم يكون خلال آخر N شموع
    "min_body_ratio": 0.45,   # جسم شمعة التأكيد ÷ مداها
    "min_adx": 22,
    "rsi_max_buy": 70, "rsi_min_buy": 40,
    "rsi_min_sell": 30, "rsi_max_sell": 60,
    "max_signals_per_day": 8,
    "stop_after_losses": 3,
    "cooldown_minutes": 20,
    "allowed_hours_utc": [7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17],   # لندن + نيويورك
    "blocked_hours_utc": [],
}


def _cfg(p: dict) -> dict:
    c = dict(DEFAULTS)
    c.update(p.get("pullback", {}) or {})
    return c


def _hi_bias(cbtf: dict, p: dict, tf: int):
    """اتجاه فريم أعلى (ساعة/4س) من شموع الدقيقة — None لو البيانات ناقصة (ساعتها نرفض)."""
    try:
        from data_feed import resample
        df = cbtf.get(tf)
        if df is None:
            df = resample(cbtf[60], tf)
            cbtf[tf] = df
        if len(df) < 24:
            return None
        return trend_bias(df, p, tf)
    except Exception:
        return None


def day_guard(trades: list[dict], cfg: dict, tz: str = "Africa/Cairo", now: float | None = None) -> str | None:
    """يرجّع سبب المنع (نص) لو وصلنا السقف اليومي أو خسارات ورا بعض، وإلا None."""
    now = now or time.time()
    zone = ZoneInfo(tz)
    today = datetime.fromtimestamp(now, zone).date()
    todays = [t for t in trades
              if t.get("kind", "pullback") == "pullback" and t.get("opened_at")
              and datetime.fromtimestamp(t["opened_at"], zone).date() == today]
    if len(todays) >= int(cfg["max_signals_per_day"]):
        return f"وصلنا السقف اليومي ({cfg['max_signals_per_day']} صفقات)"
    closed = sorted((t for t in todays if t.get("status") in ("WIN", "LOSS")),
                    key=lambda t: t.get("closed_at") or 0)
    n = int(cfg["stop_after_losses"])
    if n and len(closed) >= n and all(t["status"] == "LOSS" for t in closed[-n:]):
        return f"{n} خسارات ورا بعض — وقف لباقي اليوم"
    return None


def select_live_pairs(p: dict, fetch, qcfg: dict | None = None, now: float | None = None,
                      stop_when_full: bool = True):
    """يختار الأزواج اللي بياناتها لايف (مش متأخرة) ومتحركة، من قايمة مرشحين مرتبة بالسيولة، لحد max_pairs.
    ليه؟ بيانات Yahoo لبعض الأزواج بتيجي متأخرة ~10 دقايق (عقود آجلة) أو ناقصة — وإشارة على سعر قديم مالهاش قيمة.
    يرجع (القايمة, audit لكل مرشح)."""
    import features
    c = _cfg(p)
    cands = list(c.get("pairs_candidates") or c.get("pairs") or [])
    want = int(c.get("max_pairs", 8))
    max_age = float(c.get("live_max_age_sec", 180))
    now = now or time.time()
    chosen: list[str] = []
    audit: dict = {}
    for pair in cands:
        if stop_when_full and len(chosen) >= want:
            break
        info: dict = {}
        try:
            df = fetch(pair, rng="1d")
        except Exception as e:
            df = None
            info["error"] = str(e)[:60]
        if df is None or len(df) < 120:
            info.update(live=False, why="مفيش بيانات كفاية")
            audit[pair] = info
            continue
        age = now - (df["time"].iloc[-1].timestamp() + 60)
        info.update(age_sec=round(age), candles=len(df), src=df.attrs.get("source_symbol"))
        ok_q = True
        if qcfg and qcfg.get("enabled", True):
            try:
                ok_q, qi = features.pair_quality(df, qcfg)
                info["quality"] = qi
                if not ok_q and qi.get("activity", 0) == 0 and qi.get("volume_pips", 0) >= 0.5:
                    ok_q = True           # نفس قاعدة live_runner
            except Exception:
                ok_q = True
        info["live"] = bool(age <= max_age)
        info["quality_ok"] = bool(ok_q)
        if info["live"] and ok_q and len(chosen) < want:
            chosen.append(pair)
            info["selected"] = True
        audit[pair] = info
    return chosen, audit


def _options(c: dict) -> list[int]:
    return sorted({int(x) for x in (c.get("duration_options") or []) if 5 <= int(x) <= 60})


def _wilson_lo(k: int, n: int, z: float = 1.0) -> float:
    if n <= 0:
        return 0.0
    p = k / n
    d = 1 + z * z / n
    m = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5)
    return max(0.0, (p + z * z / (2 * n) - m) / d)


def _minutes_left(now: float, c: dict, tz: str) -> float:
    """كام دقيقة فاضلة لنهاية الجلسة (بعد خصم هامش تأخير الدخول). 999 = مفيش حد."""
    try:
        hm = str(c.get("session_end_hm") or "")
        if not hm:
            return 999.0
        cur = datetime.fromtimestamp(now, ZoneInfo(tz))
        eh, em = [int(x) for x in hm.split(":")]
        end = cur.replace(hour=eh, minute=em, second=0, microsecond=0)
        return (end - cur).total_seconds() / 60.0 - float(c.get("entry_delay_allow_min", 10))
    except Exception:
        return 999.0


def pick_duration(df1: pd.DataFrame, direction: str, c: dict, minutes_left: float):
    """يختار أنسب مدة (5 دقايق → ساعة) لنفس الاتجاه من سلوك آخر ساعات على الزوج نفسه.
    لكل مدة: بنشوف كام مرة السعر كان بعد المدة دي في اتجاهنا (دخول كل 5 دقايق في آخر duration_lookback_min)،
    ونختار الأعلى بحد أدنى Wilson (z=1). ده وصف لآخر ساعات مش توقّع — والقياس الحقيقي بيتجمّع في سجل المرشحين.
    يرجع (المدة, نسبة النجاح التاريخية, عدد الحالات) — المدة None لو الجلسة هتقفل قبل أقصر مدة.
    """
    opts = [d for d in _options(c) if d <= minutes_left]
    if not opts:
        return None, None, 0
    look = int(c.get("duration_lookback_min", 600))
    need = int(c.get("duration_min_samples", 30))
    cl = df1["close"].to_numpy(dtype=float)[-(look + 61):]
    sgn = 1.0 if direction == "CALL" else -1.0
    best = None
    for d in opts:
        if len(cl) <= d + 5:
            continue
        mv = ((cl[d:] - cl[:-d]) * sgn)[::5]
        n = len(mv)
        if n < need:
            continue
        w = int((mv > 0).sum())
        score = _wilson_lo(w, n, 1.0)
        if best is None or score > best[0] + 1e-9:       # تعادل → الأقصر
            best = (score, d, w / n, n)
    if best is None:
        d0 = int(c.get("duration_min", 10))
        return max([o for o in opts if o <= d0] or [opts[0]]), None, 0
    return best[1], best[2], best[3]


def scan(pair: str, cbtf: dict[int, pd.DataFrame], ps: dict, p: dict,
         quality: dict | None = None, trades: list[dict] | None = None,
         now: float | None = None) -> list[dict]:
    """يفحص زوج واحد. يرجّع [] أو [حدث SIGNAL/FILTERED]. ps بتتحدث بـ pb_last_candle/pb_last_ts."""
    c = _cfg(p)
    if not c["enabled"]:
        return []
    now = now or time.time()
    tf = int(c["entry_tf"])
    df5 = cbtf.get(tf)
    df1 = cbtf.get(60)
    if df5 is None or df1 is None or len(df5) < 60:
        return []

    st = ps.setdefault("pb_stats", {})

    def _count(k: str) -> None:        # عدادات تشخيص: ليه مفيش إشارات؟ (بتتحفظ في live_state.json)
        st[k] = st.get(k, 0) + 1

    # شمعة 5د آخر مقفولة: بنعتبرها مكتملة بس لو شمعة الدقيقة الأخيرة فيها وصلت (Yahoo بيتأخر دقيقة-اتنين)
    t1 = int(df1["time"].iloc[-1].timestamp())
    last_open = int(df5["time"].iloc[-1].timestamp())
    complete = t1 >= last_open + tf - 60
    closed = df5 if complete else df5.iloc[:-1]
    if len(closed) < 60:
        return []
    if now - (t1 + 60) > float(c["max_data_lag_sec"]):
        _count("stale_data")
        return []                       # بيانات متأخرة → سعر الدخول مش موثوق
    candle_ts = int(closed["time"].iloc[-1].timestamp())
    if ps.get("pb_last_candle") == candle_ts:
        return []                       # نفس الشمعة اتفحصت
    ps["pb_last_candle"] = candle_ts
    if now - ps.get("pb_last_ts", 0) < c["cooldown_minutes"] * 60:
        return []
    _tr = trades or []
    if any(t.get("pair") == pair and t.get("status") == "OPEN" for t in _tr):
        _count("pair_busy")
        return []                       # فيه صفقة لسه مفتوحة على نفس الزوج
    _lc = float(c.get("loss_cooldown_minutes", 0)) * 60
    if _lc and any(t.get("pair") == pair and t.get("status") == "LOSS"
                   and now - float(t.get("closed_at") or 0) < _lc for t in _tr):
        _count("after_loss")
        return []                       # خسرنا على الزوج ده من شوية → نستنى (الترند اتكسر غالبًا)

    d = closed.copy()
    d["ema_s"] = ema(d["close"], int(c["ema_slow"]))
    d["ema_f"] = ema(d["close"], int(c["ema_fast"]))
    d["atr"] = atr(d, 14)
    d["rsi"] = rsi(d["close"], 14)
    a5 = float(d["atr"].iloc[-1])
    if not (a5 == a5 and a5 > 0):
        return []
    last = d.iloc[-1]

    # ---- 1) الاتجاه ----
    b5 = 1 if (last["ema_f"] > last["ema_s"] and last["close"] > last["ema_s"]) else \
        -1 if (last["ema_f"] < last["ema_s"] and last["close"] < last["ema_s"]) else 0
    b1h = _hi_bias(cbtf, p, 3600)
    b4h = _hi_bias(cbtf, p, 14400)
    blockers: list[str] = []
    reasons: list[str] = []
    if b1h is None or b4h is None:
        _count("no_htf_data")
        return []                       # بيانات الفريمات العليا ناقصة → مفيش تحليل (مش بنخمّن)
    if not (b5 != 0 and b5 == b1h == b4h):
        _count("no_aligned_trend")
        return []                       # مفيش اتجاه متوافق = مفيش فكرة أصلاً
    direction = "CALL" if b5 == 1 else "PUT"
    sgn = b5
    reasons.append("اتجاه متوافق: 4 ساعات + ساعة + 5 دقايق")

    # ---- 2) تراجع لمس EMA21 ----
    n = int(c["lookback_candles"])
    recent = d.tail(n)
    tol = float(c["touch_atr"]) * a5
    if sgn == 1:
        touched = bool(((recent["low"] - recent["ema_s"]) <= tol).any())
    else:
        touched = bool(((recent["ema_s"] - recent["high"]) <= tol).any())
    if not touched:
        _count("no_pullback")
        return []                       # مفيش تراجع = مفيش فرصة
    reasons.append(f"تراجع للمس منطقة EMA21 خلال آخر {n} شموع")

    # ---- 3) شمعة تأكيد الاستئناف ----
    rng = float(last["high"] - last["low"]) or 1e-12
    body = float(last["close"] - last["open"]) * sgn
    body_ratio = body / rng
    if body <= 0 or body_ratio < float(c["min_body_ratio"]):
        blockers.append("شمعة التأكيد ضعيفة/عكس الاتجاه")
    elif (sgn == 1 and last["close"] <= last["ema_f"]) or (sgn == -1 and last["close"] >= last["ema_f"]):
        blockers.append("الإغلاق لسه ورا EMA9")
    else:
        reasons.append(f"شمعة تأكيد باتجاه الترند (جسم {min(body_ratio, 1.0) * 100:.0f}% من المدى)")

    # ---- 4) قوة الاتجاه + RSI ----
    adx_v = float(adx(d, 14).iloc[-1])
    if adx_v < float(c["min_adx"]):
        blockers.append(f"ADX {adx_v:.0f} أقل من {c['min_adx']} — ترند ضعيف")
    else:
        reasons.append(f"قوة الاتجاه ADX {adx_v:.0f}")
    r = float(last["rsi"])
    if direction == "CALL" and not (c["rsi_min_buy"] <= r <= c["rsi_max_buy"]):
        blockers.append(f"RSI {r:.0f} خارج نطاق الشراء")
    if direction == "PUT" and not (c["rsi_min_sell"] <= r <= c["rsi_max_sell"]):
        blockers.append(f"RSI {r:.0f} خارج نطاق البيع")

    # ---- 5) الساعات + حماية اليوم ----
    hour = datetime.fromtimestamp(now, timezone.utc).hour
    if c["allowed_hours_utc"] and hour not in c["allowed_hours_utc"]:
        blockers.append(f"الساعة {hour}:00 UTC برّه ساعات السيولة")
    if hour in (c["blocked_hours_utc"] or []):
        blockers.append(f"الساعة {hour}:00 UTC نافذة ضعف — دخول جديد ممنوع")
    guard = day_guard(trades or [], c, p.get("_tz", "Africa/Cairo"), now)
    if guard:
        blockers.append(guard)

    # ---- 6) المدة: من 5 دقايق لساعة — الأنسب لنفس الاتجاه، ولازم تخلص قبل نهاية الجلسة ----
    left = _minutes_left(now, c, p.get("_tz", "Africa/Cairo"))
    opts = [d for d in _options(c) if d <= left]
    dur, dur_p, dur_n = pick_duration(df1, direction, c, left)
    if dur is None:
        blockers.append("الجلسة هتقفل قبل ما أقصر صفقة تخلص")
        dur = int(c["duration_min"])
    elif dur_p is not None and dur_p < 0.5:
        blockers.append(f"مفيش مدة بتكسب في آخر {int(c['duration_lookback_min']) // 60} ساعات لنفس الاتجاه (أعلى نسبة {dur_p * 100:.0f}%)")
    elif dur_p is not None:
        reasons.append(f"مدة {dur} دقيقة — الأنسب لنفس الاتجاه في آخر {int(c['duration_lookback_min']) // 60} ساعات "
                       f"(اتجهت صح {dur_p * 100:.0f}% من {dur_n} حالة)")

    # ---- الحدث ----
    entry = float(last["close"])
    atr1 = _minute_atr(df1, p) or 1e-9
    level = float(last["ema_s"])
    swing = float(recent["low"].min()) if sgn == 1 else float(recent["high"].max())
    sl = min(swing, level) - 0.15 * a5 if sgn == 1 else max(swing, level) + 0.15 * a5
    tp = entry + sgn * 1.5 * a5
    risk = abs(entry - sl) or a5
    score = 60 + min(20, int((adx_v - float(c["min_adx"])) * 1.5)) + int(10 * min(1.0, body_ratio / 0.8)) + 10
    biases = {60: trend_bias(df1, p, 60), tf: b5, 3600: b1h, 14400: b4h}
    ev = {
        "type": "FILTERED" if blockers else "SIGNAL",
        "pair": pair, "direction": direction, "kind": "pullback",
        "entry": entry, "sl": sl, "tp": tp, "rr": round(abs(tp - entry) / risk, 2),
        "duration": int(dur), "break_tf": tf,
        "zone": {"top": level + tol, "bottom": level - tol,
                 "touches": int((((recent["low"] - recent["ema_s"]).abs() <= tol) if sgn == 1
                                 else ((recent["ema_s"] - recent["high"]).abs() <= tol)).sum())},
        "notes": [], "warnings": [], "rsi_note": None, "score": 0, "label": "pullback",
        "biases": biases, "quality": quality,
        "quality_detail": {"score": min(score, 95), "grade": "—", "reasons": reasons,
                           "blockers": blockers, "rsi5": round(r, 1)},
        "qscore": min(score, 95), "qgrade": "—", "breakout": {}, "win_prob": 0.0,
        "adx": round(adx_v, 1), "atr1": atr1, "pa": [], "pa_bonus": 0, "features": {},
    }
    ev["hour_utc"] = hour
    ev["variant"] = f"d{int(dur)}"
    ev["alt_durations"] = [int(d) for d in opts if int(d) != int(dur)]      # باقي المدد بتتسجل كمرشحين لقياس الأنسب
    ev["duration_stat"] = {"p": dur_p, "n": dur_n}
    try:
        ev["features"] = learning.features_from_signal(ev)                  # بصمة الإشارة (للتعلّم من الخسارة)
    except Exception:
        ev["features"] = {}
    if blockers:
        ev["reason"] = " | ".join(blockers)
        _count("filtered")
    else:
        ps["pb_last_ts"] = now
        _count("signals")
    return [ev]
