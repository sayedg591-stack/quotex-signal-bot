"""
tracker.py v5 — متابعة صفقات بنهج الخيارات الثنائية (كيوتكس):
النتيجة = هل السعر عند **انتهاء المدة** في اتجاه الصفقة؟
  • أعلى من الدخول (CALL) أو أقل (PUT) → ربح ✅
  • العكس → خسارة ❌
+ بنسجل أقصى حركة مواتية/معاكسة حصلت أثناء الصفقة للمعلومة.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

TRADES_FILE = Path(__file__).parent / "logs" / "trades.json"


def load_trades() -> list[dict]:
    try:
        return json.loads(TRADES_FILE.read_text())
    except Exception:
        return []


def save_trades(trades: list[dict]) -> None:
    TRADES_FILE.parent.mkdir(exist_ok=True)
    TRADES_FILE.write_text(json.dumps(trades, indent=1, default=str))


def open_trade(sig: dict) -> dict:
    trades = load_trades()
    trade = {
        "id": int(time.time() * 1000),
        "pair": sig["pair"],
        "direction": sig["direction"],
        "entry": sig["entry"],
        "sl": sig["sl"],
        "tp": sig["tp"],
        "rr": sig["rr"],
        "break_tf": sig["break_tf"],
        "duration_min": sig["duration"],
        "opened_at": time.time(),
        "expires_at": time.time() + sig["duration"] * 60,
        "status": "OPEN",
        "score": sig.get("qscore"),
        "grade": sig.get("qgrade"),
        "win_prob": sig.get("win_prob"),
        "max_fav": None,
        "max_adv": None,
    }
    trades.append(trade)
    save_trades(trades)
    return trade


def update_trades(fetch_df) -> list[dict]:
    """يرجع الصفقات اللي خلصت دورتها (بعد انتهاء المدة)."""
    trades = load_trades()
    finished = []
    changed = False
    now = time.time()

    for tr in trades:
        if tr["status"] != "OPEN":
            continue
        df = fetch_df(tr["pair"])
        if df is None or len(df) < 3:
            continue

        t = df["time"]
        if getattr(t.dtype, "tz", None) is not None:
            t = t.dt.tz_convert("UTC").dt.tz_localize(None)
        t = t.astype("datetime64[s]").astype("int64")
        seg = df[t >= tr["opened_at"]]
        if seg.empty:
            continue

        # حركة مواتية/معاكسة أثناء الصفقة (معلومة)
        entry = tr["entry"]
        if tr["direction"] == "CALL":
            tr["max_fav"] = round((seg["high"].max() - entry) / entry * 100, 3)
            tr["max_adv"] = round((seg["low"].min() - entry) / entry * 100, 3)
        else:
            tr["max_fav"] = round((entry - seg["low"].min()) / entry * 100, 3)
            tr["max_adv"] = round((entry - seg["high"].max()) / entry * 100, 3)

        if now >= tr["expires_at"]:
            # سعر عند أقرب شمعة لوقت الانتهاء (أو آخر سعر متاح)
            exp = df[t <= tr["expires_at"]]
            px = float(exp["close"].iloc[-1]) if not exp.empty else float(df["close"].iloc[-1])
            move = (px - entry) if tr["direction"] == "CALL" else (entry - px)
            status = "WIN" if move > 0 else ("LOSS" if move < 0 else "DRAW")
            tr.update(status=status, closed_at=now, close_price=px,
                      outcome_pct=round(move / entry * 100, 3))
            finished.append(tr)
            changed = True

    if changed:
        save_trades(trades)
    return finished


def stats() -> dict:
    trades = [x for x in load_trades() if x["status"] in ("WIN", "LOSS", "DRAW")]
    wins = [x for x in trades if x["status"] == "WIN"]
    losses = [x for x in trades if x["status"] == "LOSS"]
    draws = [x for x in trades if x["status"] == "DRAW"]
    n = len(trades)
    return {
        "total": n,
        "wins": len(wins),
        "losses": len(losses),
        "draws": len(draws),
        "winrate": round(len(wins) / n * 100, 1) if n else 0.0,
        "avg_pct": round(sum(x.get("outcome_pct", 0) or 0 for x in trades) / n, 3) if n else 0.0,
    }


def stats_today(tz: str = "Africa/Cairo") -> dict:
    """إحصائيات النهارده بس (بوقيت مصر) — الصفقات اللي فتحت النهارده.
    اللي فتح امبارح مش داخل هنا خالص (المطلوب: إحصائيات يومية)."""
    from schedule_utils import _now
    try:
        start = _now(tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    except Exception:
        start = 0.0
    trades = [x for x in load_trades()
              if x["status"] in ("WIN", "LOSS", "DRAW") and x.get("opened_at", 0) >= start]
    wins = [x for x in trades if x["status"] == "WIN"]
    losses = [x for x in trades if x["status"] == "LOSS"]
    draws = [x for x in trades if x["status"] == "DRAW"]
    n = len(trades)
    return {
        "total": n,
        "wins": len(wins),
        "losses": len(losses),
        "draws": len(draws),
        "winrate": round(len(wins) / n * 100, 1) if n else 0.0,
        "avg_pct": round(sum(x.get("outcome_pct", 0) or 0 for x in trades) / n, 3) if n else 0.0,
    }


def open_count() -> int:
    return sum(1 for t in load_trades() if t["status"] == "OPEN")


def next_expiry() -> float | None:
    """أقرب وقت انتهاء لصفقة مفتوحة — عشان البوت يصحى ويقيّمها فورًا."""
    xs = [t["expires_at"] for t in load_trades() if t.get("status") == "OPEN"]
    return min(xs) if xs else None
