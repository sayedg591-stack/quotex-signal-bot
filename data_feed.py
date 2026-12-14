"""
جلب الشموع وأزواج كيوتكس.
- source = "quotex": بيانات حقيقية عبر pyquotex (مجتمعية غير رسمية) بحساب تجريبي.
- source = "demo"  : بيانات اصطناعية (للاشتراك في السلوك أثناء التطوير والاختبار).
- discover_pairs: يحاول سحب قائمة كل الأزواج (رسمية + OTC) من المنصة.
"""
from __future__ import annotations

import asyncio

# إصلاح توافق httpx مع pyquotex قبل أي استيراد للمكتبة
try:
    import pyquotex_fix  # noqa: F401
except ImportError:
    pass
import io
import time

import numpy as np
import pandas as pd


# --------------------------- بيانات حقيقية ---------------------------

class QuotexFeed:
    def __init__(self, email: str, password: str, lang: str = "en"):
        self.email, self.password, self.lang = email, password, lang
        self.client = None

    async def _ensure_client(self):
        if self.client is not None:
            return
        from pyquotex.stable_api import Quotex
        self.client = Quotex(email=self.email, password=self.password, lang=self.lang)
        ok, msg = await self.client.connect()
        if not ok:
            raise RuntimeError(f"فشل الاتصال بكيوتكس: {msg}")
        try:
            from pyquotex.utils.account_type import AccountType
            await self.client.change_account(AccountType.DEMO)
        except Exception:
            pass

    @staticmethod
    def _normalize(raw) -> pd.DataFrame:
        if isinstance(raw, str):
            raw = pd.read_csv(io.StringIO(raw))
            df = raw
        else:
            df = pd.DataFrame(raw)
        ren = {}
        for c in df.columns:
            lc = c.lower()
            if "time" in lc: ren[c] = "time"
            elif lc in ("open", "o"): ren[c] = "open"
            elif lc in ("high", "h"): ren[c] = "high"
            elif lc in ("low", "l"): ren[c] = "low"
            elif lc in ("close", "c"): ren[c] = "close"
        df = df.rename(columns=ren)
        need = {"time", "open", "high", "low", "close"}
        if not need.issubset(df.columns):
            raise RuntimeError(f"صيغة شموع غير متوقعة: {list(df.columns)}")
        if not np.issubdtype(df["time"].dtype, np.number):
            df["time"] = pd.to_datetime(df["time"], errors="coerce")
            df["time"] = df["time"].dt.tz_localize(None) if getattr(df["time"].dt, "tz", None) else df["time"]
            _t = pd.to_datetime(df["time"])
            if getattr(_t.dtype, "tz", None) is not None:
                _t = _t.dt.tz_convert("UTC").dt.tz_localize(None)
            df["time"] = _t.astype("datetime64[s]").astype("int64")
        df["time"] = pd.to_datetime(pd.to_numeric(df["time"]), unit="s")
        return df[["time", "open", "high", "low", "close"]].astype(
            {"open": float, "high": float, "low": float, "close": float}).reset_index(drop=True)

    async def candles(self, asset: str, timeframe: int, count: int = 500) -> pd.DataFrame:
        await self._ensure_client()
        end = time.time()
        start = end - timeframe * count
        raw = await self.client.get_candles(asset, start, end, timeframe)
        if not raw:
            raise RuntimeError(f"مفيش شموع لـ {asset}")
        return self._normalize(raw)

    async def all_pairs(self) -> list[str]:
        """كل الأزواج المتاحة (رسمية + OTC)."""
        await self._ensure_client()
        api = getattr(self.client, "api", self.client)
        for attr in ("get_all_assets", "get_assets", "all_assets"):
            fn = getattr(api, attr, None) or getattr(self.client, attr, None)
            if callable(fn):
                try:
                    res = fn()
                    if asyncio.iscoroutine(res):
                        res = await res
                    names = [a.get("symbol") or a.get("name") if isinstance(a, dict) else str(a) for a in (res or [])]
                    names = [n for n in names if n]
                    if names:
                        # رتّب: OTC الأول (أكتر زوجين بيشتغلوا عليه)
                        return sorted(set(names), key=lambda x: (0 if "_otc" in x.lower() else 1, x))
                except Exception:
                    continue
        raise RuntimeError("مش قادر أسحب قائمة الأزواج من نسخة المكتبة دي")


# ----------------------------- بيانات ديمو -----------------------------

def demo_candles(asset: str = "EURUSD", n: int = 600, timeframe: int = 60, seed: int | None = None) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    drift = 0.00002 * np.sin(np.linspace(0, 8 * np.pi, n))
    noise = rng.normal(0, 0.00035, n).cumsum()
    close = 1.08 + noise + np.cumsum(drift)
    open_ = np.roll(close, 1)
    open_[0] = close[0]
    spread = np.abs(rng.normal(0, 0.00025, n)) + 0.0001
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    t = pd.date_range(end=pd.Timestamp.now().floor("min"), periods=n, freq=f"{timeframe}s")
    return pd.DataFrame({"time": t, "open": open_, "high": high, "low": low, "close": close})


def resample(df1: pd.DataFrame, tf: int) -> pd.DataFrame:
    """تجميع شموع الدقيقة إلى فريم أعلى (5/15/30)."""
    g = df1.set_index("time").resample(f"{tf}s", label="left", closed="left")
    out = pd.DataFrame({
        "open": g["open"].first(),
        "high": g["high"].max(),
        "low": g["low"].min(),
        "close": g["close"].last(),
    }).dropna()
    return out.reset_index()


def get_candles(source: str, pair: str, timeframe: int, count: int, feed: QuotexFeed | None = None) -> pd.DataFrame:
    if source == "demo":
        return demo_candles(pair, n=count, timeframe=timeframe)
    if source == "quotex":
        if feed is None:
            raise RuntimeError("QuotexFeed مش مهيّأ — ظبط بيانات الدخول في config.json")
        return asyncio.run(feed.candles(pair, timeframe, count))
    raise ValueError(f"source غير معروف: {source}")
