"""
learning.py — نظام التعلّم من الخسائر
=====================================
1) تشخيص أسباب الخسارة (تحليل ما بعد الصفقة).
2) تسجيل "دروس" من نمط الإشارة (pattern) اللي خسرت.
3) قبل أي إشارة جديدة: لو النمط ده خسر قبل كده بشكل متكرر → تتلغي أو تتحذر.
=> الخسارة ما تتكررش بنفس الشكل.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

LESSONS_FILE = Path(__file__).parent / "logs" / "lessons.json"


# ------------------------- أدوات مساعدة -------------------------

def load_lessons() -> dict:
    try:
        return json.loads(LESSONS_FILE.read_text())
    except Exception:
        return {}


def save_lessons(d: dict) -> None:
    LESSONS_FILE.parent.mkdir(exist_ok=True)
    LESSONS_FILE.write_text(json.dumps(d, indent=1, ensure_ascii=False))


def _adx_band(adx: float) -> str:
    if adx < 18:
        return "ضعيف"
    if adx < 25:
        return "متوسط"
    return "قوي"


def _rsi_band(rsi: float) -> str:
    if rsi is None:
        return "غيرمعروف"
    if rsi >= 70:
        return "تشبع-شراء"
    if rsi >= 55:
        return "قوي"
    if rsi > 45:
        return "محايد"
    if rsi > 30:
        return "ضعيف"
    return "تشبع-بيع"


def _session(hour_utc: int) -> str:
    if 0 <= hour_utc < 8:
        return "آسيا"
    if 8 <= hour_utc < 13:
        return "لندن"
    if 13 <= hour_utc < 17:
        return "لندن+نيويورك"
    if 17 <= hour_utc < 21:
        return "نيويورك"
    return "هادئة"


def features_from_signal(sig: dict) -> dict:
    """يستخرج بصمة الإشارة اللي هنستخدمها في مطابقة الدروس والمتعلّم منه."""
    qd = sig.get("quality_detail") or {}
    return {
        "pair": sig["pair"],
        "direction": sig["direction"],
        "break_tf": sig["break_tf"],
        "adx": float(sig.get("adx") or 0),
        "adx_band": _adx_band(float(sig.get("adx") or 0)),
        "rsi5": qd.get("rsi5"),
        "rsi_band": _rsi_band(qd.get("rsi5")),
        "qscore": int(sig.get("qscore") or 0),
        "win_prob": float(sig.get("win_prob") or 0),
        "touches": sig["zone"]["touches"],
        "session": _session(int(time.gmtime().tm_hour)),
        "hour": int(time.gmtime().tm_hour),
    }


def pattern_keys(f: dict) -> list[str]:
    """مفاتيح الأنماط اللي هنعلّم منها (كل مفتاح = فئة قابلة للتكرار)."""
    tf = f["break_tf"]
    return [
        f"tf{tf}|adx:{f['adx_band']}",
        f"tf{tf}|session:{f['session']}|{f['direction']}",
        f"tf{tf}|rsi:{f['rsi_band']}|{f['direction']}",
        f"tf{tf}|touches{'>=3' if f['touches'] >= 3 else '2'}",
        f"pair{f['pair']}|{f['direction']}",
    ]


def describe_key(key: str) -> str:
    """وصف عربي مقروء للنمط."""
    parts = key.split("|")
    if parts[0].startswith("pair"):
        out = [f"زوج {parts[0][4:]}"]
    else:
        tf = parts[0].replace("tf", "")
        tf_min = f"{int(tf)//60}دقيقة" if tf.isdigit() else tf
        out = [f"كسر على فريم {tf_min}"]
    for p in parts[1:]:
        if p.startswith("adx:"):
            out.append(f"ترند {p.split(':')[1]}")
        elif p.startswith("session:"):
            out.append(f"جلسة {p.split(':')[1]}")
        elif p.startswith("rsi:"):
            out.append(f"RSI {p.split(':')[1]}")
        elif p.startswith("touches"):
            out.append(f"ارتدادات {p.replace('touches','')}")
        elif p.startswith("pair"):
            out.append(p.replace("pair", ""))
        elif p in ("CALL", "PUT"):
            out.append("صعود" if p == "CALL" else "هبوط")
    return " + ".join(out)


# ------------------------- فحص قبل الإرسال -------------------------

def check_lessons(f: dict, cfg: dict) -> tuple[bool, str | None, str | None]:
    """قبل إرسال إشارة: هل النمط ده علّمنا إنه خاسر؟
    - الحظر يحتاج **نمطين مترابطين على الأقل** (مثلاً: فريم + ترند ضعيف) عشان ميتحظرش إشارات كويسة بالغلط.
    - النجاح في إشارة مشابهة بيخفض وزن الدرس تدريجياً (يتعلم إن الظروف اتغيرت).
    يرجع (blocked, block_reason, warning)
    """
    lessons = load_lessons()
    rules = cfg.get("learning", {})
    min_block = rules.get("min_samples_block", 3)
    block_wr = rules.get("block_winrate", 0.35)
    warn_wr = rules.get("warn_winrate", 0.45)
    ttl_h = float(rules.get("ttl_hours") or 0)       # الدرس بيتنسي لو مفيش عيّنة جديدة بعد المدة دي (بيرجع يتجرّب)

    keys = pattern_keys(f)
    bad = []   # keys ضعيفة بعينة كافية
    warn_key = None
    for key in keys:
        st = lessons.get(key)
        if not st:
            continue
        if ttl_h and time.time() - float(st.get("last") or 0) > ttl_h * 3600:
            continue
        n = st.get("wins", 0) + st.get("losses", 0)
        if n < 2:
            continue
        wr = st["wins"] / n
        if n >= min_block and wr <= block_wr:
            bad.append((n, wr, key, st.get("desc") or describe_key(key)))
        elif wr <= warn_wr and (warn_key is None or n > warn_key[0]):
            warn_key = (n, wr, key, st.get("desc") or describe_key(key))

    # حظر فقط لو فيه نمطين مختلفين على الأقل من نفس البصمة
    distinct = []
    seen_pairs = set()
    for n, wr, key, desc in bad:
        stem = key.split("|", 1)[-1]  # نشيل جزء الفريم لو موجود كبداية
        if key.split("|")[0] in seen_pairs and len(bad) > 2:
            continue
        seen_pairs.add(key.split("|")[0])
        distinct.append((n, wr, key, desc))

    if len(distinct) >= 2:
        # رتّب بالأكثر خسارة
        distinct.sort(key=lambda x: -x[0])
        n1, wr1, k1, d1 = distinct[0]
        n2, wr2, k2, d2 = distinct[1]
        return True, (f"نمط خاسر متكرر: ({d1}) + ({d2}) — "
                      f"خسر {round((1-wr1)*n1)}/{n1} و{round((1-wr2)*n2)}/{n2} في المرات السابقة"), None

    if warn_key:
        n, wr, key, desc = warn_key
        return False, None, f"تحذير: نمط مشابه خسر قبل كده ({desc}) — نجاحه {round(wr*100)}% من {n}"

    return False, None, None


# ------------------------- بعد نهاية الصفقة -------------------------

def analyze_loss(trade: dict, biases_now: dict | None = None,
                 df_now=None) -> list[str]:
    """تشخيص أسباب الخسارة من بيانات لحظة الدخول + حالة السوق وقت الإغلاق."""
    ctx = trade.get("ctx") or {}
    reasons: list[str] = []

    adx = ctx.get("adx") or 0
    if adx and adx < 18:
        reasons.append(f"اتجاه ضعيف وقت الدخول (ADX {adx:.0f}) — كان سوق متذبذب")

    # ---- شكل حركة السعر بعد الدخول (بالنقاط) — ده اللي بيفرّق بين خسارة وخسارة ----
    try:
        pair = str(trade.get("pair", ""))
        pip = 0.01 if "JPY" in pair else 0.0001
        entry = float(trade.get("entry") or 0)
        sgn = 1.0 if trade.get("direction") == "CALL" else -1.0
        out_pips = (float(trade["close_price"]) - entry) / pip * sgn if trade.get("close_price") is not None else None
        fav_pips = float(trade.get("max_fav") or 0) / 100.0 * entry / pip
        adv_pips = abs(float(trade.get("max_adv") or 0)) / 100.0 * entry / pip
        dur = int(trade.get("duration_min") or 0)
        if out_pips is not None and out_pips < 0:
            loss = -out_pips
            if loss <= 1.5:
                reasons.append(f"خسارة بفارق بسيط ({loss:.1f} نقطة) — الاتجاه كان صح تقريبًا والفرق في توقيت الانتهاء")
                if dur >= 30 and adv_pips >= 4 * max(loss, 0.5):
                    reasons.append(f"السعر ضرب ضدنا -{adv_pips:.1f} نقطة في النص ورجع قريب من الدخول — المدة ({dur}د) طويلة")
            elif fav_pips < 1.5:
                reasons.append(f"السعر ما مشيش في اتجاهنا خالص (أقصى +{fav_pips:.1f} نقطة) — الارتداد فشل من أول لحظة")
            elif fav_pips >= 3 and adv_pips >= 1.5 * fav_pips:
                reasons.append(f"اتحرك لصالحنا +{fav_pips:.1f} نقطة وبعدين انعكس -{adv_pips:.1f} نقطة — الحركة ماكملتش")
            else:
                reasons.append(f"السعر اتحرك ضدنا -{adv_pips:.1f} نقطة وقفل بخسارة {loss:.1f} نقطة (أقصى حركة لصالحنا +{fav_pips:.1f})")
    except Exception:
        pass

    rsi5 = ctx.get("rsi5")
    if rsi5 is not None:
        if trade["direction"] == "CALL" and rsi5 >= 68:
            reasons.append(f"دخلت صعود وRSI قرب التشبع ({rsi5:.0f}) — متأخر في الحركة")
        if trade["direction"] == "PUT" and rsi5 <= 32:
            reasons.append(f"دخلت هبوط وRSI قرب التشبع ({rsi5:.0f}) — متأخر في الحركة")

    hour = ctx.get("hour")
    if hour is not None and (hour < 4 or hour >= 21):
        reasons.append("وقت سيولة ضعيفة (جلسة هادئة) — حركة عشوائية")

    # هل الفريم الكبير اتعكس بعد الدخول؟
    if biases_now:
        dir_val = 1 if trade["direction"] == "CALL" else -1
        for tf in (1800, 900):
            b = biases_now.get(tf)
            if b is not None and b == -dir_val:
                reasons.append(f"الفريم {tf//60}د اتعكس ضد الصفقة بعد الدخول")
                break

    # حجم شمعة الكسر
    body_ratio = ctx.get("break_body_ratio")
    if body_ratio is not None and body_ratio > 1.8:
        reasons.append("شمعة الكسر كانت ممتدة (دخول متأخر بعد الحركة)")

    # جودة على الحد
    if (ctx.get("qscore") or 0) and ctx["qscore"] < 75:
        reasons.append(f"جودة الإشارة كانت على الحد ({ctx['qscore']}/100)")

    if not reasons:
        reasons.append("حركة عكسية سريعة من غير إشارة مسببة — تقلب مفاجئ في السوق")
    return reasons[:4]


def record_lesson(trade: dict, reasons: list[str], cfg: dict) -> tuple[str, list[str]]:
    """يحدّث دروس الأنماط بعد خسارة. بيرجع (وصف الدرس، الأنماط المحظورة)."""
    f = trade.get("features") or {}
    if not f:
        return "", []
    lessons = load_lessons()
    blocked_descs = []
    primary_desc = ""
    for key in pattern_keys(f):
        st = lessons.setdefault(key, {"desc": describe_key(key), "wins": 0, "losses": 0})
        st["losses"] += 1
        st["last"] = time.time()
        st["last_reasons"] = reasons[:2]
        n = st["wins"] + st["losses"]
        wr = st["wins"] / n if n else 0
        if n >= cfg.get("learning", {}).get("min_samples_block", 3) and \
                wr <= cfg.get("learning", {}).get("block_winrate", 0.35):
            blocked_descs.append(st["desc"])
        if not primary_desc:
            primary_desc = st["desc"]
    save_lessons(lessons)
    return primary_desc or describe_key(pattern_keys(f)[0]), blocked_descs


def record_win(trade: dict) -> None:
    """يحدّث دروس الأنماط بعد ربح (عشان الإحصاء يبقى عادل)."""
    f = trade.get("features") or {}
    if not f:
        return
    lessons = load_lessons()
    for key in pattern_keys(f):
        st = lessons.setdefault(key, {"desc": describe_key(key), "wins": 0, "losses": 0})
        st["wins"] += 1
        st["last"] = time.time()
    save_lessons(lessons)


def lessons_summary() -> str:
    """ملخص الدروس المحفوظة (للإحصائيات)."""
    lessons = load_lessons()
    items = []
    for k, v in lessons.items():
        n = v.get("wins", 0) + v.get("losses", 0)
        if n >= 2:
            wr = round(v["wins"] / n * 100)
            items.append(f"{v.get('desc', k)}: {wr}% ({n})")
    return "\n".join(sorted(items, key=lambda s: -int(s.split('(')[-1].rstrip(')')))) if items else "لسه مفيش دروس كافية"
