"""
exposure.py — سقف تركّز العملة.

مشكلة اتشافت في نتايج البوت: 24 من 27 صفقة كانوا PUT في نفس الحركة (دولار قوي / ين قوي).
دي مش 24 صفقة مستقلة — دي تقريبًا رهان واحد اتكرر. لو الحركة انعكست بتخسر الكل مرة واحدة،
وكمان الإحصاء بيطلع مضلل.

كل صفقة = مركز على عملتين: CALL على EURUSD = شراء EUR وبيع USD.
بنجمع المراكز المفتوحة + المستنية الإرسال، ولو الإشارة الجديدة هتزوّد تركّز أي عملة فوق السقف → ترفض.
"""
from __future__ import annotations

import re
from collections import Counter


def split_pair(pair: str) -> tuple[str | None, str | None]:
    s = re.sub(r"[^A-Za-z]", "", str(pair)).upper()
    return (s[:3], s[3:6]) if len(s) >= 6 else (None, None)


def _add(net: Counter, pair: str, direction: str) -> None:
    base, quote = split_pair(pair)
    if not base:
        return
    sgn = 1 if direction == "CALL" else -1
    net[base] += sgn
    net[quote] -= sgn


def check(ev: dict, open_trades: list[dict], pending: list[dict], cap: int) -> tuple[bool, str]:
    """(مسموح؟, السبب). cap=0 معناه مفيش سقف."""
    if not cap:
        return True, ""
    net: Counter = Counter()
    for t in open_trades:
        if t.get("status") == "OPEN":
            _add(net, t.get("pair", ""), t.get("direction", ""))
    for x in pending:
        e = x.get("ev") or {}
        _add(net, e.get("pair", ""), e.get("direction", ""))
    base, quote = split_pair(ev.get("pair", ""))
    if not base:
        return True, ""
    sgn = 1 if ev.get("direction") == "CALL" else -1
    for cur, delta in ((base, sgn), (quote, -sgn)):
        after = net[cur] + delta
        if abs(after) > cap and abs(after) > abs(net[cur]):
            side = "شراء" if after > 0 else "بيع"
            return False, f"{cur}: {abs(after)} صفقات {side} في نفس الاتجاه (السقف {cap})"
    return True, ""
