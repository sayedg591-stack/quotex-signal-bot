"""
ai_reviewer.py — "رأي المراجع الذكي" على كل إشارة
====================================================
وضعان (تختار من config.json → ai_review.mode):

1) mode = "local" (الافتراضي، مجاني وبيشتغل أوفلاين):
   مراجع آلي قائم على القواعد — بياخد نفس بيانات الإشارة (جودة، ترند، RSI،
   جلسة، دروس سابقة) ويدّي قرار: موافق / بحذر / غير موافق + الأسباب.
   ده مش نموذج لغوي — دي طبقة مراجعة ثانية قواعدها شفافة.

2) mode = "api" (اختياري، محتاج مفتاح API بتاعك):
   بيبعت ملخص الإشارة لأي خدمة LLM عندك مفتاحها (Anthropic/OpenAI)
   ويرجع رأيها + السبب، ويتضاف للرسالة. لو فشل الاتصال → بيرجع تلقائي للمراجع المحلي.

⚠️ ملاحظة صادقة: رأي أي نموذج ذكاء اصطناعي هو "مراجعة منطقية/سلامة" —
مش دليل إحصائي إن الصفقة هتكسب، ومش بيزوّد نسبة النجاح المتوقعة لوحده.
"""
from __future__ import annotations

import json

import requests


# ------------------------- المراجع المحلي -------------------------

def _local_review(ev: dict) -> dict:
    qd = ev.get("quality_detail") or {}
    q = int(ev.get("qscore") or 0)
    wp = float(ev.get("win_prob") or 0)
    adx = float(ev.get("adx") or 0)
    rsi5 = qd.get("rsi5")
    touches = (ev.get("zone") or {}).get("touches", 0)
    tf = ev.get("break_tf", 60)

    pros, cons = [], []
    pts = 0

    if q >= 85:
        pts += 3; pros.append(f"جودة استثنائية ({q}/100)")
    elif q >= 75:
        pts += 2; pros.append(f"جودة عالية ({q}/100)")
    elif q >= 70:
        pts += 1; pros.append(f"جودة مقبولة ({q}/100)")
    else:
        cons.append(f"جودة على الحد ({q}/100)")

    if adx >= 25:
        pts += 2; pros.append(f"ترند قوي (ADX {adx:.0f})")
    elif adx >= 18:
        pts += 1; pros.append(f"ترند متوسط (ADX {adx:.0f})")
    else:
        cons.append(f"ترند ضعيف (ADX {adx:.0f})")

    if rsi5 is not None:
        if ev["direction"] == "CALL" and 45 <= rsi5 <= 65:
            pts += 1; pros.append(f"RSI صحي للصعود ({rsi5:.0f})")
        elif ev["direction"] == "PUT" and 35 <= rsi5 <= 55:
            pts += 1; pros.append(f"RSI صحي للهبوط ({rsi5:.0f})")
        elif (ev["direction"] == "CALL" and rsi5 >= 70) or (ev["direction"] == "PUT" and rsi5 <= 30):
            cons.append(f"RSI متشبع ({rsi5:.0f}) — خطر ارتداد")

    if wp >= 0.58:
        pts += 2; pros.append(f"احتمال تاريخي داعم ({wp*100:.0f}%)")
    elif wp >= 0.55:
        pts += 1
    else:
        cons.append(f"احتمال تاريخي متوسط ({wp*100:.0f}%)")

    if touches >= 3:
        pts += 1; pros.append(f"منطقة قوية ({touches} ارتدادات)")
    if tf >= 900:
        pts += 1; pros.append(f"كسر على فريم كبير ({tf//60}د)")

    if ev.get("lesson_warning"):
        cons.append("نمط مشابه خسر قبل كده")

    if pts >= 7 and not cons:
        verdict, icon, conf = "موافق", "✅", min(95, 60 + pts * 5)
    elif pts >= 5:
        verdict, icon, conf = "موافق بحذر", "🟡", min(85, 50 + pts * 5)
    else:
        verdict, icon, conf = "غير موافق", "🔻", max(30, 40 + pts * 4)

    reason = " • ".join((pros[:3] + cons[:2])) if (pros or cons) else "مفيش معطيات كافية"
    return {"verdict": verdict, "icon": icon, "confidence": int(conf),
            "reason": reason, "source": "مراجع محلي (قواعد)"}


# ------------------------- المراجع عبر API -------------------------

def _api_review(ev: dict, cfg: dict) -> dict | None:
    api_cfg = (cfg.get("ai_review") or {}).get("api") or {}
    key = api_cfg.get("api_key", "")
    if not key or key.startswith("PUT_"):
        return None
    provider = api_cfg.get("provider", "anthropic")
    model = api_cfg.get("model", "")

    qd = ev.get("quality_detail") or {}
    summary = {
        "pair": ev["pair"], "direction": ev["direction"],
        "break_timeframe_min": ev["break_tf"] // 60,
        "duration_min": ev["duration"],
        "zone_touches": ev["zone"]["touches"],
        "quality_0_100": ev.get("qscore"),
        "win_prob_history": ev.get("win_prob"),
        "adx": ev.get("adx"),
        "rsi_5m": qd.get("rsi5"),
        "rr": ev["rr"],
        "support_notes": (qd.get("reasons") or [])[:6],
        "risk_notes": (qd.get("blockers") or [])[:4],
        "lesson_warning": ev.get("lesson_warning"),
    }
    prompt = (
        "أنت مراجع إشارات تداول. راجع الإشارة التالية وأجب بصيغة قصيرة جداً:\n"
        "سطر 1: موافق أو غير موافق أو بحذر\n"
        "سطر 2: سبب مختصر (أقل من 20 كلمة)\n"
        f"بيانات الإشارة: {json.dumps(summary, ensure_ascii=False)}"
    )

    try:
        if provider == "anthropic":
            r = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                         "content-type": "application/json"},
                json={"model": model or "claude-sonnet-4-5",
                      "max_tokens": 120,
                      "messages": [{"role": "user", "content": prompt}]},
                timeout=25)
            r.raise_for_status()
            text = "".join(b.get("text", "") for b in r.json().get("content", []))
        else:  # openai-compatible
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "content-type": "application/json"},
                json={"model": model or "gpt-4o-mini", "max_tokens": 120,
                      "messages": [{"role": "user", "content": prompt}]},
                timeout=25)
            r.raise_for_status()
            text = r.json()["choices"][0]["message"]["content"]

        text = (text or "").strip()
        first, _, rest = text.partition("\n")
        v = first.strip()
        if "غير" in v:
            verdict, icon = "غير موافق", "🔻"
        elif "حذر" in v:
            verdict, icon = "موافق بحذر", "🟡"
        elif "موافق" in v:
            verdict, icon = "موافق", "✅"
        else:
            verdict, icon = v[:20] or "غير محدد", "🤖"
        return {"verdict": verdict, "icon": icon,
                "confidence": None,
                "reason": (rest.strip() or text)[:160],
                "source": f"LLM API ({provider})"}
    except Exception as e:
        print(f"[ai_reviewer] فشل API: {str(e)[:120]} — هنرجع للمراجع المحلي")
        return None


# ------------------------- الواجهة -------------------------

def review(ev: dict, cfg: dict) -> dict | None:
    """يرجع dict الرأي أو None لو الميزة مقفولة."""
    rc = cfg.get("ai_review") or {}
    if not rc.get("enabled", True):
        return None
    mode = rc.get("mode", "local")
    if mode == "api":
        out = _api_review(ev, cfg)
        if out:
            return out
    return _local_review(ev)
