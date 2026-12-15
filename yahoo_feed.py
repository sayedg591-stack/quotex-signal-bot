"""
yahoo_feed.py — بيانات شموع حقيقية من Yahoo Finance
=====================================================
مع نظام احتياطي ذكي: بعض رموز السبوت (=X) بتدي شموع ميتة (open=high=low=close).
لو حصل كده، بنجرب الفيوتشرز CME (نفس حركة الزوج الأصلي).
"""
from __future__ import annotations

import time as _t

import pandas as pd
import requests

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"}

BASE = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}"

# الأزواج المدعومة
SYMBOL_MAP = {
    "EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "USDJPY=X",
    "AUDUSD": "AUDUSD=X", "USDCAD": "USDCAD=X", "USDCHF": "USDCHF=X",
    "EURJPY": "EURJPY=X", "GBPJPY": "GBPJPY=X", "NZDUSD": "NZDUSD=X",
    "EURGBP": "EURGBP=X", "AUDJPY": "AUDJPY=X", "EURCHF": "EURCHF=X",
    "EURAUD": "EURAUD=X", "EURCAD": "EURCAD=X", "EURNZD": "EURNZD=X",
    "GBPAUD": "GBPAUD=X", "GBPCAD": "GBPCAD=X", "GBPCHF": "GBPCHF=X",
    "GBPNZD": "GBPNZD=X", "AUDCAD": "AUDCAD=X", "AUDCHF": "AUDCHF=X",
    "AUDNZD": "AUDNZD=X", "CADJPY": "CADJPY=X", "CADCHF": "CADCHF=X",
    "NZDJPY": "NZDJPY=X", "NZDCAD": "NZDCAD=X", "NZDCHF": "NZDCHF=X",
    "CHFJPY": "CHFJPY=X",
    "BTCUSD": "BTC-USD", "ETHUSD": "ETH-USD", "SOLUSD": "SOL-USD",
}

# بدائل احتياطية للفيوتشرز CME (لو شموع السبوت بايظة):
# 6E=يورو، 6B=جنيه إسترليني، 6A=دولار أسترالي، 6N=دولار نيوزيلندي
FALLBACK_SYMBOLS = {
    "EURUSD": ["EURUSD=X", "6E=F"],
    "GBPUSD": ["GBPUSD=X", "6B=F"],
    "AUDUSD": ["AUDUSD=X", "6A=F"],
    "NZDUSD": ["NZDUSD=X", "6N=F"],
}


def _is_data_healthy(df: pd.DataFrame | None) -> bool:
    """الشموع حية؟ الفحص بيتم على آخر الشموع الحديثة (6 ساعات) بس —
    عشان شموع الويكاند/الساعة المقفولة القديمة ماتخلّيش بيانات جديدة حية تترفض.
    لو مفيش شموع حديثة أصلًا → نرجع لفحص كامل ويترفض لو بايظ."""
    if df is None or len(df) < 20:
        return False
    tail = df.tail(60)
    try:
        cutoff = tail["time"].iloc[-1] - pd.Timedelta(hours=6)
        recent = tail[tail["time"] >= cutoff]
        if len(recent) >= 10:
            tail = recent
    except Exception:
        pass
    rng_ = (tail["high"] - tail["low"]).abs()
    dead = float((rng_ < 1e-12).mean())
    return dead < 0.5


def _fetch_single(sym: str, interval: str, rng: str) -> pd.DataFrame | None:
    url = BASE.format(sym=sym)
    try:
        r = None
        for attempt in range(3):
            r = requests.get(url, params={"interval": interval, "range": rng},
                             headers=UA, timeout=20)
            if r.status_code == 200:
                break
            _t.sleep(1.5 * (attempt + 1))   # انتظار تدريجي لو rate-limited
        if r is None or r.status_code != 200:
            return None
        j = r.json().get("chart", {}).get("result")
        if not j:
            return None
        res = j[0]
        ts = res.get("timestamp") or []
        q = (res.get("indicators", {}).get("quote") or [{}])[0]
        o, h, l, c = q.get("open"), q.get("high"), q.get("low"), q.get("close")
        if not ts or not c:
            return None
        df = pd.DataFrame({"time": pd.to_datetime(ts, unit="s"),
                           "open": o, "high": h, "low": l, "close": c})
        df = df.dropna().reset_index(drop=True)
        return df if len(df) else None
    except Exception:
        return None


def fetch_candles(pair: str, interval: str = "1m", rng: str = "1d") -> pd.DataFrame | None:
    """يجيب شموع الزوج: يجرب السبوت أول، ولو البيانات بايظة يجرب الفيوتشرز."""
    key = pair.upper()
    symbols = FALLBACK_SYMBOLS.get(key)
    if symbols is None:
        sym = SYMBOL_MAP.get(key)
        if sym is None:
            sym = f"{key}=X" if len(key) == 6 and key.isalpha() else key
        symbols = [sym]

    for sym in symbols:
        df = _fetch_single(sym, interval, rng)
        if df is not None and _is_data_healthy(df):
            df.attrs["source_symbol"] = sym
            return df
    return None
