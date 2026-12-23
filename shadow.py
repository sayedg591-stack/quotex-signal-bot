"""
shadow.py — سجل المرشحين (candidates ledger): بيقيس أثر كل فلتر بالأرقام مش بالتخمين.

الفكرة: كل إشارة البوت وصل لها (اتنفذت أو اتمنعت بسبب فلتر) بنسجّلها كصفقة افتراضية
بنفس الدخول والمدة ونقيّمها بنفس طريقة tracker (سعر لحظة الانتهاء). بعد كام يوم نقدر نقول:
  • لما ADX كان ضعيف، الإشارات دي كسبت كام%؟ مقابل اللي عدّت؟
  • نافذة الساعات 12–14 UTC فعلًا ضعيفة ولا كانت صدفة؟
من غير ده، أي فلتر جديد بيتحط بعد 3–4 خسارات هو تخمين، وبيخلّي النتايج أسوأ لما السوق يتغير.

بيتخزن في logs/shadow_trades.json (وبيتنسخ في state/ زي باقي الملفات) — ومش بيأثر على أي إشارة حقيقية.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

LEDGER = Path(__file__).parent / "logs" / "shadow_trades.json"
MAX_KEEP = 2500
DEDUPE_SECONDS = 1200        # نفس الزوج/الاتجاه/الحالة مايتسجلش أكتر من مرة كل 20 دقيقة
_EVAL_EVERY = 60             # التقييم مرة كل دقيقة بالكتير (عشان مانضغطش على Yahoo)
_last_eval = 0.0

# نص العائق (عربي من quality.py/strategy.py) → كود ثابت للتحليل
_CODES = [
    ("درس خسارة", "lesson"),
    ("مفيش مدة", "duration"),
    ("ADX", "adx"), ("نافذة ضعف", "hour"), ("تتوافق", "align"), ("متطابقة", "align"),
    ("RSI", "rsi"), ("منطقة معاكسة", "opp_zone"), ("سيولة", "liquidity"),
    ("عائد/مخاطرة", "rr"), ("بعيد", "far_entry"), ("أقل من الحد", "score"),
    ("برّه ساعات", "hour"), ("شمعة التأكيد", "candle"), ("الإغلاق لسه", "candle"),
    ("وصلنا السقف", "daily_guard"), ("خسارات ورا بعض", "daily_guard"),
]


def classify(text: str) -> str:
    for needle, code in _CODES:
        if needle in str(text):
            return code
    return "other"


def load() -> list[dict]:
    try:
        return json.loads(LEDGER.read_text())
    except Exception:
        return []


def _save(rows: list[dict]) -> None:
    LEDGER.parent.mkdir(exist_ok=True)
    LEDGER.write_text(json.dumps(rows[-MAX_KEEP:], default=str))


def candidate_from_event(ev: dict) -> dict | None:
    """يطلّع بيانات المرشح من حدث SIGNAL / FILTERED / CANCELED (لو فيه بيانات كفاية)."""
    t = ev.get("type")
    if t in ("SIGNAL", "FILTERED") and ev.get("entry") and ev.get("duration"):
        qd = ev.get("quality_detail") or {}
        codes = sorted({classify(b) for b in (qd.get("blockers") or [])})
        if t == "FILTERED" and not codes:
            codes = ["score"]
        return {"pair": ev["pair"], "direction": ev["direction"], "entry": float(ev["entry"]),
                "duration_min": int(ev["duration"]), "break_tf": ev.get("break_tf"),
                "blockers": codes, "passed": t == "SIGNAL",
                "adx": ev.get("adx"), "qscore": ev.get("qscore"), "kind": ev.get("kind", "zone"),
                "variant": ev.get("variant"), "aligned_all": ev.get("aligned_all"),
                "biases": {str(k): v for k, v in (ev.get("biases") or {}).items()}}
    if t == "CANCELED" and isinstance(ev.get("shadow"), dict):
        s = ev["shadow"]
        if s.get("entry") and s.get("duration"):
            return {"pair": s["pair"], "direction": s["direction"], "entry": float(s["entry"]),
                    "duration_min": int(s["duration"]), "break_tf": s.get("break_tf"),
                    "blockers": list(s.get("blockers") or ["align"]), "passed": False,
                    "adx": s.get("adx"), "qscore": None, "kind": s.get("kind", "zone")}
    return None


def log_candidate(ev: dict, now: float | None = None) -> dict | None:
    c = candidate_from_event(ev)
    if not c:
        return None
    now = now or time.time()
    rows = load()
    for r in reversed(rows):
        if now - r.get("opened_at", 0) > DEDUPE_SECONDS:
            break
        if (r["pair"], r["direction"], r["passed"], r.get("variant")) == \
           (c["pair"], c["direction"], c["passed"], c.get("variant")):
            return None
    c.update(id=int(now * 1000), opened_at=now, expires_at=now + c["duration_min"] * 60,
             hour_utc=time.gmtime(now).tm_hour, status="OPEN", shadow=True)
    rows.append(c)
    _save(rows)
    return c


def update(fetch_df, now: float | None = None, force: bool = False) -> int:
    """يقيّم المرشحين اللي مدتهم خلصت (نفس منطق tracker.update_trades). يرجّع عدد اللي اتقيّموا."""
    global _last_eval
    now = now or time.time()
    if not force and now - _last_eval < _EVAL_EVERY:
        return 0
    _last_eval = now
    rows = load()
    due = [r for r in rows if r.get("status") == "OPEN" and now >= r["expires_at"]]
    if not due:
        return 0
    cache: dict = {}
    done = 0
    for r in due:
        pair = r["pair"]
        if pair not in cache:
            cache[pair] = fetch_df(pair)
        df = cache[pair]
        if df is None or len(df) < 3:
            continue
        t = df["time"]
        if getattr(t.dtype, "tz", None) is not None:
            t = t.dt.tz_convert("UTC").dt.tz_localize(None)
        t = t.astype("datetime64[s]").astype("int64")
        if df[t >= r["opened_at"]].empty:
            continue
        exp = df[t <= r["expires_at"]]
        px = float(exp["close"].iloc[-1]) if not exp.empty else float(df["close"].iloc[-1])
        entry = r["entry"]
        move = (px - entry) if r["direction"] == "CALL" else (entry - px)
        r.update(status="WIN" if move > 0 else ("LOSS" if move < 0 else "DRAW"),
                 closed_at=now, close_price=px, outcome_pct=round(move / entry * 100, 3))
        done += 1
    if done:
        _save(rows)
    return done


def copy_to_state(root: Path) -> None:
    """ينسخ السجل للريبو مع دمج بالـ id (مايضيعش سجل جلسة تانية)."""
    src, dst = root / "logs" / "shadow_trades.json", root / "state" / "shadow_trades.json"
    if not src.exists():
        return
    try:
        local = json.loads(src.read_text())
        remote = json.loads(dst.read_text()) if dst.exists() else []
        have = {r.get("id") for r in local}
        extra = [r for r in remote if r.get("id") not in have]
        if extra:
            local = sorted(local + extra, key=lambda r: r.get("opened_at", 0))
            src.write_text(json.dumps(local[-MAX_KEEP:], default=str))
        dst.parent.mkdir(exist_ok=True)
        dst.write_text(json.dumps(local[-MAX_KEEP:], default=str))
    except Exception:
        import shutil
        shutil.copy2(src, dst)
