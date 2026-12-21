"""
selfcheck.py — فحص ذاتي على بيانات Yahoo الحقيقية (بيشتغل جوه GitHub Actions).

بيشتغل مرة كل ~20 ساعة أو لما الكود يتغيّر، ويكتب النتيجة في state/selfcheck.json (بتتحفظ في الريبو):
  1) صحة البيانات لكل زوج: عدد الشموع، عمر آخر شمعة، عدد شموع الساعة و4 ساعات (الارتداد محتاج 24 شمعة 4س على الأقل).
  2) باك تيست بنفس كود pullback.scan على آخر أيام البيانات الحقيقية — فحص سلامة (كام إشارة، وكام مرة كسبت لكل مدة).
     العينة صغيرة (البيانات 6 أيام والتحليل محتاج 4 أيام تاريخ) → ده مش دليل ربحية، ده دليل إن الكود شغال على الداتا الحقيقية.
مش بيبعت أي حاجة لتليجرام ومش بيفتح صفقات.
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

import features
import pullback
from data_feed import resample

ROOT = Path(__file__).parent
OUT = ROOT / "state" / "selfcheck.json"
MAX_SECONDS = 170            # حد أقصى لزمن الفحص كله
MIN_HISTORY_1M = 2400        # الباك تيست يبدأ لما يبقى فيه ده كمية شموع دقيقة ظاهرة
HORIZON_MIN = 60             # بنسيب آخر ساعة من البيانات لقياس نتايج المدد


def _code_hash() -> str:
    h = hashlib.sha1()
    for n in ("pullback.py", "live_runner.py", "learning.py", "selfcheck.py", "strategy.py"):
        try:
            h.update((ROOT / n).read_bytes())
        except Exception:
            pass
    return h.hexdigest()[:10]


def maybe_run(cfg: dict, p: dict, fetch, log, force: bool = False, allow_full: bool = True) -> bool:
    """يرجّع True لو اشتغل وكتب النتيجة. allow_full=False (جوه ساعات العمل) → فحص سريع للبيانات بس من غير باك تيست."""
    code = _code_hash()
    try:
        old = json.loads(OUT.read_text())
    except Exception:
        old = {}
    fresh = old.get("code") == code and time.time() - float(old.get("ts", 0)) < 20 * 3600
    if not force and fresh and (old.get("full") or not allow_full):
        return False
    res = run(cfg, p, fetch, log, full=allow_full)
    res["code"] = code
    res["full"] = bool(allow_full)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    return True


def _backtest(pair: str, df, p: dict, c: dict, opts: list[int], t0: float) -> dict:
    times = df["time"].values.astype("datetime64[s]").astype("int64")
    cl = df["close"].to_numpy(dtype=float)
    n = len(df)
    ps: dict = {}
    steps = 0
    sig = filt = 0
    chosen: dict[str, int] = {}
    per_d = {f"d{d}": [0, 0] for d in opts}          # [wins, n] لكل مدة على نفس الإشارات
    chosen_res = [0, 0]
    truncated = False
    if n <= MIN_HISTORY_1M + HORIZON_MIN + 10:
        return {"skipped": "بيانات قليلة للباك تيست"}
    # خطوات كل 5 دقايق: now = حد شمعة الـ5 دقايق + 20 ثانية
    first_ts = int(times[MIN_HISTORY_1M]) // 300 * 300 + 300
    last_ts = int(times[-1]) - HORIZON_MIN * 60
    tn = first_ts
    while tn <= last_ts:
        if time.time() - t0 > MAX_SECONDS:
            truncated = True
            break
        i = int(np.searchsorted(times, tn - 60, side="right")) - 1       # آخر شمعة دقيقة مقفولة عند tn
        if i < MIN_HISTORY_1M or times[i] < tn - 180:                     # فجوة (سوق مقفول)
            tn += 300
            continue
        d1 = df.iloc[max(0, i - 7199): i + 1].reset_index(drop=True)
        cb = {60: d1, 300: resample(d1, 300)}
        now = float(tn + 20)
        steps += 1
        try:
            evs = pullback.scan(pair, cb, ps, p, quality=None, trades=[], now=now)
        except Exception as e:
            return {"error": f"scan فشل: {str(e)[:120]}", "steps": steps}
        for ev in evs:
            if ev["type"] == "FILTERED":
                filt += 1
                continue
            sig += 1
            dsel = int(ev["duration"])
            chosen[f"d{dsel}"] = chosen.get(f"d{dsel}", 0) + 1
            sgn = 1.0 if ev["direction"] == "CALL" else -1.0
            entry = float(ev["entry"])
            for d in sorted({dsel, *(int(x) for x in ev.get("alt_durations") or [])}):
                exp = int(now) + d * 60
                j = int(np.searchsorted(times, exp, side="right")) - 1
                if j <= i or j >= n or times[j] < exp - 120:
                    continue
                win = (cl[j] - entry) * sgn > 0
                if f"d{d}" in per_d:
                    per_d[f"d{d}"][0] += int(win)
                    per_d[f"d{d}"][1] += 1
                if d == dsel:
                    chosen_res[0] += int(win)
                    chosen_res[1] += 1
        tn += 300
    return {"steps": steps, "signals": sig, "filtered": filt, "pb_stats": ps.get("pb_stats", {}),
            "chosen_durations": chosen, "chosen_result": {"wins": chosen_res[0], "n": chosen_res[1]},
            "by_duration": {k: {"wins": v[0], "n": v[1]} for k, v in per_d.items() if v[1]},
            "truncated": truncated}


def run(cfg: dict, p: dict, fetch, log, full: bool = True) -> dict:
    t0 = time.time()
    c = pullback._cfg(p)
    rng = cfg.get("data", {}).get("yahoo_range", "6d")
    q = cfg.get("quality_filter", {})
    sel, audit = pullback.select_live_pairs(p, fetch, q, stop_when_full=not full)
    pairs = sel or list((c.get("pairs") or [])[: int(c.get("max_pairs", 8))])
    opts = pullback._options(c)
    out: dict = {"ts": time.time(), "when_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "range": rng, "pairs": {}, "problems": [], "totals": {}, "live_audit": audit, "selected": sel}
    if len(sel) < 6:
        out["problems"].append(f"أزواج بيانات لايف أقل من 6 ({len(sel)})")
    tot_sig = tot_filt = 0
    tot_d = {f"d{d}": [0, 0] for d in opts}
    for pair in pairs:
        info: dict = {}
        try:
            df = fetch(pair, rng=rng)
        except Exception as e:
            df = None
            info["fetch_error"] = str(e)[:100]
        if df is None or len(df) < 120:
            info["ok"] = False
            out["problems"].append(f"{pair}: مفيش بيانات حقيقية كفاية من Yahoo")
            out["pairs"][pair] = info
            continue
        last = df["time"].iloc[-1]
        info.update(ok=True, candles_1m=len(df), first=str(df["time"].iloc[0]), last=str(last),
                    last_age_min=round((time.time() - last.timestamp()) / 60, 1),
                    source=df.attrs.get("source_symbol"))
        try:
            info["candles_1h"] = len(resample(df, 3600))
            info["candles_4h"] = len(resample(df, 14400))
            ok_q, qi = features.pair_quality(df, q)
            info["quality_ok"] = bool(ok_q)
            info["quality"] = qi
        except Exception as e:
            info["resample_error"] = str(e)[:100]
        if int(info.get("candles_4h", 0)) < 24:
            out["problems"].append(f"{pair}: شموع 4 ساعات {info.get('candles_4h')} أقل من 24 — الارتداد مش هيشتغل على الزوج ده")
        bt = _backtest(pair, df, p, c, opts, t0) if full else {"skipped": "فحص سريع جوه ساعات العمل — الباك تيست الكامل بعد نهاية الجلسة"}
        info["backtest"] = bt
        if "error" in bt:
            out["problems"].append(f"{pair}: {bt['error']}")
        tot_sig += int(bt.get("signals", 0))
        tot_filt += int(bt.get("filtered", 0))
        for k, v in (bt.get("by_duration") or {}).items():
            tot_d[k][0] += v["wins"]
            tot_d[k][1] += v["n"]
        out["pairs"][pair] = info
        log(f"🔎 فحص ذاتي {pair}: {info.get('candles_1m')} شمعة | 4س={info.get('candles_4h')} | "
            f"باك تيست: {bt.get('signals', '—')} إشارة / {bt.get('filtered', '—')} مرفوضة")
    out["totals"] = {"signals": tot_sig, "filtered": tot_filt,
                     "by_duration": {k: {"wins": v[0], "n": v[1]} for k, v in tot_d.items() if v[1]}}
    out["seconds"] = round(time.time() - t0, 1)
    return out
