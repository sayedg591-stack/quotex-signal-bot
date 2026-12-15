"""
إرسال الإشارات على تليجرام — v3
"""
from __future__ import annotations

import time
import requests

API = "https://api.telegram.org/bot{token}/{method}"

TF_AR = {60: "١د", 300: "٥د", 900: "١٥د", 1800: "٣٠د"}
BIAS_TXT = {1: "🟢", -1: "🔴", 0: "⚪"}


def send_message(token: str, chat_id: str, text: str) -> bool:
    if not token or token.startswith("PUT_"):
        print(f"[تنبيه] التوكن مش متظبط:\n{strip_tags(text)}\n")
        return False
    try:
        r = requests.post(
            API.format(token=token, method="sendMessage"),
            json={"chat_id": chat_id, "text": text,
                  "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=15,
        )
        ok = r.status_code == 200 and r.json().get("ok")
        if not ok:
            print(f"[تليجرام] فشل: {r.status_code} {r.text[:200]}")
        return bool(ok)
    except requests.RequestException as e:
        print(f"[تليجرام] خطأ اتصال: {e}")
        return False


def strip_tags(s: str) -> str:
    for t in ("<b>", "</b>", "<code>", "</code>", "<i>", "</i>"):
        s = s.replace(t, "")
    return s


def _fmt(price: float) -> str:
    if abs(price) >= 1000:
        return f"{price:,.2f}"
    return f"{price:.5f}" if abs(price) < 100 else f"{price:.2f}"


def _biases_line(biases: dict) -> str:
    return " ".join(f"{TF_AR.get(int(tf), tf)}{BIAS_TXT.get(b, '')}"
                    for tf, b in sorted(biases.items()))


def _quality_line(q: dict | None) -> str:
    if not q:
        return ""
    parts = []
    if q.get("activity") is not None:
        parts.append(f"سيولة {q['activity']}")
    if q.get("payout"):
        parts.append(f"ربح {q['payout']}%")
    return (" | ".join(parts) + "\n") if parts else ""


def _expected_duration(break_tf: int) -> str:
    """مدة متوقعة تقريبية حسب فريم الكسر (نفس نطاقات الاستراتيجية)."""
    return {60: "5–10 دقيقة", 300: "10–18 دقيقة",
            900: "15–24 دقيقة", 1800: "20–30 دقيقة"}.get(break_tf, "5–30 دقيقة")


def format_break(ev: dict) -> str:
    d = "صاعد ▲" if ev["direction"] == "CALL" else "هابط ▼"
    z = ev["zone"]
    if ev.get("kind") == "trendline":
        kind = f"خط ترند {ev.get('tl_kind','')}"
    else:
        kind = "مقاومة أفقية" if ev["direction"] == "CALL" else "دعم أفقي"
    tf = TF_AR.get(ev["break_tf"], ev["break_tf"])
    tl = ev.get("kind") == "trendline"
    title = "⚡ كسر خط ترند" if tl else "⚡ كسر منطقة"
    return (
        f"<b>{title} — {ev['pair']}</b>\n"
        f"تم كسر {kind} عند <code>{_fmt(z['top'] if ev['direction']=='CALL' else z['bottom'])}</code> "
        f"(ارتد منها السعر {z['touches']} مرات)\n"
        f"🕯 فريم الكسر: <b>{tf}</b> | الاتجاه: {d}\n"
        f"⏱ مدة متوقعة للصفقة: <b>{_expected_duration(ev['break_tf'])}</b> (تتأكد وقت الدخول)\n"
        f"{_quality_line(ev.get('quality'))}"
        f"تطابق الفريمات: {_biases_line(ev['biases'])}\n\n"
        f"⏳ في انتظار <b>إعادة الاختبار</b> على فريم {tf} — الإشارة هتوصلك لما تحصل"
    )


def format_signal(ev: dict) -> str:
    d = "🟢 CALL — شراء" if ev["direction"] == "CALL" else "🔴 PUT — بيع"
    z = ev["zone"]
    tf = TF_AR.get(ev["break_tf"], ev["break_tf"])
    notes = "، ".join(ev["notes"]) if ev["notes"] else "—"
    warn = ("\n⚠️ " + "، ".join(ev["warnings"])) if ev["warnings"] else ""
    rn = f"\n📊 {ev['rsi_note']}" if ev["rsi_note"] else ""
    return (
        f"<b>✅ إشارة دخول — {ev['pair']}</b>\n"
        f"{d}\n\n"
        f"🕯 إعادة اختبار ناجحة لـ{'خط ترند ' + (ev.get('tl_kind','')) if ev.get('kind') == 'trendline' else 'منطقة دعم/مقاومة'} "
        f"على فريم <b>{tf}</b> (لمسات {z['touches']})\n\n"
        f"سعر الدخول: <code>{_fmt(ev['entry'])}</code>\n"
        f"وقف الخسارة: <code>{_fmt(ev['sl'])}</code>\n"
        f"الهدف: <code>{_fmt(ev['tp'])}</code>  (R:R = {ev['rr']:.1f})\n"
        f"⏱ <b>المدة المتوقعة: ~{ev['duration']} دقيقة</b> (حسب فريم الكسر {tf} وسلوك الزوج)\n"
        f"{_quality_line(ev.get('quality'))}"
        f"تطابق الفريمات: {_biases_line(ev['biases'])}\n"
        f"قوة الإشارة: {ev['label']} ({ev['score']})\n"
        f"البرايس أكشن: {notes}{rn}{warn}"
    )


def format_canceled(ev: dict) -> str:
    return (f"<b>⛔ إلغاء إشارة — {ev['pair']}</b>\n"
            f"حصلت إعادة اختبار لكن {ev['why']} — القاعدة بتمنع الدخول.")


def format_missed(ev: dict) -> str:
    return (f"<b>🏃 فاتت الفرصة — {ev['pair']}</b>\n"
            f"السعر ابتعد عن منطقة الكسر قبل إعادة الاختبار.")


# ============ v4: رسالة نتيجة الصفقة + فلتر الجودة ============

def _breakout_lines(ev: dict) -> str:
    bv = ev.get("breakout")
    if not bv:
        return ""
    reasons = bv.get("reasons") or []
    if not reasons:
        return ""
    body = "\n".join(f"     {r}" for r in reasons[:6])
    return (f"🔎 <b>فحص الكسر</b> : {bv['label']}\n"
            f"{body}\n")


def _analyst_line(ev: dict) -> str:
    a = ev.get("independent")
    if not a:
        return ""
    return (f"🔬 تحليل مستقل : {a['icon']} <b>{a['verdict']}</b>\n"
            f"     📝 {a['text']}\n")


def _ai_line(ev: dict) -> str:
    rv = ev.get("ai_review")
    if not rv:
        return ""
    conf = f" ({rv['confidence']}%)" if rv.get("confidence") else ""
    return (f"🤖 رأي المراجع : {rv['icon']} <b>{rv['verdict']}</b>{conf}\n"
            f"     💬 {rv['reason']}\n")


# ---------- توقيت منصة كيوتكس (UTC+2) ----------
PLATFORM_UTC_OFFSET_MIN = 120   # توقيت المنصة UTC+02:00


def platform_now_hm(ts: float | None = None, ceil_minute: bool = True):
    """وقت المنصة (UTC+2) بصيغة (ساعة, دقيقة). ceil_minute: يرتّب لأقرب دقيقة جاية."""
    import math
    from datetime import datetime, timezone, timedelta

    t = ts if ts is not None else time.time()
    sec = t % 60
    if ceil_minute and sec > 1:        # لو إحنا وسط الدقيقة → الشمعة الجاية
        t = t + (60 - sec)
    t = math.floor(t / 60) * 60        # نطيّر الثواني
    dt = datetime.fromtimestamp(t, tz=timezone.utc) + timedelta(minutes=PLATFORM_UTC_OFFSET_MIN)
    return dt.hour, dt.minute


def _hm_str(hm: tuple[int, int]) -> str:
    return f"{hm[0]}:{hm[1]:02d}"


def candle_times(duration_min: int, ts: float | None = None) -> tuple[str, str]:
    """(شمعة الدخول، شمعة الانتهاء) بتوقيت المنصة UTC+2.
    مثال: دخول 2:18 + مدة 19د → انتهاء 2:37."""
    import math
    from datetime import datetime, timezone, timedelta

    t = ts if ts is not None else time.time()
    # أقرب شمعة 5 دقائق (الدخول على حد الشمعة — الإشارة بتوصلك في آخر 30 ثانية)
    t = math.floor(t / 300 + 0.5) * 300
    end = t + duration_min * 60
    a = datetime.fromtimestamp(t, tz=timezone.utc) + timedelta(minutes=PLATFORM_UTC_OFFSET_MIN)
    b = datetime.fromtimestamp(end, tz=timezone.utc) + timedelta(minutes=PLATFORM_UTC_OFFSET_MIN)

    def _12(dt):
        h = dt.hour % 12 or 12
        ampm = "ص" if dt.hour < 12 else "م"
        return f"{h}:{dt.minute:02d} {ampm}"

    return _12(a), _12(b)


def format_signal_v4(ev: dict) -> str:
    """إشارة دخول منظمة بأيقونات واضحة."""
    z = ev["zone"]
    tf = TF_AR.get(ev["break_tf"], ev["break_tf"])
    q = ev.get("quality_detail") or {}
    dir_icon = "🟢📈" if ev["direction"] == "CALL" else "🔴📉"
    dir_txt = "صعود ▲" if ev["direction"] == "CALL" else "هبوط ▼"
    reasons = q.get("reasons") or []
    reasons_lines = "\n".join(f"  • {r}" for r in reasons[:5]) if reasons else "  • —"
    stars = "⭐" * (3 if (q.get("score") or 0) >= 85 else 2 if (q.get("score") or 0) >= 72 else 1)
    wp = int((ev.get("win_prob") or 0) * 100)
    _ct = candle_times(int(ev.get("duration") or 0))          # (شمعة الدخول, شمعة الانتهاء) UTC+2

    # نماذج البرايس أكشن وعلم نفس الشموع (زائد قوة — مش شرط دخول)
    pa = ev.get("pa") or []
    if pa:
        _pa_lines = "\n".join(f"  • {x}" for x in pa[:5])
        _pa_bonus = ev.get("pa_bonus") or 0
        pa_block = (f"🕯 <b>برايس أكشن وعلم نفس الشموع</b>"
                    f"{' (+' + str(_pa_bonus) + ' نقطة جودة)' if _pa_bonus else ''}\n"
                    f"{_pa_lines}\n\n")
    else:
        pa_block = ""

    return (
        f"┏━━━━━━━━━━━━━━━━━━━┓\n"
        f"   💎 <b>إشارة كيوتكس VIP</b> 💎\n"
        f"┗━━━━━━━━━━━━━━━━━━━┛\n\n"
        f"🏷 <b>الزوج</b> :  <b>{ev['pair']}</b>\n"
        f"{dir_icon} <b>الاتجاه</b> :  <b>{dir_txt}</b>\n"
        f"⏳ <b>مدة الصفقة</b> :  <b>{ev['duration']} دقيقة</b>\n"
        f"🕐 <b>شمعة الدخول</b> :  <b>{_ct[0]}</b>\n"
        f"🏁 <b>شمعة الانتهاء</b> :  <b>{_ct[1]}</b>\n"
        f"🕯 <b>فريم الكسر</b> :  {tf}{'  |  📐 ترند لاين' if ev.get('kind') == 'trendline' else '  |  📊 منطقة أفقية'}\n\n"
        f"┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅\n"
        f"💰 <b>المستويات</b>\n"
        f"  🎯 دخول : <code>{_fmt(ev['entry'])}</code>\n"
        f"  🛑 ستوب : <code>{_fmt(ev['sl'])}</code>\n"
        f"  🏁 هدف : <code>{_fmt(ev['tp'])}</code>\n"
        f"  ⚖️ R:R = {ev['rr']:.1f}\n\n"
        f"┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅\n"
        f"🧠 <b>أسباب الدخول</b>\n"
        f"{reasons_lines}\n\n"
        f"{pa_block}"
        f"{_breakout_lines(ev)}"
        f"┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅\n"
        f"📊 الجودة : <b>{q.get('score','?')}/100</b> {stars}\n"
        f"🎲 احتمال النجاح التقديري : <b>{wp}%</b>\n"
        f"📐 تطابق الفريمات : {_biases_line(ev['biases'])}\n"
        f"{_ai_line(ev)}"
        f"{_analyst_line(ev)}\n"
        f"⏰ <i>هبعتلك نتيجة الصفقة أول ما تخلص</i>"
    )


def format_result(tr: dict, stats: dict | None = None,
                  loss_reasons: list[str] | None = None,
                  lesson: str | None = None,
                  blocked: list[str] | None = None) -> str:
    """رسالة نتيجة الصفقة بعد انتهاء المدة — ربح أو خسارة + الأسباب + الدرس."""
    st = tr.get("status", "")
    win = st == "WIN"
    draw = st == "DRAW"
    pair = tr.get("pair", "?")
    direction = tr.get("direction", "")
    dir_lbl = "صعود ▲" if direction == "CALL" else "هبوط ▼"
    dur = tr.get("duration_min", 0)
    out = tr.get("outcome_pct", 0) or 0
    entry = tr.get("entry", 0) or 0
    close = tr.get("close_price", 0) or 0

    if draw:
        head = "⚖️ <b>نتيجة الصفقة — تعادل</b>"
        emo = "⚪"
    elif win:
        head = "✅ <b>نتيجة الصفقة — ربح</b> 🎉"
        emo = "🟢"
    else:
        head = "❌ <b>نتيجة الصفقة — خسارة</b>"
        emo = "🔴"

    lines = [
        "┏━━━━━━━━━━━┓",
        head,
        "┗━━━━━━━━━━━┛",
        "",
        f"🏷 الزوج : <b>{pair}</b>",
        f"{emo} الاتجاه : {dir_lbl}",
        f"⏳ المدة : {dur} دقيقة",
        f"🎯 الدخول : {_fmt(entry)}",
        f"🏁 الإغلاق : {_fmt(close)}",
        f"📈 النتيجة : <b>{out:+.3f}%</b>",
    ]

    # ملاحظة لو التقييم اتأخر عن موعد انتهاء الصفقة
    try:
        if tr.get("closed_at") and tr.get("expires_at"):
            late_sec = tr["closed_at"] - tr["expires_at"]
            if late_sec >= 90:
                lines.append(f"⏱ <i>ملاحظة: التقييم اتأخر ~{round(late_sec/60)} دقيقة عن موعد انتهاء الصفقة</i>")
    except Exception:
        pass

    if tr.get("max_fav") is not None:
        lines.append(f"📊 أقصى ربح عائم : {tr['max_fav']:+.3f}%  |  أقصى انعكاس : {tr.get('max_adv', 0):+.3f}%")

    lines.append("")

    if not win and not draw and loss_reasons:
        lines.append("┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅")
        lines.append("🔍 <b>أسباب الخسارة</b>")
        for r in loss_reasons[:4]:
            lines.append(f"  • {r}")
        lines.append("")

    if lesson:
        lines.append(f"📚 <b>الدرس المستفاد</b> : {lesson}")
        if blocked:
            lines.append("🚫 <b>أنماط اتقفلت مؤقتاً (مش هتتكرر)</b>")
            for b in blocked[:3]:
                lines.append(f"  • {b}")
        lines.append("")

    if stats:
        lines.append("┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅")
        lines.append("📊 <b>الإحصائيات التراكمية</b>")
        lines.append(f"  • إجمالي : {stats.get('total', 0)} صفقة")
        lines.append(f"  • ربح : {stats.get('wins', 0)}  |  خسارة : {stats.get('losses', 0)}  |  تعادل : {stats.get('draws', 0)}")
        lines.append(f"  • نسبة النجاح : <b>{stats.get('winrate', 0)}%</b>")
        lines.append(f"  • متوسط الحركة : {stats.get('avg_pct', 0):+.3f}%")

    lines.append("")
    lines.append("🤖 البوت بيتعلم من كل صفقة — الأنماط الخاسرة بتتقفل تلقائياً")

    return "\n".join(lines)


def format_daily_summary(trades: list[dict], all_stats: dict | None = None,
                         open_count: int = 0, now=None) -> str:
    """ملخص اليوم — الساعة 8 بالليل: كام ربح وكام خسارة وتفاصيل كل صفقة."""
    DAYS_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
    MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
                 "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]

    wins = [t for t in trades if t.get("status") == "WIN"]
    losses = [t for t in trades if t.get("status") == "LOSS"]
    draws = [t for t in trades if t.get("status") == "DRAW"]
    n = len(trades)

    if now is not None:
        day_lbl = f"{DAYS_AR[now.weekday()]} {now.day} {MONTHS_AR[now.month - 1]}"
    else:
        day_lbl = "اليوم"

    lines = [
        "┏━━━━━━━━━━━┓",
        f"📊 <b>ملخص اليوم — {day_lbl}</b>",
        "┗━━━━━━━━━━━┛",
        "",
    ]

    if n == 0:
        lines.append("😴 مفيش صفقات خلصت النهارده")
    else:
        winrate = round(len(wins) / n * 100, 1)
        avg = round(sum(t.get("outcome_pct", 0) or 0 for t in trades) / n, 3)
        lines += [
            f"🔢 <b>إشارات اليوم : {n}</b>",
            f"✅ ربح : <b>{len(wins)}</b>   |   ❌ خسارة : <b>{len(losses)}</b>   |   ⚖️ تعادل : {len(draws)}",
            f"🎯 نسبة النجاح : <b>{winrate}%</b>",
            f"📈 متوسط الحركة : {avg:+.3f}%",
            "",
            "📋 <b>التفاصيل</b>",
        ]
        for t in trades:
            d = "صعود ▲" if t.get("direction") == "CALL" else "هبوط ▼"
            out = t.get("outcome_pct", 0) or 0
            if t["status"] == "WIN":
                emo, res = "🟢", f"ربح  {out:+.3f}%"
            elif t["status"] == "LOSS":
                emo, res = "🔴", f"خسارة  {out:+.3f}%"
            else:
                emo, res = "⚪", "تعادل"
            lines.append(f"  {emo} {t['pair']} {d} — {res}")

    if open_count:
        lines.append("")
        lines.append(f"⏳ صفقات لسه شغالة : {open_count}")

    if all_stats and all_stats.get("total"):
        lines += [
            "",
            "┅┅┅┅┅┅┅┅┅┅┅┅┅┅┅",
            "📊 <b>الإجمالي التراكمي</b>",
            f"  • {all_stats['total']} صفقة | {all_stats['wins']} ربح | {all_stats.get('losses', 0)} خسارة",
            f"  • نسبة النجاح الكلية : {all_stats.get('winrate', 0)}%",
        ]

    lines += ["", "🌙 البوت هيقف لحد بكرة 12 الضهر — تصبح على خير"]
    return "\n".join(lines)


def format_heartbeat(active_pairs: int, open_count: int, stats: dict | None = None,
                     today_new: int | None = None) -> str:
    """نبضة حياة — رسالة قصيرة كل فترة تقول إن البوت شغال."""
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone.utc) + timedelta(hours=2)
    hm = f"{now.hour % 12 or 12}:{now.minute:02d} {'ص' if now.hour < 12 else 'م'}"
    lines = [
        f"💓 <b>البوت شغال</b> — {hm}",
        f"👀 بيراقب {active_pairs} زوج | صفقات مفتوحة: {open_count}",
    ]
    if stats and stats.get("total"):
        line = f"📊 الإجمالي: {stats.get('total', 0)} صفقة — نسبة النجاح {stats.get('winrate', 0)}%"
        if today_new is not None:
            line += f" | النهارده: {today_new} جديدة"
        lines.append(line)
    lines.append("⏰ شغال 12:00–8:00 م (مصر) — ملخص اليوم هيوصلك 8 بالليل")
    return "\n".join(lines)
