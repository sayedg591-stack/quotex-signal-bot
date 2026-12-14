"""
breakout_verdict.py — محكّم الكسر الحقيقي ضد الكسر الكاذب (100% حقيقي أو 100% كاذب)
====================================================================================
مبني على علامات موثقة في كتب التداول:
  Murphy (Technical Analysis of the Financial Markets)
  Bulkowski (Encyclopedia of Chart Patterns)
  Al Brooks (Trading Price Action)
  Coulling (Volume Price Analysis — بروكسي بدون فوليوم)
  Wyckoff (springs / upthrusts)

القرار نهائي: "real" أو "false" — مفيش حل وسط.
أي فيتو (veto) = كسر كاذب فوراً مهما كانت باقي العلامات.
"""
from __future__ import annotations


def _s(x: float) -> str:
    return f"{x:.2f}"


def _pivot_highs(df, k: int = 2) -> list[float]:
    hi = df["high"].values
    out = []
    for i in range(k, len(hi) - k):
        seg = hi[i - k:i + k + 1]
        if hi[i] == seg.max():
            out.append(float(hi[i]))
    return out


def _pivot_lows(df, k: int = 2) -> list[float]:
    lo = df["low"].values
    out = []
    for i in range(k, len(lo) - k):
        seg = lo[i - k:i + k + 1]
        if lo[i] == seg.min():
            out.append(float(lo[i]))
    return out


def assess_breakout(*, direction: str, break_tf: int, st: dict,
                    df_tf, df1, biases: dict, p: dict) -> dict:
    """يرجع {"verdict": "real"|"false", "label": str, "reasons": [..], "net": int, "n_real": int, "n_fake": int}"""
    from strategy import adx, atr, ema, rsi

    if df_tf is None or len(df_tf) < 30:
        return {"verdict": "false", "label": "⚠️ كسر كاذب 100%",
                "reasons": ["✖ بيانات غير كافية للحكم — رفض احتياطي"],
                "net": -99, "n_real": 0, "n_fake": 1}

    is_call = direction == "CALL"
    window = df_tf.tail(p.get("zone_lookback", 200)).reset_index(drop=True)
    atr_last = float(atr(window, p["atr_period"]).iloc[-1])
    if not (atr_last == atr_last and atr_last > 0):
        atr_last = 1e-9

    # ---------- شمعة الكسر ----------
    _t = df_tf["time"]
    if getattr(_t.dtype, "tz", None) is not None:
        _t = _t.dt.tz_convert("UTC").dt.tz_localize(None)
    ts = _t.astype("datetime64[s]").astype("int64")
    try:
        bidx = int((ts - int(st.get("break_ts", 0))).abs().idxmin())
        b = df_tf.loc[bidx]
        bidx_pos = list(df_tf.index).index(bidx)
    except Exception:
        bidx_pos = max(0, len(df_tf) - 8)
        b = df_tf.iloc[bidx_pos]

    b_open, b_close = float(b["open"]), float(b["close"])
    b_high, b_low = float(b["high"]), float(b["low"])
    b_range = max(b_high - b_low, 1e-12)
    b_body = abs(b_close - b_open)
    body_ratio = b_body / b_range
    up_wick = (b_high - max(b_open, b_close)) / b_range
    dn_wick = (min(b_open, b_close) - b_low) / b_range
    against_wick = up_wick if is_call else dn_wick
    # موقع الإغلاق داخل مدى الشمعة: 1 = أغلق عند القمة (CALL)
    close_pos = (b_close - b_low) / b_range if is_call else (b_high - b_close) / b_range

    # حافة المنطقة
    edge = st.get("zone_top") if is_call else st.get("zone_bottom")
    if st.get("kind") == "trendline" and st.get("line_price"):
        edge = st["line_price"]
    edge = float(edge if edge is not None else b_close)
    close_dist = ((b_close - edge) if is_call else (edge - b_close)) / atr_last

    # ---------- الشموع بعد الكسر (حتى شمعة إعادة الاختبار الأخيرة) ----------
    post = df_tf.iloc[bidx_pos + 1:].reset_index(drop=True)
    n_post = len(post)
    if n_post:
        if is_call:
            beyond = post["close"] > edge
        else:
            beyond = post["close"] < edge
        held_bars = int(beyond.sum())
        back_inside = n_post - held_bars
        # أول شمعة بعد الكسر رجعت جوه؟ (فخ سريع)
        quick_return = bool(n_post >= 1 and not bool(beyond.iloc[0]))
        # سلسلة إغلاقات متتالية خارج المنطقة من بداية ما بعد الكسر
        seq = 0
        for v in beyond.values:
            if bool(v):
                seq += 1
            else:
                break
    else:
        held_bars = back_inside = seq = 0
        quick_return = False

    last = df_tf.iloc[-1]
    lo_, lc = float(last["open"]), float(last["close"])
    l_high, l_low = float(last["high"]), float(last["low"])
    retest_range = max(l_high - l_low, 1e-12)
    retest_body = abs(lc - lo_) / retest_range
    retest_dir_ok = (lc > lo_) if is_call else (lc < lo_)
    # هل شمعة الاختبار رفضت الاتجاه بذيل طويل؟
    retest_wick = ((l_high - max(lo_, lc)) if is_call else (min(lo_, lc) - l_low)) / retest_range

    # ADX + EMA + RSI على فريم الكسر
    try:
        adx_val = float(adx(df_tf, 14).iloc[-1])
    except Exception:
        adx_val = 0.0
    try:
        e_fast = ema(df_tf["close"], 9).iloc[-1]
        e_slow = ema(df_tf["close"], 21).iloc[-1]
        ema_up = float(e_fast) > float(e_slow)
        ema_ok = ema_up if is_call else not ema_up
    except Exception:
        ema_ok = False
    try:
        rsi_val = float(rsi(df_tf["close"], 14).iloc[-1])
    except Exception:
        rsi_val = 50.0

    # تقلب: ATR حديث vs أقدم
    atr_ratio = 1.0
    try:
        if len(df_tf) > 120:
            a_now = float(atr(df_tf.tail(30), p["atr_period"]).iloc[-1])
            a_base = float(atr(df_tf.tail(120), p["atr_period"]).iloc[-1])
            if a_base > 0:
                atr_ratio = a_now / a_base
    except Exception:
        pass

    # هيكل: قمم/قيعان أعلى (CALL) أو أدنى (PUT) — مقارنة آخر قمتين وقاعين
    structure_ok = False
    try:
        ph = _pivot_highs(window, 2)
        pl = _pivot_lows(window, 2)
        if len(ph) >= 2 and len(pl) >= 2:
            if is_call:
                structure_ok = ph[-1] > ph[-2] and pl[-1] > pl[-2]
            else:
                structure_ok = ph[-1] < ph[-2] and pl[-1] < pl[-2]
    except Exception:
        pass

    # مساحة خالية للهدف: أقرب مستوى معاكس فوق/تحت السعر (ATR)
    room_atr = 99.0
    try:
        cur = lc
        pts = _pivot_highs(window, 2) if is_call else _pivot_lows(window, 2)
        ahead = [x for x in pts if (x > cur if is_call else x < cur)]
        if ahead:
            nxt = min(ahead, key=lambda x: abs(x - cur))
            room_atr = abs(nxt - cur) / atr_last
    except Exception:
        pass

    # زخم: صافي حركة آخر 3 شموع = مسافة ATR
    try:
        c3 = df_tf["close"].iloc[-3]
        mom_atr = ((lc - float(c3)) if is_call else (float(c3) - lc)) / atr_last
    except Exception:
        mom_atr = 0.0

    # إعادة الاختبار: هل رجعت السعر بعمق لجوه المنطقة؟
    retest_depth = 0.0
    zt, zb = st.get("zone_top"), st.get("zone_bottom")
    if zt is not None and zb is not None and zt > zb:
        if is_call:
            retest_depth = max(0.0, (zt - float(df_tf["low"].iloc[-1])) / max(zt - zb, 1e-12))
        else:
            retest_depth = max(0.0, (float(df_tf["high"].iloc[-1]) - zb) / max(zt - zb, 1e-12))

    # الجلسة من وقت شمعة الكسر (UTC)
    try:
        h = int(b["time"].hour)
    except Exception:
        h = 12
    active_session = 8 <= h < 21

    # قاعدة الشموع قبل الكسر (تجميع) — عدد الشموع اللي لامست المنطقة قبل الكسر
    touches = int(st.get("touches") or 0)

    # عدد الفريمات المؤكدة (biases)
    tf_dir = 1 if is_call else -1
    aligned_tfs = sum(1 for v in (biases or {}).values() if v == tf_dir)

    # =========================================================================
    real: list[tuple[int, str]] = []    # (وزن موجب, سبب)
    fake: list[tuple[int, str]] = []    # (وزن موجب, سبب)
    vetoes: list[str] = []              # فيتو = كاذب فوراً

    # ------------------------- إغلاق الكسر -------------------------
    if close_dist >= 0.5:
        real.append((3, f"إغلاق حاسم بعيد عن المنطقة ({_s(close_dist)} ATR) — قاعدة الإغلاق الحاسم"))
    elif close_dist >= 0.25:
        real.append((2, f"إغلاق خارج المنطقة ({_s(close_dist)} ATR)"))
    elif close_dist >= 0.08:
        fake.append((2, f"إغلاق ملاصق للمنطقة ({_s(close_dist)} ATR) — غير حاسم"))
    else:
        fake.append((3, f"إغلاق عند حافة المنطقة ({_s(close_dist)} ATR) — كسر بلا إغلاق"))

    # ------------------------- جسم شمعة الكسر -------------------------
    if body_ratio >= 0.55:
        real.append((2, f"جسم شمعة الكسر قوي ({body_ratio*100:.0f}% من المدى) — شمعة مؤسِّسة"))
    elif body_ratio >= 0.4:
        real.append((1, f"جسم مقبول ({body_ratio*100:.0f}%)"))
    elif body_ratio <= 0.3:
        fake.append((2, f"جسم ضعيف ({body_ratio*100:.0f}%) — شمعة مترددة (دواجي/بين بار)"))

    # ------------------------- الذيل ضد الاتجاه -------------------------
    if against_wick <= 0.2:
        real.append((1, "ذيل ضئيل عكس الاتجاه — لا رفض"))
    elif against_wick >= 0.55:
        fake.append((3, f"ذيل طويل عكس الاتجاه ({against_wick*100:.0f}%) — رفض واضح (pin bar مضاد)"))
    elif against_wick >= 0.4:
        fake.append((2, f"ذيل كبير عكس الاتجاه ({against_wick*100:.0f}%)"))

    # ------------------------- موقع الإغلاق داخل المدى -------------------------
    if close_pos >= 0.66:
        real.append((2, "الشمعة أغلقت قرب أقصى نقطة في اتجاه الكسر — إغلاق قوة"))
    elif close_pos <= 0.33:
        fake.append((2, "الشمعة أغلقت قرب الطرف المعاكس — ضعف واضح"))

    # ------------------------- الفيتو: رفض كبير + جسم ضعيف -------------------------
    if against_wick >= 0.65 and body_ratio <= 0.3:
        vetoes.append("شمعة الكسر رفضت بعنف ورجعت (فيتو: رفض + جسم ضعيف)")

    # ------------------------- شموع بعد الكسر -------------------------
    if n_post:
        if back_inside == 0 and held_bars >= 2:
            real.append((2, f"استمرار التداول خارج المنطقة {held_bars} شموع — لا رجوع"))
        if quick_return and back_inside >= max(1, n_post // 2):
            fake.append((3, "رجوع سريع داخل المنطقة بعد الكسر — فخ نمطي (bull/bear trap)"))
        elif back_inside > n_post / 2:
            fake.append((2, "أغلب الشموع بعد الكسر رجعت داخل المنطقة"))
        if seq >= 2:
            real.append((1, f"سلسلة إغلاقات متتالية خارج المنطقة ({seq}) — متابعة شرائية/بيعية"))
    # ------------------------- فيتو: رجوع فوري -------------------------
    if quick_return and n_post >= 1 and back_inside >= 2:
        vetoes.append("الكسر ارتد للمنطقة فوراً في أول شمعة (فيتو: فخ سريع)")

    # ------------------------- تقلب -------------------------
    if atr_ratio >= 1.1:
        real.append((1, f"تمدّد التقلب بالتزامن مع الكسر ({_s(atr_ratio)}x) — بروكسي الفوليوم الصاعد"))
    elif atr_ratio <= 0.8:
        fake.append((2, f"تقلب منخفض عند الكسر ({_s(atr_ratio)}x) — لا تأكيد للمشاركة"))

    # ------------------------- ترند -------------------------
    if adx_val >= 25:
        real.append((2, f"ترند قوي على فريم الكسر (ADX {adx_val:.0f})"))
    elif adx_val < 18:
        fake.append((2, f"ترند ضعيف (ADX {adx_val:.0f}) — سوق عرضي يولد كسور كاذبة"))

    # ------------------------- EMA -------------------------
    if ema_ok:
        real.append((1, "EMA 9 مع EMA 21 على فريم الكسر في اتجاه الصفقة"))
    else:
        fake.append((1, "EMA 9 معاكسة لـ EMA 21 — ميل المتوسطات ضد الكسر"))

    # ------------------------- RSI -------------------------
    if is_call:
        if 45 <= rsi_val <= 70:
            real.append((1, f"RSI صحي ({rsi_val:.0f}) — زخم صاعد بلا تشبع"))
        elif rsi_val > 78:
            fake.append((2, f"RSI متشبع شرائي ({rsi_val:.0f}) — دخول بعد استنفاد الحركة"))
        elif rsi_val < 35:
            fake.append((1, f"RSI ضعيف ({rsi_val:.0f}) رغم اتجاه صاعد — تناقض زخم"))
    else:
        if 30 <= rsi_val <= 55:
            real.append((1, f"RSI صحي للهبوط ({rsi_val:.0f}) — زخم هابط بلا تشبع"))
        elif rsi_val < 22:
            fake.append((2, f"RSI متشبع بيعي ({rsi_val:.0f}) — دخول بعد استنفاد الحركة"))
        elif rsi_val > 65:
            fake.append((1, f"RSI قوي ({rsi_val:.0f}) رغم اتجاه هابط — تناقض زخم"))

    # ------------------------- الهيكل -------------------------
    if structure_ok:
        real.append((2, "هيكل السوق يدعم الاتجاه (قمم وقيعان %s)" % ("أعلى" if is_call else "أدنى")))
    else:
        fake.append((1, "هيكل السوق غير منسجم مع اتجاه الكسر"))

    # ------------------------- مساحة الهدف -------------------------
    if room_atr >= 2.2:
        real.append((1, f"مسار حر خالي {_s(min(room_atr, 9.9))} ATR — مساحة للهدف"))
    elif room_atr <= 1.2:
        fake.append((2, f"مقاومة/دعم معاكس قريب ({_s(room_atr)} ATR) — مساحة ضيقة"))


    # ------------------------- زخم آخر 3 شموع -------------------------
    if mom_atr >= 0.8:
        real.append((2, f"زخم مدفوع في الاتجاه ({_s(mom_atr)} ATR في 3 شموع)"))
    elif mom_atr <= 0.05:
        fake.append((2, "زخم متوقف بعد الكسر — حركة تافة"))

    # ------------------------- عمق إعادة الاختبار -------------------------
    if 0 < retest_depth < 0.5 and retest_dir_ok and retest_body >= 0.5:
        real.append((2, "إعادة اختبار سليمة ضحلة أغلقت بقوة في الاتجاه"))
    elif retest_depth >= 0.9:
        fake.append((2, "إعادة الاختبار رجعت لجوه المنطقة بعمق — الكسر ضعيف"))
    if retest_dir_ok and retest_body >= 0.6:
        real.append((1, "شمعة إعادة الاختبار قوية بجسم واضح"))
    elif not retest_dir_ok:
        fake.append((2, "شمعة إعادة الاختبار أغلقت عكس الاتجاه — رفض"))
    if retest_wick >= 0.5 and not retest_dir_ok:
        fake.append((1, "ذيل شمعة الاختبار طويل للخلف — رفض"))

    # ------------------------- استنفاد الشمعة (مطاردة) -------------------------
    if b_body >= 2.2 * atr_last:
        fake.append((2, "شمعة الكسر ممتدة جداً (≥2.2 ATR) — الحركة استُنفدت، دخول متأخر"))
    if close_dist >= 2.2:
        fake.append((2, "السعر ابتعد ≥2.2 ATR عن المنطقة — مطاردة سعرية"))

    # ------------------------- الجلسة -------------------------
    if active_session:
        real.append((1, "جلسة سيولة عالية (لندن/نيويورك) — احترام أعلى للكسور"))
    else:
        fake.append((2, "جلسة آسيوية هادئة — الكسور فيها أقل موثوقية"))

    # ------------------------- جودة المنطقة -------------------------
    if touches >= 3:
        real.append((1, f"منطقة مختبَرة {touches} مرات — مستوى موثوق"))
    if touches >= 5:
        fake.append((1, f"5 لمسات+ على المستوى ({touches}) — مستوى مستهلك"))

    # ------------------------- توافق الفريمات -------------------------
    if aligned_tfs >= 4:
        real.append((2, f"توافق {aligned_tfs}/4 فريمات مع الاتجاه — دعم متعدد الأطر"))
    elif aligned_tfs <= 2:
        fake.append((2, f"توافق فريمات ضعيف ({aligned_tfs}/4)"))

    # =========================================================================
    net = sum(w for w, _ in real) - sum(w for w, _ in fake)
    is_real = (net >= 4) and (len(vetoes) == 0)

    verdict = "real" if is_real else "false"
    label = "✅ كسر حقيقي 100%" if is_real else "❌ كسر كاذب 100%"

    # أفضل الأسباب: الفيتو أولاً ثم الأعلى وزناً — نعرض 6
    if not is_real:
        chosen = [("✖ " + v, 99) for v in vetoes[:2]] + \
                 [(f"✖ {t}", w) for w, t in sorted(fake, key=lambda x: -x[0])]
        # لو Net موجب بس تحت العتبة، نبين أقوى أسباب الحقيقي كمان عشان التوازن
        if net > 0:
            chosen += [(f"✔ {t}", 0) for w, t in sorted(real, key=lambda x: -x[0])[:1]]
    else:
        chosen = [(f"✔ {t}", w) for w, t in sorted(real, key=lambda x: -x[0])]
        chosen += [(f"✖ {t}", 0) for w, t in sorted(fake, key=lambda x: -x[0])[:1]]

    reasons = []
    seen = set()
    for txt, _ in chosen:
        if txt not in seen:
            reasons.append(txt)
            seen.add(txt)
        if len(reasons) >= 6:
            break

    return {"verdict": verdict, "label": label, "reasons": reasons,
            "net": net, "n_real": len(real), "n_fake": len(fake),
            "vetoes": vetoes}
