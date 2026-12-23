"""
stats_honest.py — إحصاء صادق لنتايج البوت (بدل رقم "نسبة النجاح" لوحده).

ليه؟ نسبة فوز 75% على 27 صفقة مش معناها إن الاستراتيجية 75%:
  • المدى الحقيقي (ثقة 95%) للرقم ده تقريبًا 56%–88%.
  • الخيارات الثنائية بعائد 80–85% محتاجة ~54–56% بس عشان تتعادل.
  • الحكم الصح = هل الحد الأدنى للمدى أعلى من نقطة التعادل؟ مش الرقم الخام.

بيستخدم من: ملخص اليوم في تليجرام + سطر الأوامر:
    python stats_honest.py [--payout 0.8] [--dir state]
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


# ------------------------------------------------------------ أساسيات
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """مدى ثقة Wilson لنسبة (k نجاح من n). 95% افتراضيًا."""
    if n <= 0:
        return 0.0, 1.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (c - m) / d), min(1.0, (c + m) / d)


def breakeven(payout: float) -> float:
    """أقل نسبة فوز للتعادل لما العائد = payout (0.8 = 80%)."""
    return 1.0 / (1.0 + payout)


def expectancy(wr: float, payout: float) -> float:
    """متوسط الربح لكل 1 مخاطرة بنسبة فوز wr."""
    return wr * payout - (1 - wr)


def n_needed(wr: float, be: float, max_n: int = 5000) -> int | None:
    """أقل عدد صفقات يخلّي الحد الأدنى للمدى فوق التعادل لو النسبة الحقيقية = wr."""
    if wr <= be:
        return None
    for n in range(10, max_n + 1, 5):
        if wilson(round(wr * n), n)[0] > be:
            return n
    return None


# ------------------------------------------------------------ تلخيص
def summarize(trades: list[dict], payout: float = 0.8) -> dict:
    done = [t for t in trades if t.get("status") in ("WIN", "LOSS")]   # التعادل بيرجّع المبلغ → خارج الحساب
    draws = sum(1 for t in trades if t.get("status") == "DRAW")
    n = len(done)
    w = sum(1 for t in done if t["status"] == "WIN")
    wr = w / n if n else 0.0
    lo, hi = wilson(w, n)
    be = breakeven(payout)
    return {
        "n": n, "wins": w, "losses": n - w, "draws": draws,
        "wr": wr, "lo": lo, "hi": hi, "be": be,
        "ev": expectancy(wr, payout), "ev_lo": expectancy(lo, payout),
        "proven": n > 0 and lo > be, "disproven": n > 0 and hi < be,
        "need": n_needed(wr, be),
    }


def verdict(s: dict) -> str:
    if s["n"] < 30:
        return "عينة صغيرة جدًا (أقل من 30) — الرقم ده مش دليل على أي حاجة"
    if s["proven"]:
        return "فوق نقطة التعادل بثقة 95% (لسه محتاج يتأكد على فترات تانية)"
    if s["disproven"]:
        return "تحت نقطة التعادل بثقة 95% — الاستراتيجية بتخسر فعليًا"
    need = f" (تقريبًا {s['need']} صفقة لو النسبة ثابتة)" if s["need"] else ""
    return "لسه مش مثبت إنها كاسبة" + need


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def honest_lines(trades: list[dict], payout: float = 0.8) -> list[str]:
    """سطور HTML لتليجرام — الحساب الصادق على كل الصفقات."""
    s = summarize(trades, payout)
    if s["n"] == 0:
        return []
    return [
        "📏 <b>الحساب الصادق (كل الصفقات من البداية)</b>",
        f"  • {s['n']} صفقة: {s['wins']} ربح / {s['losses']} خسارة"
        + (f" ({s['draws']} تعادل)" if s["draws"] else ""),
        f"  • نسبة الفوز {_pct(s['wr'])} — المدى الحقيقي (ثقة 95%): {_pct(s['lo'])}–{_pct(s['hi'])}",
        f"  • نقطة التعادل عند عائد {int(payout * 100)}%: {_pct(s['be'])}",
        f"  • الحكم: {verdict(s)}",
    ]


# ------------------------------------------------------------ أثر الفلاتر (من سجل المرشحين)
BLOCKER_AR = {
    "adx": "ADX ضعيف", "hour": "نافذة الساعات", "align": "تطابق الفريمات",
    "rsi": "RSI متشبع", "opp_zone": "منطقة معاكسة", "liquidity": "سيولة",
    "rr": "عائد/مخاطرة", "far_entry": "دخول بعيد", "score": "درجة الفلتر",
    "candle": "شمعة التأكيد", "daily_guard": "الحماية اليومية", "lesson": "درس الخسارة", "duration": "مفيش مدة مناسبة", "other": "أخرى",
}


def _wr_text(rows: list[dict]) -> tuple[str, int]:
    done = [r for r in rows if r.get("status") in ("WIN", "LOSS")]
    n = len(done)
    if not n:
        return "—", 0
    w = sum(1 for r in done if r["status"] == "WIN")
    lo, hi = wilson(w, n)
    return f"{_pct(w / n)} ({_pct(lo)}–{_pct(hi)})", n


def filter_effect(candidates: list[dict]) -> list[dict]:
    """لكل فلتر: نتيجة المرشحين اللي اتمنعوا بسببه *وحده* مقابل اللي عدّوا.
    لو المرفوضين بيكسبوا زي (أو أكتر من) اللي عدّوا → الفلتر مش بيفيد."""
    passed = [c for c in candidates if c.get("passed")]
    out = []
    codes = sorted({b for c in candidates for b in (c.get("blockers") or [])})
    for code in codes:
        only = [c for c in candidates if not c.get("passed") and (c.get("blockers") or []) == [code]]
        t_only, n_only = _wr_text(only)
        t_pass, n_pass = _wr_text(passed)
        out.append({"code": code, "only_text": t_only, "only_n": n_only,
                    "pass_text": t_pass, "pass_n": n_pass})
    return out


def filter_lines(candidates: list[dict], min_n: int = 10) -> list[str]:
    rows = [r for r in filter_effect(candidates) if r["only_n"] > 0]
    if not rows:
        return []
    lines = ["🔬 <b>أثر الفلاتر (الإشارات المرفوضة لو كانت اتنفذت)</b>"]
    for r in rows[:6]:
        flag = "  ⚠️ عينة قليلة" if r["only_n"] < min_n else ""
        lines.append(f"  • {BLOCKER_AR.get(r['code'], r['code'])}: مرفوضين {r['only_text']} "
                     f"[n={r['only_n']}] | اللي عدّى {r['pass_text']} [n={r['pass_n']}]{flag}")
    lines.append("  <i>الفلتر مفيد لو نسبة المرفوضين أقل بوضوح من اللي عدّى.</i>")
    return lines


def frames_lines(candidates: list[dict], min_n: int = 6) -> list[str]:
    """هل تطابق كل الفريمات (5د/15د/30د/ساعة/4س) بيفرق؟ — على الإشارات اللي اتولدت (مدة 10د) من سجل المرشحين."""
    grp = {True: [0, 0], False: [0, 0]}
    for c in candidates:
        if (c.get("passed") and c.get("kind") == "pullback" and c.get("variant") == "d10"
                and c.get("status") in ("WIN", "LOSS") and c.get("aligned_all") is not None):
            g = grp[bool(c["aligned_all"])]
            g[0] += c["status"] == "WIN"
            g[1] += 1
    if not (grp[True][1] or grp[False][1]):
        return []
    f = lambda g: (f"{g[0]}/{g[1]} = {g[0] / g[1] * 100:.0f}%" + (" ⚠️عيّنة قليلة" if g[1] < min_n else "")) if g[1] else "—"
    return ["📐 <b>تطابق كل الفريمات (5د→4س)</b> على إشارات 10د: "
            f"متطابق {f(grp[True])} | غير متطابق {f(grp[False])}"]


def duration_line(candidates: list[dict], min_n: int = 5) -> list[str]:
    """مقارنة مدد الصفقة (5/10/15د) على نفس الإشارات اللي عدّت الفلاتر — عشان المدة تتختار بالأرقام."""
    groups: dict = {}
    for c in candidates:
        if c.get("passed") and c.get("variant") and c.get("status") in ("WIN", "LOSS"):
            groups.setdefault(c["variant"], []).append(c)
    if len(groups) < 2:
        return []
    parts = []
    for v in sorted(groups, key=lambda x: int(x[1:]) if x[1:].isdigit() else 0):
        txt, n = _wr_text(groups[v])
        parts.append(f"{v[1:]}د: {txt.split(' ')[0]} [n={n}]" + ("⚠️" if n < min_n else ""))
    return ["⏱ <b>مدة الصفقة (نفس الإشارات)</b>: " + " | ".join(parts)]


# ------------------------------------------------------------ مراجعة صفقات اليوم
def _day_of(ts: float, tz_hours: int = 2) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=tz_hours)).strftime("%Y-%m-%d")


def _hm(ts: float, tz_hours: int = 2) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.fromtimestamp(ts, timezone.utc) + timedelta(hours=tz_hours)).strftime("%H:%M")


def review_lines(trades: list[dict], candidates: list[dict], day_key: str, tz_hours: int = 2) -> list[str]:
    """مراجعة كل صفقة النهارده: النتيجة بالنقاط + نفس الإشارة لو كانت بمدد تانية (من سجل المرشحين) + تشخيص.
    ومعاها الإشارات اللي اتولدت ومااتبعتتش (فلتر ابتعاد السعر) وحصل فيها إيه."""
    mine = [t for t in trades if t.get("opened_at") and _day_of(t["opened_at"], tz_hours) == day_key
            and t.get("status") in ("WIN", "LOSS", "DRAW")]
    cands = [c for c in candidates if c.get("passed") and c.get("kind") == "pullback"
             and _day_of(c["opened_at"], tz_hours) == day_key]
    if not mine and not cands:
        return []
    lines = ["🧾 <b>مراجعة صفقات النهارده</b>"]
    used: set = set()
    for t in sorted(mine, key=lambda x: x["opened_at"]):
        pip = 0.01 if "JPY" in str(t["pair"]) else 0.0001
        sg = 1 if t["direction"] == "CALL" else -1
        mv = (float(t["close_price"]) - float(t["entry"])) / pip * sg
        rows = [c for c in cands if c["pair"] == t["pair"] and c["direction"] == t["direction"]
                and t["opened_at"] - 900 <= c["opened_at"] <= t["opened_at"] + 60]
        used.update(id(c) for c in rows)
        by = {}
        for c in rows:
            if c["status"] in ("WIN", "LOSS") and c.get("variant"):
                by[int(c["variant"][1:])] = c["status"] == "WIN"
        alt = " ".join(f"{d}د{'✅' if w else '❌'}" for d, w in sorted(by.items()))
        icon = "✅" if t["status"] == "WIN" else ("❌" if t["status"] == "LOSS" else "⚪")
        lines.append(f"  {icon} {_hm(t['opened_at'], tz_hours)} {t['pair']} {t['direction']} {t['duration_min']}د → {mv:+.1f} نقطة")
        if alt:
            lines.append(f"     نفس الإشارة بمدد تانية: {alt}")
        if t["status"] == "LOSS" and by:
            w = [d for d, v in by.items() if v]
            if not w:
                lines.append("     ⇐ خسرت على كل المدد: الإشارة نفسها كانت غلط مش المدة")
            else:
                lines.append(f"     ⇐ كانت هتكسب على {', '.join(str(d) + 'د' for d in sorted(w))}: الاتجاه صح مرة والتوقيت/المدة هي الغلط")
    # إشارات اتولدت ومااتبعتتش
    groups: dict = {}
    for c in cands:
        if id(c) not in used:
            groups.setdefault((c["pair"], c["direction"], int(c["opened_at"] // 300)), []).append(c)
    if groups:
        w10 = n10 = 0
        for rows in groups.values():
            r10 = next((r for r in rows if r.get("duration_min") == 10 and r["status"] in ("WIN", "LOSS")), None)
            if r10:
                n10 += 1
                w10 += r10["status"] == "WIN"
        extra = f" — لو كانت اتنفذت 10د: فازت {w10} من {n10}" if n10 else ""
        lines.append(f"  🚫 إشارات اتولدت ومااتبعتتش (السعر ماابتعدش لصالحها): {len(groups)}{extra}")
    return lines


# ------------------------------------------------------------ سطر الأوامر
def _load(p: Path) -> list[dict]:
    try:
        return json.loads(p.read_text())
    except Exception:
        return []


def _breakdown(trades: list[dict], name: str, key, min_n: int = 8) -> None:
    groups: dict = {}
    for t in trades:
        if t.get("status") not in ("WIN", "LOSS"):
            continue
        groups.setdefault(key(t), []).append(t)
    print(f"\n— حسب {name}:")
    for k in sorted(groups, key=lambda x: str(x)):
        txt, n = _wr_text(groups[k])
        print(f"   {str(k):<14} {txt:<18} n={n}{'   (عينة صغيرة)' if n < min_n else ''}")


def main() -> None:
    ap = argparse.ArgumentParser(description="إحصاء صادق لنتايج البوت")
    ap.add_argument("--payout", type=float, default=0.8)
    ap.add_argument("--dir", default="state")
    a = ap.parse_args()
    d = Path(__file__).parent / a.dir
    trades = _load(d / "trades.json")
    cands = _load(d / "shadow_trades.json")

    print("\n".join(x.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
                    for x in honest_lines(trades, a.payout)) or "مفيش صفقات منتهية لسه")

    _breakdown(trades, "الزوج", lambda t: t.get("pair"))
    _breakdown(trades, "الاتجاه", lambda t: t.get("direction"))
    _breakdown(trades, "الساعة (UTC)", lambda t: (t.get("ctx") or {}).get("hour"))
    _breakdown(trades, "ADX", lambda t: "≥25" if ((t.get("ctx") or {}).get("adx") or 0) >= 25 else "<25")

    dl = duration_line(cands)
    if dl:
        print("\n" + dl[0].replace("<b>", "").replace("</b>", ""))
    fl = filter_lines(cands)
    print("\n" + ("\n".join(x.replace("<b>", "").replace("</b>", "").replace("<i>", "").replace("</i>", "")
                            for x in fl) if fl else "سجل المرشحين لسه فاضي — هيتملي مع تشغيل البوت"))


if __name__ == "__main__":
    main()
