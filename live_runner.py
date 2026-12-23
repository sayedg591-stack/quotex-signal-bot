"""
live_runner.py — التشغيل الحقيقي v3 (كل أزواج الفوركس + كسر متعدد الفريمات)
بيانات السوق العالمية الحقيقية (Yahoo) — نفس محرك الاستراتيجية.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import notifier
import tracker
import learning
import shadow
import exposure
import pullback
import selfcheck
import stats_honest
import pandas as pd
from schedule_utils import allowed_now
from data_feed import resample
from features import pair_quality
from strategy import analyze_pair
from yahoo_feed import fetch_candles

ROOT = Path(__file__).parent
STATE = ROOT / "logs" / "live_state.json"


def _sync_state_from_repo() -> None:
    """لو state/ فيه نسخة أحدث (من GitHub Actions) ندمجها في logs/."""
    sdir = ROOT / "state"
    if not sdir.exists():
        return
    import shutil
    (ROOT / "logs").mkdir(exist_ok=True)
    for name in ("live_state.json", "trades.json", "lessons.json", "shadow_trades.json"):
        src_f = sdir / name
        dst_f = ROOT / "logs" / name
        if src_f.exists():
            try:
                if (not dst_f.exists()) or src_f.stat().st_mtime > dst_f.stat().st_mtime:
                    shutil.copy2(src_f, dst_f)
            except Exception:
                pass


def _read_json_tolerant(path: Path):
    """بيقرا JSON حتى لو فيه علامات تعارض git (<<<<<<< ======= >>>>>>>): بناخد النسخة المحلية الأحدث (الجزء التاني)."""
    txt = path.read_text(encoding="utf-8")
    try:
        return json.loads(txt)
    except Exception:
        m = re.search(r"<<<<<<<[^\n]*\n(.*?)\n=======\n(.*?)\n>>>>>>>", txt, re.S)
        if not m:
            raise
        for part in (m.group(2), m.group(1)):
            try:
                return json.loads(part)
            except Exception:
                continue
        raise


def _scrub_state_files() -> None:
    """لو أي ملف حالة اتبوّظ (علامات تعارض/JSON غلط) نرجّعه من نسخة logs/ النضيفة قبل ما يتعمله commit."""
    sdir = ROOT / "state"
    if not sdir.exists():
        return
    for f in sdir.glob("*.json"):
        try:
            json.loads(f.read_text(encoding="utf-8"))
            continue
        except Exception:
            pass
        src = ROOT / "logs" / f.name
        try:
            json.loads(src.read_text(encoding="utf-8"))
            shutil.copy2(src, f)
            log(f"🧹 رجّعت {f.name} من نسخة logs (الملف كان تالف/فيه علامات تعارض)")
        except Exception:
            log(f"⚠️ {f.name} تالف ومفيش نسخة نضيفة في logs")


def _git_sync(tag: str) -> None:
    """يحفظ الحالة في الريبو (وضع GitHub Actions فقط).
    مهم: لازم نسحب أحدث نسخة الأول (pull --rebase) — غير كده الدفع بيرفض
    أول ما حد يدفع تعديل كود، والحالة (الصفقات) بتضيع بين الجلسات."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    try:
        repo = os.environ.get("BOT_REPO_ROOT", str(ROOT))
        def g(*a, t=60):
            return subprocess.run(["git", *a], cwd=repo, timeout=t, capture_output=True)
        # 1) احفظ الحالة محليًا الأول (commit) — بدل autostash اللي كان بيسيب علامات تعارض جوه ملف live_state.json
        _scrub_state_files()
        g("add", "-A", "state", t=30)
        g("commit", "-m", f"state: {tag}", t=30)
        # 2) اسحب أحدث نسخة وعيد ترتيب الكوميتات — لو فيه تعارض في ملفات الحالة نسختنا (الأحدث) هي اللي تكسب
        pushed = False
        for _ in range(3):
            r = g("pull", "--rebase", "-X", "theirs")
            if r.returncode != 0:
                g("rebase", "--abort", t=30)
                continue
            if g("push").returncode == 0:
                pushed = True
                break
        if pushed:
            log(f"💾 حفظ الحالة في الريبو ({tag})")
        else:
            log(f"⚠️ git push فشل بعد3 محاولات ({tag}) — هيتكرر في المزامنة الجاية")
    except Exception as e:
        log(f"⚠️ git sync: {e}")


def _copy_trades_with_merge() -> None:
    """ينقل الصفقات للريبو مع الحفاظ على أي صفقة موجودة في الريبو بس مش محليًا
    (سجلات يدوية/مسترجعة أو من جلسة تانية) — السجل مايتمسحش من فوقها."""
    src, dst = ROOT / "logs" / "trades.json", ROOT / "state" / "trades.json"
    if not src.exists():
        return
    try:
        local = json.loads(src.read_text())
        remote = json.loads(dst.read_text()) if dst.exists() else []
        have = {t.get("id") for t in local}
        extra = [t for t in remote if t.get("id") not in have]
        if extra:
            local = local + extra
            src.write_text(json.dumps(local, default=str))
            log(f"🔗 دمج {len(extra)} صفقة من الريبو في السجل المحلي (ماتفقدتش)")
        dst.write_text(json.dumps(local, default=str))
    except Exception:
        import shutil
        shutil.copy2(src, dst)


def _wait_pending_signals(pending: list, tg: dict, cfg: dict, max_wait: int = 300) -> None:
    """قبل الخروج: نستنى الإشارات المستنية توصل وقتها (آخر30 ثانية من الشمعة)
    عشان ما تضيعش مع نهاية الجلسة."""
    if not pending:
        return
    deadline = time.time() + max_wait
    while pending and time.time() < deadline:
        _flush_pending(pending, tg, cfg)
        if pending:
            time.sleep(3)
    if pending:
        log(f"⚠️ {len(pending)} إشارة لسه مستنية بعد انتهاء وقت الانتظار — اتهملت")


def _wait_imminent_expiry(max_wait: int = 240) -> None:
    """لو في صفقة هتخلص خلال كام دقيقة — نستنى ونقيّمها هنا قبل الخروج،
    عشان النتيجة ما تضيعش مع تسليم الحالة للجلسة الجاية."""
    try:
        ne = tracker.next_expiry()
        if not ne:
            return
        wait = ne - time.time() + 5
        if 0 < wait <= max_wait:
            log(f"⏳ صفقة هتخلص خلال {int(wait)}ث — هستنى ونبعت النتيجة قبل الخروج")
            time.sleep(wait)
    except Exception:
        pass


def log(m: str) -> None:
    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {m}", flush=True)


def _stamp_ctx(tr: dict, ev: dict) -> None:
    """يحفظ بيانات لحظة الدخول مع الصفقة عشان تشخيص الخسارة بعدين."""
    qd = ev.get("quality_detail") or {}
    f = ev.get("features") or {}
    tr["ctx"] = {
        "adx": ev.get("adx"),
        "rsi5": qd.get("rsi5"),
        "qscore": ev.get("qscore"),
        "hour": f.get("hour", ev.get("hour_utc")),
        "win_prob": ev.get("win_prob"),
    }
    tr["features"] = f
    trs = tracker.load_trades()
    for x in trs:
        if x["id"] == tr["id"]:
            x["ctx"] = tr["ctx"]
            x["features"] = tr["features"]
    tracker.save_trades(trs)


def load_state() -> dict:
    try:
        return _read_json_tolerant(STATE)
    except Exception:
        return {}


def save_state(s: dict) -> None:
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(s, default=str))


def _next_5m_boundary(ts: float) -> float:
    """أقرب حد مستقبلي لشمعة 5 دقائق (مضاعفات 300 ثانية)."""
    return (int(ts) // 300 + 1) * 300


def _signal_send_at(gen_ts: float, lead: float = 30.0) -> float:
    """وقت إرسال الإشارة على تليجرام: آخر 30 ثانية من شمعة الـ5 دقائق
    (مثلاً الإشارة تتولّد 12:32 → تتبعث 12:34:30 عشان تفتح في 12:35)."""
    return _next_5m_boundary(gen_ts) - float(lead)


def _flush_pending(pending: list, tg: dict, cfg: dict) -> None:
    """ببعت الإشارات المستنية أول ما يوصل وقتها (آخر 30 ثانية من شمعة 5 دقائق)."""
    if not pending:
        return
    now = time.time()
    keep: list = []
    for item in pending:
        ev = item["ev"]
        if now < item["send_at"]:
            keep.append(item)
            continue
        if now - item["gen_at"] > 600:
            log(f"⏳ إشارة {ev['pair']} اتلغيت — فات وقتها قبل الإرسال")
            continue
        # فحص السعر قبل الإرسال: الستوب + تأكيد الابتعاد عن نقطة الدخول
        px = None
        try:
            dfx = fetch_candles(ev["pair"], rng=cfg.get("data", {}).get("yahoo_range", "5d"))
            if dfx is not None and len(dfx) > 10:
                px = float(dfx["close"].iloc[-1])
        except Exception as e:
            log(f"⚠️ فحص إشارة مؤجلة {ev['pair']}: {e}")
        if px is not None:
            # 1) لو السعر كسر الستوب في الانتظار → مانبعتش
            if (ev["direction"] == "CALL" and px < ev["sl"]) or \
               (ev["direction"] == "PUT" and px > ev["sl"]):
                log(f"⛔ إشارة {ev['pair']} اتلغيت — السعر كسر الستوب قبل الإرسال ({px:.5f})")
                continue
            # 2) لازم السعر يبعد عن نقطة الدخول لصالح الصفقة (ابتعاد ≥ 0.15 ATR افتراضيًا)
            cf = cfg.get("signal_confirm", {})
            atr1 = float(ev.get("atr1") or 0)
            if ev.get("kind") == "pullback":
                _min_atr = float(pullback._cfg(cfg.get("strategy", {})).get("confirm_distance_atr", 0.15))
            else:
                _min_atr = float(cf.get("min_distance_atr", 0.15))
            if cf.get("enabled", True) and atr1 > 0 and _min_atr > 0:
                min_dist = _min_atr * atr1
                dist = (px - ev["entry"]) if ev["direction"] == "CALL" else (ev["entry"] - px)
                if dist < min_dist:
                    # لسه عند/داخل نقطة الدخول → نستنى نافذة الـ5 دقائق الجاية
                    if (now % 300) >= 270:
                        item["send_at"] = now + float(cf.get("retry_seconds", 15))   # لسه جوه نفس النافذة
                    else:
                        item["send_at"] = _next_5m_boundary(now) - 30                 # نافذة الـ5 دقايق الجاية
                    keep.append(item)
                    log(f"⏳ {ev['pair']}: السعر لسه قرب نقطة الدخول (ابتعاد {dist:.5f} < {min_dist:.5f}) — نعيد المحاولة")
                    continue
                # 3) السعر ابتعد لصالحنا → سجّل الدخول بسعر الإرسال الحقيقي
                ev["entry"] = px
                risk = abs(px - ev["sl"])
                if risk > 0:
                    ev["rr"] = round(abs(ev["tp"] - px) / risk, 2)
        elif cfg.get("signal_confirm", {}).get("enabled", True):
            log(f"⚠️ {ev['pair']}: مقدرتش أتأكد من السعر — هنبعت الإشارة كمان")
        txt = notifier.format_signal_v4(ev)
        ok = notifier.send_message(tg.get("token"), tg.get("chat_id"), txt)
        if ok:
            tr = tracker.open_trade(ev)
            _stamp_ctx(tr, ev)
            _t = datetime.fromtimestamp(item["send_at"], tz=timezone.utc) + timedelta(hours=2)
            log(f"📤 إشارة اتبعتت في وقته ({_t:%H:%M:%S}): {ev['pair']} {ev['direction']} ~{ev['duration']}د")
        else:
            log(f"❌ فشل إرسال إشارة مؤجلة {ev['pair']}")
    pending[:] = keep


def _drain_finished(tg: dict, cfg: dict, rng: str) -> None:
    """تقيّم أي صفقات خلصت وقت الخروج ويبعت النتايج — عشان صفقات آخر النهار
    ماتفضلش معلقة لحد جلسة بكرة (التقييم بيتم بسعر وقت الانتهاء التاريخي)."""
    try:
        finished = tracker.update_trades(lambda pn: fetch_candles(pn, rng=rng))
        if not finished:
            return
        st = tracker.stats_today(cfg.get("schedule", {}).get("timezone", "Africa/Cairo"))
        p_str = cfg.get("strategy", {})
        for tr in finished:
            log(f"🏁 نتيجة (نهاية وقت العمل) {tr['pair']}: {tr['status']} ({tr.get('outcome_pct', 0):+.3f}%)")
            loss_reasons, lesson, blocked = None, None, None
            if tr["status"] == "LOSS":
                # نفس مسار الحلقة الرئيسية: تشخيص الخسارة + تسجيل الدرس
                # (من غير كده الخسائر اللي بتتقيّم هنا مابتخش في الدروس → انحياز للربح)
                try:
                    biases_now = None
                    d = fetch_candles(tr["pair"], rng=rng)
                    if d is not None and len(d) > 100:
                        from strategy import biases_all
                        cb = {tf: (d if tf == 60 else resample(d, tf)) for tf in p_str.get("mtf", [60])}
                        biases_now = biases_all(cb, p_str)
                    loss_reasons = learning.analyze_loss(tr, biases_now)
                    lesson, blocked = learning.record_lesson(tr, loss_reasons, cfg)
                    log(f"   📚 درس (نهاية العمل): {lesson} | محظور: {(blocked or [])[:2]}")
                except Exception as e:
                    log(f"⚠️ درس نهاية العمل: {e}")
            elif tr["status"] == "WIN":
                try:
                    learning.record_win(tr)
                except Exception:
                    pass
            txt = notifier.format_result(tr, st, loss_reasons, lesson, blocked)
            notifier.send_message(tg.get("token"), tg.get("chat_id"), txt)
    except Exception as e:
        log(f"⚠️ تقييم نهاية العمل: {e}")


def _maybe_session_banner(state: dict, tg: dict, cfg: dict, kind: str, n_pairs: int = 0) -> None:
    """يافطة SESSION START (أول جلسة بعد12 الظهر) أو SESSION END (8 بالليل) — مرة واحدة في اليوم."""
    from schedule_utils import _now
    DAYS_AR = ["الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد"]
    MONTHS_AR = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
                 "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"]
    sc = cfg.get("schedule", {})
    now = _now(sc.get("timezone", "Africa/Cairo"))
    day_key = now.strftime("%Y-%m-%d")
    if state.get(f"_session_{kind}_day") == day_key:
        return
    day_lbl = f"{DAYS_AR[now.weekday()]} {now.day} {MONTHS_AR[now.month - 1]}"
    hm = f"{now.hour % 12 or 12}:{now.minute:02d} {'ص' if now.hour < 12 else 'م'}"
    if kind == "start":
        txt = (
            "┏━━━━━━━━━━━━━━━━┓\n"
            "🟢 <b>S E S S I O N   S T A R T</b>\n"
            "┗━━━━━━━━━━━━━━━━┛\n\n"
            f"📅 {day_lbl} — {hm} (بتوقيت مصر)\n"
            f"👀 البوت مركز على <b>{n_pairs} زوج فوركس</b>\n"
            "🔔 الإشارات هتوصلك في آخر 30 ثانية من الشمعة\n"
            "⚡ نتايج الصفقات بتتبعت لحظة انتهاها"
        )
    else:
        st = tracker.stats_today(sc.get("timezone", "Africa/Cairo"))
        oc = tracker.open_count()
        txt = (
            "┏━━━━━━━━━━━━━━━━┓\n"
            "🔴 <b>S E S S I O N   E N D</b>\n"
            "┗━━━━━━━━━━━━━━━━┛\n\n"
            f"📅 {day_lbl} — {hm} (بتوقيت مصر)\n"
            f"📊 النهارده: <b>{st['total']}</b> صفقة | ربح <b>{st['wins']}</b> | خسارة <b>{st['losses']}</b> — نسبة <b>{st['winrate']}%</b>\n"
            + (f"⏳ {oc} صفقة لسه مفتوحة — نتايجها هتوصل أول ما تخلص\n" if oc else "")
            + "🌙 البوت وقف — بكرة12 الظهر نرجع تاني\n"
            "💎 شكراً لمتابعتك"
        )
    ok = notifier.send_message(tg.get("token"), tg.get("chat_id"), txt)
    state[f"_session_{kind}_day"] = day_key
    log(f"{'🟢 يافطة بداية' if kind == 'start' else '🔴 يافطة نهاية'} الجلسة — {'✅' if ok else '❌'}")



def _maybe_send_daily_summary(state: dict, cfg: dict) -> None:
    """يبعت ملخص اليوم مرة واحدة أول ما الساعة توصل 8 بالليل (نهاية وقت العمل)."""
    from schedule_utils import _now
    sc = cfg.get("schedule", {})
    if not sc.get("enabled"):
        return
    tz = sc.get("timezone", "Africa/Cairo")
    now = _now(tz)
    # وقت الإرسال = نهاية آخر نافذة عمل
    end_hm = None
    for w in sc.get("windows", []):
        end_hm = w.get("end", "20:00")
    if not end_hm:
        return
    eh, em = [int(x) for x in end_hm.split(":")]
    cur = now.hour * 60 + now.minute
    today_key = now.strftime("%Y-%m-%d")
    if cur < eh * 60 + em:
        return  # لسه قبل 8
    if state.get("_last_summary_day") == today_key:
        return  # اتبعت النهارده

    # صفقات النهارده (بتوقيت مصر)
    try:
        from zoneinfo import ZoneInfo
        zone = ZoneInfo(tz)
    except Exception:
        zone = None
    todays = []
    for t in tracker.load_trades():
        c_at = t.get("closed_at")
        if not c_at or t.get("status") not in ("WIN", "LOSS", "DRAW"):
            continue
        try:
            d = datetime.fromtimestamp(c_at, zone) if zone else datetime.fromtimestamp(c_at)
        except Exception:
            continue
        if d.strftime("%Y-%m-%d") == today_key:
            todays.append(t)

    extra: list = []
    try:
        extra += stats_honest.honest_lines(tracker.load_trades(), float(cfg.get("payout_assumed", 0.8)))
        _fl = stats_honest.filter_lines(shadow.load())
        if _fl:
            extra += [""] + _fl
        _fr = stats_honest.frames_lines(shadow.load())
        if _fr:
            extra += _fr
        _rv = stats_honest.review_lines(tracker.load_trades(), shadow.load(), today_key)
        if _rv:
            extra = _rv + [""] + extra
    except Exception as e:
        log(f"⚠️ الحساب الصادق: {str(e)[:80]}")
    txt = notifier.format_daily_summary(todays, None, tracker.open_count(), now=now, extra_lines=extra)
    ok = notifier.send_message(cfg["telegram"]["token"], cfg["telegram"]["chat_id"], txt)
    state["_last_summary_day"] = today_key
    log(f"📊 ملخص اليوم اتبعت ({len(todays)} صفقة) — {'✅' if ok else '❌ فشل'}")


def _dispatch_successor() -> bool:
    """يجدول تشغيل تاني يبدأ بعد ما الجلسة دي تقفل — سلسلة متواصلة من غير أي تدخل خارجي.
    (GitHub بيسمح بـ run معلّق واحد بس في الطابور — عشان كده كل جلسة بتجدول اللي بعدها
    قبل ما تقفل، والجديدة بتبدأ أول ما القديمة تقفل.)"""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return False
    token = os.environ.get("BOT_PAT")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        log("⚠️ BOT_PAT مش متاح — مفيش جدولة تلقائية للجلسة الجاية")
        return False
    try:
        import urllib.request
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/workflows/bot.yml/dispatches",
            data=b'{"ref":"main"}', method="POST",
            headers={"Authorization": f"Bearer {token}",
                     "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=20).read()
        log("🔗 جدولت الجلسة الجاية تلقائيًا (سلسلة مستمرة)")
        return True
    except Exception as e:
        log(f"⚠️ فشل جدولة الجلسة الجاية: {e}")
        return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--session", action="store_true",
                    help="وضع GitHub Actions: يشتغل طول وقت العمل ويقفل لوحده برا النافذة")
    ap.add_argument("--max-minutes", type=int, default=330)
    args = ap.parse_args()

    cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    p = cfg["strategy"]
    tg = cfg["telegram"]
    tg["token"] = os.environ.get("TG_BOT_TOKEN") or tg.get("token")
    tg["chat_id"] = os.environ.get("TG_CHAT_ID") or tg.get("chat_id")
    qcfg = cfg.get("quality_filter", {})
    pairs = cfg["pairs"]["list"]
    rng = cfg["data"].get("yahoo_range", "5d")
    loop_s = cfg["scan"]["loop_seconds"]
    _mode = p.get("mode", "classic")          # "pullback" = الارتداد مع الترند | "classic" = الكسر + إعادة الاختبار
    _pb_live: list = []                        # أزواج الارتداد اللي بياناتها لايف (بتتحدد كل ~20 دقيقة)
    _pb_sel_ts = 0.0

    _sync_state_from_repo()
    state = load_state()
    pending: list = []   # إشارات مستنية الإرسال في آخر 30 ثانية من شمعة 5 دقائق
    log(f"LIVE v3 — {len(pairs)} زوج فوركس | فريمات {p['mtf']} | فلتر جودة مفتوح")
    if not args.dry_run:
        try:    # فحص ذاتي على بيانات Yahoo الحقيقية (مرة كل ~20 ساعة أو لما الكود يتغيّر) → state/selfcheck.json
            if selfcheck.maybe_run(cfg, p, fetch_candles, log, allow_full=not allowed_now(cfg.get("schedule", {}))[0]):
                _git_sync("selfcheck")
        except Exception as e:
            log(f"⚠️ الفحص الذاتي: {str(e)[:100]}")

    # وضع الجلسة (GitHub Actions): لو برا وقت العمل → خروج فوري
    session_start = time.time()
    if args.session:
        in_window0, why0 = allowed_now(cfg.get("schedule", {}))
        if not in_window0:
            if args.dry_run:
                save_state(state)
                return
            from schedule_utils import _now as _snow
            _tz = cfg.get("schedule", {}).get("timezone", "Africa/Cairo")
            _today_key = _snow(_tz).strftime("%Y-%m-%d")
            _opened_today = state.get("_session_start_day") == _today_key
            _ended_today = state.get("_session_end_day") == _today_key
            if _opened_today and not _ended_today:
                # الجلسة افتتحت النهارده وبقت برا الوقت → ننهيها (يافطة + ملخص + نتايج)
                log(f"⏸ برا أوقات العمل ({why0}) — إنهاء جلسة النهارده")
                _wait_pending_signals(pending, tg, cfg) # نبعت المستني قبل ما نقفل
                _wait_imminent_expiry()                # نستنى الصفقات القريبة من الانتهاء
                _drain_finished(tg, cfg, rng)
                try:
                    _maybe_session_banner(state, tg, cfg, "end")   # 🔴 SESSION END
                except Exception:
                    pass
                try:
                    _maybe_send_daily_summary(state, cfg)
                except Exception:
                    pass
                save_state(state)
                _git_sync("end-of-day")
                _dispatch_successor()   # 🔗 الجلسة الجاية في الطابور قبل ما نقفل
                return
            # مافيش جلسة لسه (يوم جديد/نهاية أسبوع) أو انتهت خلاص → نستنى لحد ما تفتح
            log(f"⏸ برا أوقات العمل ({why0}) — هستنى لحد ما تفتح الجلسة (وضع السلسلة)")
            # ⛑️ سلسلة العبور: GitHub بيقطع أي تشغيل بعد6 ساعات (حد رسمي مهما الـ
            # timeout) → قبل الانتظار الطويل نطلّع خليفة في الطابور يستلم أول ما
            # التشغيل يقع، وإلا السلسلة بتموت بالليل ومافيش حد يفتح جلسة بكرة
            _dispatch_successor()
            while True:
                in_w, _w = allowed_now(cfg.get("schedule", {}))
                if in_w:
                    break
                time.sleep(60)
            session_start = time.time()   # عدّ الجلسة من لحظة الفتح
            log("▶️ فتحت الجلسة — بدأ الفحص")

    was_outside = False
    _last_tick = None
    while True:
        _now_ts = time.time()
        if _last_tick is not None and _now_ts - _last_tick > 180:
            log(f"🔄 استئناف بعد {int((_now_ts - _last_tick) // 60)} دقيقة سكون — هقيّم أي صفقات خلصت فوراً")
        _last_tick = _now_ts
        in_window, why = allowed_now(cfg.get("schedule", {}))
        if not in_window:
            if not args.dry_run:
                try:
                    _maybe_send_daily_summary(state, cfg)
                except Exception as e:
                    log(f"⚠️ ملخص اليوم: {e}")
            if args.session:
                log(f"🌙 انتهى وقت العمل ({why}) — حفظ الحالة والخروج")
                try:
                    _flush_pending(pending, tg, cfg)   # نبعت أي إشارة لسه مستنية
                except Exception:
                    pass
                if not args.dry_run:
                    _wait_pending_signals(pending, tg, cfg)  # نبعت المستني قبل ما نقفل
                    _wait_imminent_expiry()            # نستنى الصفقات القريبة من الانتهاء
                    _drain_finished(tg, cfg, rng)      # نقيّم أي صفقات خلصت
                    try:
                        _maybe_session_banner(state, tg, cfg, "end")   # 🔴 SESSION END
                    except Exception as e:
                        log(f"⚠️ يافطة النهاية: {e}")
                save_state(state)
                _git_sync("end-of-day")
                _dispatch_successor()   # 🔗 الجلسة الجاية في الطابور قبل ما نقفل
                return
            if not was_outside:
                log(f"⏸ برا أوقات العمل — البوت في وضع انتظار ({why})")
                was_outside = True
            time.sleep(60)
            continue
        if args.session and (time.time() - session_start) > args.max_minutes * 60:
            log("⏱ وصلنا الحد الأقصى لمدة الجلسة — حفظ الحالة والخروج")
            try:
                _flush_pending(pending, tg, cfg)       # نبعت أي إشارة لسه مستنية
            except Exception:
                pass
            if not args.dry_run:
                _wait_pending_signals(pending, tg, cfg) # نبعت المستني قبل ما نقفل
                _wait_imminent_expiry()                # نستنى الصفقات القريبة من الانتهاء
                _drain_finished(tg, cfg, rng)          # نقيّم أي صفقات خلصت
            save_state(state)
            _git_sync("max-minutes")
            _dispatch_successor()   # 🔗 الجلسة الجاية في الطابور قبل ما نقفل
            return
        if was_outside:
            log(f"▶️ دخل وقت العمل ({why}) — رجع للفحص")
            was_outside = False

        if _mode == "pullback" and (not _pb_live or time.time() - _pb_sel_ts > 1200):
            try:
                _sel, _aud = pullback.select_live_pairs(p, fetch_candles, qcfg)
            except Exception as e:
                _sel, _aud = [], {}
                log(f"⚠️ اختيار الأزواج: {str(e)[:80]}")
            _pbc = pullback._cfg(p)
            _cands = list(_pbc.get("pairs_candidates") or _pbc.get("pairs") or pairs)
            if len(_sel) >= 4:
                _pb_live = _sel
            else:
                _pb_live = _cands[: int(_pbc.get("max_pairs", 8))]
                log("⚠️ أقل من 4 أزواج بيانات لايف — هنفحص أول المرشحين (البيانات المتأخرة بتتخطى لوحدها)")
            _pb_sel_ts = time.time()
            _out = [f"{k}({v.get('age_sec', '؟')}ث)" for k, v in _aud.items() if not v.get("selected")]
            log(f"🎯 أزواج الارتداد ({len(_pb_live)}): {', '.join(_pb_live)} | مستبعدة: {', '.join(_out[:8]) or '—'}")

        # 🟢 يافطة بداية الجلسة (SESSION START — مرة واحدة يوميًا)
        if not args.dry_run:
            try:
                _maybe_session_banner(state, tg, cfg, "start", len(_pb_live) if _mode == "pullback" else len(pairs))
            except Exception as e:
                log(f"⚠️ يافطة البداية: {e}")

        # 📤 ببعت الإشارات المستنية في وقتها (آخر 30 ثانية من شمعة 5 دقائق)
        try:
            _flush_pending(pending, tg, cfg)
        except Exception as e:
            log(f"⚠️ إرسال إشارات مؤجلة: {e}")

        # ---- متابعة الصفقات المفتوحة وإرسال النتائج (أول حاجة — فور انتهاء المدة) ----
        if cfg.get("tracking", {}).get("enabled", True):
            def fetch_for(pair_name):
                return fetch_candles(pair_name, rng=rng)
            try:
                finished = tracker.update_trades(fetch_for)
                st = tracker.stats_today(cfg.get("schedule", {}).get("timezone", "Africa/Cairo"))
                for tr in finished:
                    log(f"🏁 نتيجة {tr['pair']}: {tr['status']} ({tr.get('outcome_pct',0):+.3f}%) | نسبة نجاح النهارده {st['winrate']}%")
                    loss_reasons, lesson, blocked = None, None, None
                    if tr["status"] == "LOSS":
                        # تشخيص أسباب الخسارة
                        biases_now = None
                        try:
                            d = fetch_candles(tr["pair"], rng=rng)
                            if d is not None and len(d) > 100:
                                from strategy import biases_all
                                cb = {tf: (d if tf==60 else resample(d, tf)) for tf in p["mtf"]}
                                biases_now = biases_all(cb, p)
                        except Exception:
                            pass
                        loss_reasons = learning.analyze_loss(tr, biases_now)
                        lesson, blocked = learning.record_lesson(tr, loss_reasons, cfg)
                        log(f"   📚 درس: {lesson} | محظور: {blocked[:2]}")
                    elif tr["status"] == "WIN":
                        learning.record_win(tr)
                    txt = notifier.format_result(tr, st, loss_reasons, lesson, blocked)
                    if args.dry_run:
                        print("----"); print(notifier.strip_tags(txt)); print("----")
                    else:
                        notifier.send_message(tg["token"], tg["chat_id"], txt)
            except Exception as e:
                log(f"⚠️ متابعة الصفقات: {e}")
            try:
                shadow.update(fetch_for)     # تقييم المرشحين الافتراضيين اللي مدتهم خلصت
            except Exception as e:
                log(f"⚠️ تقييم المرشحين: {str(e)[:80]}")

        active = 0
        try:
            _ledger = shadow.load() if _mode == "pullback" else []      # سجل المرشحين → اختيار المدة
        except Exception:
            _ledger = []
        for pair in (_pb_live if _mode == "pullback" else pairs):
            df = fetch_candles(pair, rng=rng)
            time.sleep(0.3)    # تأخير لطيف بين الأزواج (Yahoo rate limit)
            if df is None or len(df) < 120:
                continue
            age = time.time() - df["time"].iloc[-1].timestamp()
            if age > 900:
                continue  # السوق مقفول
            active += 1

            # فلتر الجودة/السيولة
            ok, qinfo = pair_quality(df, qcfg)
            # لو الـ activity = 0 (مش مقدر نحسبها) مانمنعش — ندخل بالسيولة بس
            if not ok and qcfg.get("enabled", True):
                if qinfo.get("activity", 0) == 0 and qinfo.get("volume_pips", 0) >= 0.5:
                    pass  # اسمح بالمرور لو بيانات الشموع كافية
                else:
                    log(f"{pair:<8} — جودة ضعيفة {qinfo} — تخطي")
                    continue

            cbtf = {tf: (df if tf == 60 else resample(df, tf)) for tf in p["mtf"]}
            ps = state.setdefault(pair, {})
            warmup = "last_check" not in ps
            if _mode == "pullback":
                events = pullback.scan(pair, cbtf, ps, p, quality=qinfo, trades=tracker.load_trades(), ledger=_ledger)
                ps2 = ps
            else:
                events, ps2 = analyze_pair(pair, cbtf, ps, p, quality=qinfo)
            state[pair] = ps2
            if warmup:
                state[pair]["last_check"] = int(df["time"].iloc[-1].timestamp())
                continue

            for ev in events:
                t = ev["type"]
                if t == "SIGNAL" and ev.get("kind") == "pullback":
                    # دروس الخسارة: لو النمط ده خسر قبل كده بعينة كافية → نمنعه (ويتسجل كمرشح مرفوض عشان نقيس لو كان صح)
                    try:
                        _lf = ev.get("features") or learning.features_from_signal(ev)
                        _lb, _lr, _lw = learning.check_lessons(_lf, cfg.get("strategy", {}))
                        _qd = ev.setdefault("quality_detail", {})
                        if _lb:
                            ev["type"] = t = "FILTERED"
                            ev["reason"] = f"درس خسارة: {_lr}"
                            _qd.setdefault("blockers", []).append(f"درس خسارة: {_lr}")
                            _pbs = state.get(pair, {}).setdefault("pb_stats", {})
                            _pbs["lesson_blocked"] = _pbs.get("lesson_blocked", 0) + 1
                        elif _lw:
                            _qd.setdefault("reasons", []).append("⚠️ " + _lw)
                    except Exception as e:
                        log(f"   ⚠️ دروس الارتداد: {str(e)[:80]}")
                # سجل المرشحين: كل إشارة وصلنا لها (اتنفذت أو اتمنعت) بتتسجل كصفقة افتراضية
                # عشان نقيس أثر كل فلتر فعليًا — ومش بيأثر على الإشارات الحقيقية
                if t in ("SIGNAL", "FILTERED", "CANCELED") and not args.dry_run:
                    try:
                        shadow.log_candidate(ev)
                        for _d in (ev.get("alt_durations") or []):
                            shadow.log_candidate(dict(ev, duration=int(_d), variant=f"d{int(_d)}"))
                    except Exception as e:
                        log(f"   ⚠️ سجل المرشحين: {str(e)[:80]}")
                if t == "SIGNAL" and ev.get("kind") != "pullback":
                    # دروس الخسارة: نمط اتعلّمنا إنه خاسر بعينة كافية → نمنعه
                    # (check_lessons — دي اللي بتعمل "الأنماط الخاسرة بتتقفل تلقائياً")
                    try:
                        _lf = learning.features_from_signal(ev)
                        _lb, _lr, _lw = learning.check_lessons(_lf, cfg.get("strategy", {}))
                        if _lb:
                            log(f"{pair} 🚫 نمط محظور من دروس الخسارة: {_lr}")
                            continue
                        if _lw:
                            log(f"{pair} ⚠️ درس سابق: {_lw}")
                    except Exception as e:
                        log(f"   ⚠️ الدروس: {str(e)[:80]}")

                if t == "BREAK":
                    log(f"{pair} ⚡ كسر {ev['direction']} على فريم {ev['break_tf']//60}د (لوج فقط)")
                    continue
                elif t == "SIGNAL":
                    qd = ev.get("quality_detail") or {}
                    log(f"{pair} ✅ دخول {ev['direction']} | فريم {ev['break_tf']//60}د | ~{ev['duration']}د | جودة {qd.get('score')}/100")
                    txt = notifier.format_signal_v4(ev)
                elif t == "FILTERED":
                    # نسجّل cooldown للكسر المرفوض عشان مايتكررش كل دورة
                    key = f"filtered|{pair}|{ev.get('zone',{}).get('id')}"
                    last = state.get("_filtered", {}).get(key, 0)
                    state.setdefault("_filtered", {})[key] = time.time()
                    if time.time() - last > 600:  # رسالة اللوج بس كل 10 دقايق
                        log(f"{pair} 🚫 إشارة مرفوضة: {ev['reason']}")
                    continue
                elif t == "CANCELED":
                    log(f"{pair} ⛔ إلغاء داخلي ({ev['why']})")
                    continue
                elif t in ("MISSED",):
                    log(f"{pair} 🏃 فوات داخلي")
                    continue
                else:
                    continue
                # 🚫 منع التكرار: نفس الزوج + نفس الاتجاه خلال المدة المحددة (signal_cooldown_minutes)
                if t == "SIGNAL":
                    _cd = int(p.get("signal_cooldown_minutes", 30)) * 60
                    _now_d = time.time()
                    _recent = {k: v for k, v in (state.get("_recent_signals") or {}).items()
                               if _now_d - v < _cd}
                    _dkey = f"{ev['pair']}|{ev['direction']}"
                    if _dkey in _recent:
                        log(f"{pair} 🚫 إشارة مكررة ({ev['direction']} ~{ev['duration']}د) داخل {_cd // 60} دقيقة — اتجاهلت")
                        state["_recent_signals"] = _recent
                        continue
                    # سقف تركّز العملة: مايتفتحش أكتر من max_currency_exposure صفقة في نفس اتجاه عملة واحدة
                    _cap = int(p.get("max_currency_exposure", 0) or 0)
                    if _cap:
                        try:
                            _ok, _why = exposure.check(ev, tracker.load_trades(), pending, _cap)
                        except Exception:
                            _ok, _why = True, ""
                        if not _ok:
                            log(f"{pair} 🚫 تركّز عملة — {_why} — اتجاهلت")
                            state["_recent_signals"] = _recent
                            continue
                    _recent[_dkey] = _now_d
                    state["_recent_signals"] = _recent

                if args.dry_run:
                    print("----"); print(notifier.strip_tags(txt)); print("----")
                    if t == "SIGNAL":
                        tr = tracker.open_trade(ev)
                        _stamp_ctx(tr, ev)
                else:
                    # دايمًا نستنى نافذة آخر 30 ثانية من شمعة الـ5 دقائق
                    # (أو نبعت في أقرب لوب لو إحنا جواها بالظبط) + تأكيد ابتعاد السعر
                    now_ts = time.time()
                    _lead = float(pullback._cfg(p).get("send_lead_seconds", 30)) if ev.get("kind") == "pullback" else 30.0
                    send_at = max(_signal_send_at(now_ts, _lead), now_ts)
                    pending.append({"ev": ev, "send_at": send_at, "gen_at": now_ts})
                    _t = datetime.fromtimestamp(send_at, tz=timezone.utc) + timedelta(hours=2)
                    if send_at > now_ts + 1:
                        log(f"{pair} ⏳ هتتبعت الإشارة {_t:%H:%M:%S} (آخر 30 ثانية من شمعة الـ5 دقايق)")
                    else:
                        log(f"{pair} ⏳ الإشارة جاهزة — هتتبعت في ثواني (جوه آخر 30 ثانية)")

        # 💓 نبضة حياة على تليجرام كل 30 دقيقة (مش في وضع الاختبار)
        if not args.dry_run:
            try:
                hb_every = cfg.get("heartbeat_minutes", 30) * 60
                last_hb = state.get("_last_heartbeat", 0)
                if time.time() - last_hb >= hb_every:
                    hb_txt = notifier.format_heartbeat(
                        active, tracker.open_count(),
                        tracker.stats_today(cfg.get("schedule", {}).get("timezone", "Africa/Cairo")))
                    notifier.send_message(tg["token"], tg["chat_id"], hb_txt)
                    state["_last_heartbeat"] = time.time()
                    log("💓 نبضة حياة اتبعتت على تليجرام")
            except Exception as e:
                log(f"⚠️ نبضة الحياة: {e}")

        log(f"دورة خلصت — {active} زوج نشط | صفقات مفتوحة: {tracker.open_count()}")
        # heartbeat للمراقبة (كل دورة)
        try:
            (ROOT / "logs" / "heartbeat.txt").write_text(str(int(time.time())))
            (ROOT / "state" / "heartbeat.txt").write_text(str(int(time.time())))
        except Exception:
            pass
        save_state(state)
        if args.session:
            try:
                (ROOT / "state").mkdir(exist_ok=True)
                import shutil
                for name in ("live_state.json", "lessons.json"):
                    f_src = ROOT / "logs" / name
                    if f_src.exists():
                        shutil.copy2(f_src, ROOT / "state" / name)
                _copy_trades_with_merge()   # دمج ذكي — ماتفقدش صفقات الريبو
                shadow.copy_to_state(ROOT)
            except Exception:
                pass
        if args.session and args.dry_run:
            return
        if args.session:
            state["_dirty_cycles"] = state.get("_dirty_cycles", 0) + 1
            if state["_dirty_cycles"] >= 10:         # حفظ في الريبو كل ~5 دقائق
                _git_sync("periodic")
                state["_dirty_cycles"] = 0
        if args.once:
            return
        # ننام لحد أقرب موعد مهم: إرسال إشارة مستنية أو انتهاء صفقة (نقعد4 ثواني بعد الانتهاء)
        sleep_s = float(loop_s)
        if pending:
            sleep_s = min(sleep_s, max(1.0, min(i["send_at"] for i in pending) - time.time() + 0.3))
        try:
            _ne = tracker.next_expiry()
            if _ne:
                sleep_s = min(sleep_s, max(1.0, _ne - time.time() + 4))
        except Exception:
            pass
        time.sleep(max(1.0, sleep_s))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("تم الإيقاف")
