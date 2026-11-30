# -*- coding: utf-8 -*-
"""Сканер сделок для бота идей: кандидаты с уровнями (стоп, цель) — администратору в личные сообщения.

1) Вечером (19:25 МСК, будни) — сканер по дневным свечам (проверка №24, newsbot/anomaly/scan_core.py): ликвидные акции, лонг и шорт,
   вход по закрытию, стоп за уровнем / 2,5 ATR, цель 5R, срок до 60 торговых дней. Присылаются только бумаги, у которых оценка модели
   не ниже порога, при котором отбор давал плюс вне выборки; не больше K в день. Модель — ANOM_MODELS/scan_model.pkl (создаётся
   только если проверка пройдена); без неё вечерний сканер молчит.
2) Внутри дня (10:00–18:50) — сигналы стратегий виртуального счёта (paper_anom.json новостного бота), проверенных на 5-минутных
   свечах: S1 (аномальный рост → лимит на откате 50% хода, тейк +25% хода, до 5 дней), F4 и F2 с модель-фильтром «верхние 30%».
   Их выход — как в проверках; стоп в них не ставился (стопы ухудшали результат) — показывается аварийный стоп за уровнем.
Под каждым кандидатом — кнопка «📝 Оформить идею»: обычный разбор и превью для публикации. Не является индивидуальной
инвестиционной рекомендацией.
"""
import copy
import html
import json
import os
import pickle
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "anomaly"))
MSK = 3 * 3600
SCAN_AT = os.environ.get("SCAN_AT", "19:25")
_M = {}
INTRA = {"S1": "аномальный рост → покупка на откате 50% хода, тейк +25% хода, до 5 торговых дней (№12–15: ~+1,5% на сделку, ~88% прибыльных на 5-мин свечах 2020–2026)",
         "F4": "аномальное падение → покупка сразу, тейк +200% хода, до 20 торговых дней; модель-фильтр «верхние 30%» (№18, №22: ~+5,5…7,4% на сделку, 59–67% прибыльных)",
         "F2": "аномальный рост → покупка сразу, держать 10 торговых дней; модель-фильтр «верхние 30%» (№18, №22: ~+3…4% на сделку, ~52% прибыльных)"}


def log(*a):
    print(time.strftime("%H:%M:%S"), "[сканер]", *a, flush=True)


# ---------------- аварийная остановка (по виртуальному счёту S1/F4/F2) ----------------
# Вес сделки в капитале (№30, переоценка открытых позиций): S1 и F4 — 5%, F2 — 2,5% (половинный риск: в №26 F2 на 2023–2026 не прошла
# тест перестановкой, p = 0,09). Потолок загрузки счёта — 150%: сигнал, который не влезает, приходит с пометкой «вне лимита» и в учёт
# сборной стратегии не идёт (без потолка в дни массовых сигналов счёт обнулялся — просадка с переоценкой −116% при 10% на сделку).
WEIGHT = {"S1": float(os.environ.get("W_S1", "0.05")), "F4": float(os.environ.get("W_F4", "0.05")), "F2": float(os.environ.get("W_F2", "0.025"))}
LOAD_CAP = float(os.environ.get("LOAD_CAP", "1.5"))
# Приоритет под потолком (№31: F2 слабая — +0,85% на сделку за 2008–2026, 11 из 19 лет — и при общем потолке вытесняет F4):
# F2 берётся, только если после неё загрузка не выше F2_LOAD_MAX (место выше остаётся для S1 и F4) и открыто не больше F2_MAX_OPEN F2.
F2_LOAD_MAX = float(os.environ.get("F2_LOAD_MAX", "1.0"))
F2_MAX_OPEN = int(os.environ.get("F2_MAX_OPEN", "2"))
KS_DAY = float(os.environ.get("KS_DAY", "-0.02"))      # убыток закрытых сделок за день, доля капитала → стоп до завтра
KS_STREAK = int(os.environ.get("KS_STREAK", "3"))       # убыточных сделок подряд (последняя — сегодня) → стоп до завтра
KS_DD = float(os.environ.get("KS_DD", "-0.20"))         # просадка от пика (закрытые + переоценка открытых) → сигнал «остановитесь и разберитесь»
KS_DD_MODE = os.environ.get("KS_DD_MODE", "alert")       # аудит №47 (28.11.2026): «alert» — только сообщение, входы НЕ блокируются (автостоп стоил ~1,4 п.п./год
                                                          # и просадку не уменьшал); «halt» — как раньше, стоп до /resume
# Торги выходного дня (сб/вс): сигналы, сводка и вечерний сканер работают и в выходные (WEEKEND_TRADING=0 — выключить).
# Сигналы выходных по умолчанию — только наблюдение (на истории стратегии не проверялись, ликвидность ниже); WEEKEND_LIVE=1 — в учёт.
WEEKEND = os.environ.get("WEEKEND_TRADING", "1") != "0"
WEEKEND_LIVE = os.environ.get("WEEKEND_LIVE", "0") == "1"
WD_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]


def _paper():
    base = os.environ.get("STATE_DIR") or os.environ.get("NEWS_STATE") or ""
    try:
        st = json.load(open(os.path.join(base, "channel", "paper_anom.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _apply_removed(st)


def _apply_removed(st):
    """Сделки, убранные из портфеля вручную (/remove): «убрать» — сделка не учитывается совсем; «закрыть» — закрыта по цене на момент команды."""
    rm = _M.get("removed") or {}
    if not st or not rm:
        return st
    st = copy.deepcopy(st)
    st["orders"] = [o for o in st.get("orders") or [] if _trade_key(o) not in rm]
    out = []
    for x in st.get("trades") or []:
        r = rm.get(_trade_key(x))
        if not r:
            out.append(x)
        elif r.get("mode") == "close" and x.get("entry"):
            out.append(dict(x, exit=r["px"], exit_day=r["day"], manual=True, stale_px=bool(r.get("stale_px")),
                            exit_why="закрыта вручную" + (" по последней известной (нерыночной) цене" if r.get("stale_px") else ""),
                            ret=float(r["px"]) / float(x["entry"]) - 1 - 0.001))
    st["trades"] = out
    return st


def _ctx(PW):
    _M["removed"] = PW.S.get("removed") or {}
    _M["PW_S"] = PW.S
    _M["inlim"] = PW.S.setdefault("inlim", {})
    _M["inlim_since"] = PW.S.setdefault("inlim_since", time.strftime("%Y-%m-%d", msk()))


def _cap(PW):
    """Капитал счёта для расчёта в рублях: /capital, иначе PORTFOLIO_CAPITAL / BOT_CAPITAL, иначе 100 000 ₽."""
    return float(PW.S.get("capital") or os.environ.get("PORTFOLIO_CAPITAL") or os.environ.get("BOT_CAPITAL") or 100000)


SIZING_SINCE = os.environ.get("SIZING_SINCE", "2026-11-25")   # аудит B1-4: с этой даты размер — от текущего капитала по закрытым


def _build_sizes(st, inlim=None):
    """Размер каждой сделки в лимите — в долях начального капитала, как в исследованиях №27/30/31: доля × (1 + результат сделок,
    закрытых ДО дня входа). Сделки до SIZING_SINCE — по старому правилу (доля от начального капитала), чтобы история не пересчитывалась.
    → {ключ сделки: размер}; заодно _M["realized"] — текущий результат закрытых (доля начального капитала)."""
    inlim = _M.get("inlim") or {} if inlim is None else inlim
    tr = [x for x in st.get("trades") or [] if x.get("entry") and _live(x) and _in(x, inlim)]
    tr.sort(key=lambda x: (str(x.get("entry_at") or x.get("day")), x.get("t")))
    closed = sorted([x for x in tr if x.get("exit") is not None and x.get("ret") is not None], key=lambda x: x.get("exit_day") or "")
    sizes, cash, j = {}, 0.0, 0
    for x in tr:
        d_in = str(x.get("entry_at") or x.get("day"))[:10]
        while j < len(closed) and (closed[j].get("exit_day") or "") < d_in:
            c = closed[j]
            cash += sizes.get(_trade_key(c), WEIGHT.get(c.get("strat", "S1"), 0.1)) * float(c["ret"])
            j += 1
        w = WEIGHT.get(x.get("strat", "S1"), 0.1)
        sizes[_trade_key(x)] = w if (x.get("day") or "") < SIZING_SINCE else w * max(0.0, 1 + cash)
    for c in closed[j:]:
        cash += sizes.get(_trade_key(c), WEIGHT.get(c.get("strat", "S1"), 0.1)) * float(c["ret"])
    _M["sizes"], _M["realized"] = sizes, cash
    return sizes


PER_TICKER_SINCE = os.environ.get("PER_TICKER_SINCE", "2026-11-25")   # аудит B1-1: с этой даты — одна позиция на бумагу
AUDIT47_SINCE = os.environ.get("AUDIT47_SINCE", "2026-11-28")   # аудит №47: просадка −20% — сигнал без автостопа; лимит S1 — по минимуму цены; дата = день загрузки кода на GitHub
V3_HARD_CAP = os.environ.get("V3_HARD_CAP", "1") != "0"   # №48–50: общий потолок 150% жёсткий и для входов v3 (новая позиция v3 урезается до остатка)
V3CAP_SINCE = os.environ.get("V3CAP_SINCE", "2026-11-29")
V3DUP_SINCE = os.environ.get("V3DUP_SINCE", "2026-11-30")   # аудит P1-3б: с этой даты v3 не берёт бумагу, по которой есть позиция или лимит S1 сборной (одна позиция на бумагу в обе стороны)
RULE_EXTRA = []   # будущие смены правил: ("ГГГГ-ММ-ДД", "ключ", "значение") — добавлять сюда, не переписывая прошлые


def rule_table():
    """Таблица смен правил портфеля: (дата начала, правило, значение). Пустая дата — с начала счёта."""
    return [("", "sizing", "initial"), ("", "per_ticker", "any"), ("", "ks_dd", "halt"), ("", "s1_fill", "snapshot"),
            (SIZING_SINCE, "sizing", "current"), (PER_TICKER_SINCE, "per_ticker", "one"),
            (AUDIT47_SINCE, "ks_dd", "alert"), (AUDIT47_SINCE, "s1_fill", "low"),
            ("", "v3_cap", "soft"), (V3CAP_SINCE, "v3_cap", "hard" if V3_HARD_CAP else "soft"),
            ("", "v3_dup", "allow"), (V3DUP_SINCE, "v3_dup", "block")] + list(RULE_EXTRA)


def rules_at(day):
    """Какие правила действовали в день входа `day` (последняя смена с датой ≤ day по каждому правилу)."""
    r = {}
    for d, k, v in sorted(rule_table(), key=lambda z: z[0]):
        if (day or "9") >= d:
            r[k] = v
    return r


def sizing_base(x):
    """«initial» — размер от начального капитала (до SIZING_SINCE), «current» — от текущего капитала по закрытым."""
    return rules_at(x.get("day") or "9")["sizing"]


def _sz(x):
    """Размер сделки в долях начального капитала (после _build_sizes); новая сделка — доля × текущий капитал по закрытым."""
    k = _trade_key(x)
    if k in (_M.get("sizes") or {}):
        return _M["sizes"][k]
    w = WEIGHT.get(x.get("strat", "S1"), 0.1)
    return w if (x.get("day") or "9") < SIZING_SINCE else w * max(0.0, 1 + float(_M.get("realized") or 0))


def _rub(x):
    return f"{x:+,.0f} ₽".replace(",", " ")


V3_MODS = {"mom": "импульс лидеров — держим, пока бумага в числе лидеров (проверка по пятницам), без срока; стоп 3%, дальше безубыток",
           "pull": "откат в тренде — цель +3R (≈+9%), трейлинг-стоп, не дольше 40 торговых дней",
           "sbrk": "шорт пробоя на падающем рынке — цель 3R, безубыток после 1R, трейлинг, не дольше 10 торговых дней"}


def _v3():
    """Вторая стратегия (v3, bot.js пишет STATE_DIR/signals.json): открытые позиции, сигналы на завтра, последние сделки. Устарело > 4 сут — None."""
    base = os.environ.get("STATE_DIR") or os.environ.get("NEWS_STATE") or ""
    try:
        js = json.load(open(os.path.join(base, "signals.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        made = time.mktime(time.strptime(js.get("made", "")[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
        if time.time() - made > 4 * 86400:
            return None
    except (ValueError, OverflowError):
        return None
    rm = _M.get("removed") or {}
    if rm:
        js = dict(js, open=[o for o in js.get("open") or [] if f"v3:{o['t']}@{o['d0']}" not in rm])
    return js


def _v3_key(o):
    return f"open:{o['t']}@{o['d0']}"


def _v3_fit(o):
    """Доля позиции v3, взятая на счёт (жёсткий потолок 150%): 1 — целиком; < 1 — урезана при входе."""
    rec = ((_M.get("PW_S") or {}).get("v3_fit") or {}).get(_v3_key(o))
    return float(rec["fit"]) if rec else 1.0


def _v3_load(js=None):
    js = js if js is not None else _v3()
    return sum(abs(float(o.get("w") or 0)) * _v3_fit(o) for o in (js or {}).get("open") or [])


def _v3_fit_adj(PW, js):
    """Поправка результата v3 на урезанные позиции: −(1 − доля) × вес при входе × результат позиции (открытой или закрытой)."""
    fits = PW.S.get("v3_fit") or {}
    if not fits:
        return 0.0
    now = {_v3_key(o): float(o.get("pnl") or 0) for o in (js or {}).get("open") or []}
    done = {f"open:{x['t']}@{x['d0']}": float(x.get("ret") or 0) for x in (js or {}).get("recent") or [] if x.get("d1")}
    adj = 0.0
    for k, rec in fits.items():
        if k in now:
            rec["r"] = now[k]
        elif k in done:
            rec["r"], rec["closed"] = done[k], True
        adj += (1 - float(rec["fit"])) * float(rec["w0"]) * float(rec.get("r") or 0)
    return adj


def _prev_wd_str(day):
    d = time.mktime(time.strptime(day, "%Y-%m-%d")) - 86400
    while time.localtime(d).tm_wday >= 5:
        d -= 86400
    return time.strftime("%Y-%m-%d", time.localtime(d))


def _v3_part(PW):
    """Результат v3 на реальном счёте (модель × половинный размер) с момента подключения — в долях капитала."""
    js = _v3()
    if not js or not js.get("equity"):
        return float((PW.S.get("v3_last") or 0.0))
    base = PW.S.setdefault("v3_base", {"day": time.strftime("%Y-%m-%d", msk()), "eq": float(js["equity"])})
    v = (float(js["equity"]) / max(1.0, float(base["eq"])) - 1) * float(js.get("scale") or 0.5)
    v -= _v3_fit_adj(PW, js)
    PW.S["v3_last"] = v
    return v


def risk_state(PW, st=None, today=None):
    """Состояние виртуального счёта и предохранителя. → dict(day_pnl, streak, eq, peak, dd, halted, why)."""
    _M["removed"] = PW.S.get("removed") or {}
    st = st if st is not None else _paper()
    today = today or time.strftime("%Y-%m-%d", msk())
    ks = PW.S.setdefault("ks", {})
    out = dict(day_pnl=0.0, streak=0, eq=0.0, peak=0.0, dd=0.0, n=0, halted=False, why="")
    st = st or {"trades": [], "orders": []}   # без сделок сборной общий порог всё равно считается (v3 на том же счёте)
    inlim = PW.S.get("inlim") or {}
    _M["inlim_since"] = PW.S.get("inlim_since") or _M.get("inlim_since")
    done = [x for x in st.get("trades") or [] if x.get("exit") is not None and x.get("ret") is not None
            and _live(x) and _in(x, inlim)]
    done.sort(key=lambda x: (x.get("exit_day") or "", x.get("sig_at") or ""))
    _build_sizes(st, inlim)
    curve = [0.0]
    for x in done:
        curve.append(curve[-1] + _sz(x) * float(x["ret"]))
    k0 = min(int(ks.get("dd_reset_n", 0)), len(curve) - 1)   # после /resume пик считается с момента возобновления
    eq, peak = curve[-1], max(curve[k0:])
    # переоценка открытых позиций по последним ценам виртуального счёта (paper_anom сохраняет last_px)
    px = st.get("last_px") or {}
    pxt = st.get("px_t") or {}
    op = [x for x in st.get("trades") or [] if x.get("entry") and not x.get("exit") and _live(x) and _in(x, inlim)]
    # аудит B1-3: позиция без свежей цены (остановка торгов) — по последней известной цене (или цене входа), с пометкой, а не молча нулём
    stale = []
    for x in op:
        d_px = pxt.get(x["t"]) or (st.get("px_at") or "")[:10]
        if not px.get(x["t"]):
            stale.append((x["t"], None))     # цены не было с входа — оценка по цене входа (не путать с «старой ценой»)
        elif d_px and d_px < _prev_wd_str(today):
            stale.append((x["t"], d_px))
    mtm = sum(_sz(x) * (float(px.get(x["t"]) or x["entry"]) / float(x["entry"]) - 1) for x in op)
    eq_m = eq + mtm
    peak_m = max(float(ks.get("peak_mtm", eq_m)), eq_m, peak)
    ks["peak_mtm"] = peak_m
    dd = min((1 + eq) / (1 + peak) - 1, (1 + eq_m) / (1 + peak_m) - 1)
    day_pnl = sum(_sz(x) * float(x["ret"]) for x in done if x.get("exit_day") == today)
    streak = 0
    for x in reversed(done):
        if float(x["ret"]) <= 0:
            streak += 1
        else:
            break
    last_today = bool(done) and done[-1].get("exit_day") == today
    # аудит B1-2: порог −20% — по всему счёту (сборная + v3 в реальном половинном размере), как в правилах
    v3p = _v3_part(PW)
    tot_m = eq_m + v3p
    peak_t = max(float(ks.get("peak_tot", 0.0)), tot_m)   # учёт начинается с нуля
    ks["peak_tot"] = peak_t
    dd_tot = (1 + tot_m) / (1 + peak_t) - 1
    out.update(day_pnl=day_pnl, streak=streak, eq=eq, peak=peak, dd=dd, n=len(done), mtm=mtm, eq_m=eq_m, peak_m=peak_m, open=len(op),
               stale=stale, v3p=v3p, tot_m=tot_m, dd_tot=dd_tot)
    dd_why = ""
    if dd <= KS_DD:
        dd_why = f"просадка виртуального счёта {dd:.1%} от пика с переоценкой открытых позиций (порог {KS_DD:.0%})"
    elif dd_tot <= KS_DD:
        dd_why = f"просадка всего счёта (сборная + v3) {dd_tot:.1%} от пика с переоценкой (порог {KS_DD:.0%})"
    if KS_DD_MODE != "halt":
        ks.pop("dd_halt", None)                # остановка по просадке из прежнего режима не действует
        # аудит №47: только сигнал «остановитесь и разберитесь», без блокировки входов; одно сообщение на эпизод
        if dd_why:
            out["dd_alert"] = dd_why
            if not ks.get("dd_alert"):
                ks["dd_alert"] = dd_why
                out["alert_new"] = True
                ks.setdefault("dd_episodes", []).append(dict(start=today, dd=round(min(dd, dd_tot), 4)))   # журнал эпизодов для разбора
        elif ks.get("dd_alert") and min(dd, dd_tot) > KS_DD / 2:
            ks.pop("dd_alert", None)           # эпизод закончился: просадка меньше половины порога
            if ks.get("dd_episodes") and not ks["dd_episodes"][-1].get("end"):
                ks["dd_episodes"][-1]["end"] = today
    if KS_DD_MODE == "halt" and ks.get("dd_halt"):
        out.update(halted=True, why=ks.get("dd_why") or "просадка")
    elif KS_DD_MODE == "halt" and dd_why:
        ks.update(dd_halt=True, dd_why=dd_why + (" — новые входы обеих стратегий остановлены" if "всего счёта" in dd_why else ""))
        out.update(halted=True, why=ks["dd_why"], new=True)
    elif ks.get("day") == today:
        out.update(halted=True, why=ks.get("why") or "")
    elif day_pnl <= KS_DAY:
        ks.update(day=today, why=f"убыток закрытых сделок за день {day_pnl:.1%} капитала (порог {KS_DAY:.0%})")
        out.update(halted=True, why=ks["why"], new=True)
    elif streak >= KS_STREAK and last_today:
        ks.update(day=today, why=f"{streak} убыточные сделки подряд (порог {KS_STREAK})")
        out.update(halted=True, why=ks["why"], new=True)
    return out


def guard(PW, admin):
    """True — сигналы можно присылать. При срабатывании — одно сообщение администратору."""
    rs = risk_state(PW)
    if rs.get("alert_new"):
        PW.say(admin, f"🛑 <b>Просадка дошла до порога</b>: {html.escape(rs['dd_alert'])}.\n"
                      "Остановитесь и разберитесь (журнал, отчёт за день, что изменилось на рынке). Новые сигналы бот продолжает присылать в учёт — "
                      "по правилам (аудит №47) автоматическая остановка не включается: она стоила около 1,4 п.п. в год и просадку не уменьшала. "
                      "Решение брать ли следующие сделки — за вами.\n"
                      f"Виртуальный счёт: закрытые {rs['eq']:+.1%}, с переоценкой {rs.get('eq_m', rs['eq']):+.1%} (пик {rs.get('peak_m', rs['peak']):+.1%}); "
                      f"весь счёт с v3 {rs.get('tot_m', 0):+.1%}, просадка {rs.get('dd_tot', 0):.1%}.")
        PW.save()
    if rs.get("new"):
        dd_mode = PW.S["ks"].get("dd_halt")
        PW.say(admin, f"🛑 <b>Аварийная остановка</b>: {html.escape(rs['why'])}.\n"
                      + ("Сигналы остановлены до команды /resume — сначала разберитесь, что пошло не так (журнал и отчёт за день)."
                         if dd_mode else "Сигналы остановлены до 10:00 следующего торгового дня.")
                      + f"\nВиртуальный счёт: закрытые {rs['eq']:+.1%}, с переоценкой открытых {rs.get('eq_m', rs['eq']):+.1%} (пик {rs.get('peak_m', rs['peak']):+.1%}), "
                        f"сегодня {rs['day_pnl']:+.1%}, убыточных подряд {rs['streak']}.")
        PW.save()
    return not rs["halted"]


def msk():
    return time.gmtime(time.time() + MSK)


# Правило по умолчанию (проверки №23, №24б): только по тренду (цена выше растущей SMA50 для лонга, ниже падающей — для шорта);
# способ выбора среди трендовых сигналов на истории не помог (ни признаки, ни модель не лучше случайного) — берутся 3 случайных.
# Вне выборки: 3 случайных трендовых в день — 2014–2019 +0,10R на сделку (6 из 6 лет в плюсе), 2020–2026 +0,28R (6 из 7);
# все трендовые — +0,06R / +0,23R. Лучшая «по отбору» модель — хуже (+0,02R / +0,19R), поэтому не используется.
TREND_RULE = dict(type="rule", rank="случайно", rank_idx=None, k=3, thr=-1e9, model=None,
                  late=dict(R=0.28, per_year=750, win=0.36, pos=6, years={y: 0 for y in range(2020, 2027)}, early=0.10, early_pos="6 из 6"),
                  calib=[dict(lo=-1e9, hi=1e9, n=0, R=0.28)])


def model():
    p = os.path.join(os.environ.get("ANOM_MODELS") or os.path.join(HERE, "..", "anomaly", "models"), "scan_model.pkl")
    if not os.path.exists(p):
        return TREND_RULE
    mt = os.path.getmtime(p)
    if _M.get("mt") != mt:
        _M["rec"], _M["mt"] = pickle.load(open(p, "rb")), mt
    return _M["rec"]


def _df(B):
    import pandas as pd
    df = pd.DataFrame([dict(d=b["t"][:10], o=b["o"], h=b["h"], l=b["l"], c=b["c"], v=b.get("v") or 0) for b in B if b.get("c")])
    if df.empty:
        return df
    df["d"] = pd.to_datetime(df["d"])
    return df[df["d"].dt.weekday < 5].reset_index(drop=True)


def daily(t, days=430, index=False):
    import common as C
    p = (f"engines/stock/markets/index/securities/{t}/candles.json" if index
         else f"engines/stock/markets/shares/boards/TQBR/securities/{t}/candles.json")
    return _df(C.candles(p, days, 24))


def universe(n=150):
    from common import iss, table
    js = iss("engines/stock/markets/shares/boards/TQBR/securities.json",
             **{"iss.only": "marketdata", "marketdata.columns": "SECID,VALTODAY"})
    from common import active_shares
    act = active_shares()
    rows = [r for r in table(js, "marketdata") if r.get("VALTODAY") and (not act or r["SECID"] in act)]
    return [r["SECID"] for r in sorted(rows, key=lambda r: -float(r["VALTODAY"]))[:n]]


def calib(rec, p):
    for c in rec.get("calib") or []:
        if c["lo"] <= p <= c["hi"]:
            return c
    cs = rec.get("calib") or []
    return (cs[-1] if cs and p > cs[-1]["hi"] else cs[0]) if cs else None


def scan(tickers=None):
    """→ (кандидаты, сообщение-причина). Кандидат: dict(t, side, entry, stop, target, risk, level, atr, p, cal)."""
    import pandas as pd
    import scan_core as SC
    rec = model()
    if rec is None:
        return [], "модель сканера не подключена: проверка №24 не пройдена или ещё не запускалась"
    ix = daily("IMOEX", index=True)
    ixs = pd.Series(ix.c.to_numpy(float), index=ix.d)
    out = []
    from concurrent.futures import ThreadPoolExecutor

    def one(t):
        try:
            df = daily(t)
            if len(df) < 270:
                return []
            B = SC.base_arrays(df, ixs)
            i = len(df) - 1
            if not (B["A"][i] > 0) or not (B["val_med"][i] >= 1e7) or not np.isfinite(B["d200"][i]):
                return []
            res = []
            for side in (1, -1):
                pl = SC.plan(B, i, side)
                x = np.asarray([SC.row(B, i, side, pl["risk"])], dtype=np.float32)
                if rec.get("type") == "rule":   # №24б: только по тренду (цена и наклон SMA50 в сторону сделки), ранжирование — один признак
                    if not (x[0, 1] > 0 and x[0, 2] > 0):
                        continue
                    if rec.get("rank_idx") is not None:
                        p = float(x[0, rec["rank_idx"]])
                    elif rec.get("model") is not None:
                        p = float(rec["model"].predict(x)[0])
                    else:   # случайный, но один и тот же для бумаги и дня
                        import zlib
                        p = (zlib.crc32(f"{t}{side}{df.d.iloc[i].date()}".encode()) % 10007) / 10007
                else:
                    p = float(rec["model"].predict(x)[0])
                if np.isfinite(p) and p >= rec["thr"]:
                    res.append(dict(t=t, side=side, p=p, day=str(df.d.iloc[i].date()), cal=calib(rec, p), **pl))
            return res
        except Exception as e:  # noqa: BLE001
            log(t, e)
            return []
    with ThreadPoolExecutor(4) as ex:
        for r in ex.map(one, tickers or universe()):
            out += r
    out.sort(key=lambda r: -r["p"])
    _M["n_all"] = len(out)
    return out[:int(rec.get("k") or 3)], ""



def _exit_txt(x):
    """Аудит, строка 41: срок — торговые дни бумаги (праздники не считаются), поэтому дату выхода не обещаем: «по закрытию N-го торгового дня»."""
    n = int(x.get("hold") or {"S1": 5, "F2": 10, "F4": 20}.get(x.get("strat", "S1"), 5))
    return f"выход по закрытию {n}-го торгового дня после входа"

def _fmt(p):
    return f"{p:,.6g}".replace(",", " ").replace(".", ",")


def _wkd_px(tickers):
    """Последние цены торгов выходного дня: {тикер: (цена, изменение к предыдущему закрытию)}."""
    out = {}
    try:
        from common import iss, table
        js = iss("engines/stock/markets/shares/boards/TQBR/securities.json",
                 **{"iss.only": "marketdata", "marketdata.columns": "SECID,LAST,LASTTOPREVPRICE,SYSTIME", "securities": ",".join(tickers)})
        today = time.strftime("%Y-%m-%d", msk())
        for r in table(js, "marketdata"):
            if r.get("LAST") and str(r.get("SYSTIME") or "").startswith(today):
                out[r["SECID"]] = (float(r["LAST"]), float(r.get("LASTTOPREVPRICE") or 0) / 100)
    except Exception as e:  # noqa: BLE001
        log("цены выходного дня:", e)
    return out


def card(c, rec, PW):
    side = "ЛОНГ 🟢" if c["side"] > 0 else "ШОРТ 🔴"
    cal = c.get("cal") or {}
    risk_pct = c["risk"] / c["entry"] * 100
    L = [f"<b>{html.escape(PW.tlabel(c['t']))} — {side}</b>",
         f"Вход: ~{_fmt(c['entry'])} (закрытие {c['day']}) · стоп <b>{_fmt(c['stop'])}</b> ({'за уровнем' if c['level'] else '2,5 ATR'}, "
         f"риск {risk_pct:.1f}%)".replace(f"{risk_pct:.1f}%", f"{risk_pct:.1f}%".replace(".", ",")),
         f"Цель <b>{_fmt(c['target'])}</b> (5R) одним тейком, срок до 60 торговых дней",
         (("Отбор: сделка по тренду (цена и наклон 50-дневной средней в сторону сделки); "
           if rec.get("rank_idx") is None and rec.get("model") is None else f"Отбор: по тренду, лучшие по признаку «{rec.get('rank')}»; ")
          if rec.get("type") == "rule" else f"Оценка модели {c['p']:+.2f}R; ")
         + (f"у таких сделок вне выборки: в среднем {cal.get('R', float('nan')):+.2f}R на сделку"
            + (f", цель {cal['p_tgt']:.0%}, стоп {cal['p_stop']:.0%}, остальное — выход по сроку" if "p_tgt" in cal else
               "; большинство сделок закрывается стопом или по сроку, плюс дают редкие далёкие цели")).replace(".", ","),
         f"Размер позиции: чтобы стоп стоил 1% счёта — ≈ {min(100, 100 / risk_pct):.0f}% счёта"]
    return "\n".join(L)


def evening(PW, force=False):
    t = msk()
    day = time.strftime("%Y-%m-%d", t)
    if not force and ((t.tm_wday >= 5 and not WEEKEND) or time.strftime("%H:%M", t) < SCAN_AT or PW.S.get("scan_day") == day):
        return
    if not PW.ADMINS:
        return
    if not force:
        PW.S["scan_day"] = day
        PW.save()
    admin = sorted(PW.ADMINS)[0]
    if SCAN_MODE != "trend":       # вечерний прогноз по действующим стратегиям (сборная + v3) вместо прежнего трендового сканера
        PW.say(admin, forecast_text(PW))
        return
    if not guard(PW, admin):
        PW.say(admin, f"🔎 Вечерний сканер за {day} не запускался: действует аварийная остановка ({html.escape(PW.S['ks'].get('dd_why') or PW.S['ks'].get('why') or '')}).")
        return
    try:
        cands, why = scan()
        rec = model()
        if why:
            if force or not PW.S.get("scan_warned"):
                PW.say(admin, f"🔎 Вечерний сканер: {why}. Внутридневные сигналы S1/F4/F2 приходят как обычно.")
                PW.S["scan_warned"] = True
            return
        lt = rec.get("late") or {}
        n_all = _M.get("n_all", len(cands))
        crit = (("сделки по тренду, до 3 случайных из всех трендовых сигналов (выбор «лучших» на истории не давал преимущества)"
                 if rec.get("rank_idx") is None and rec.get("model") is None else f"сделки по тренду, {rec.get('k')} лучших по признаку «{rec.get('rank')}»")
                if rec.get("type") == "rule"
                else f"бумаги с оценкой не ниже порога ({str(round(rec['thr'], 2)).replace('.', ',')}R)")
        head = (f"🔎 <b>Сканер на закрытии {day}</b>: {crit}.\n"
                f"<i>Отбор на проверке 2020–2026 вне выборки: {lt.get('R', 0):+.2f}R на сделку, ~{lt.get('per_year', 0):.0f} сделок в год, "
                f"прибыльных {lt.get('win', 0):.0%}, лет в плюсе {lt.get('pos', 0)} из {len(lt.get('years') or {})}"
                + (f"; 2014–2019 {lt['early']:+.2f}R, лет в плюсе {lt['early_pos']}".replace(".", ",") if lt.get("early") is not None else "")
                + (f". Сигналов по тренду сегодня {n_all}, показаны {len(cands)}" if rec.get("type") == "rule" else "") + ". "
                "Цена закрытия считается по основной сессии — к утру уровни стоит сверить.</i>")
        if not cands:
            PW.say(admin, head + "\n\nСегодня ни одна бумага не прошла порог — сделок нет.\n\n<i>Не является индивидуальной инвестиционной рекомендацией.</i>")
            return
        wk = _wkd_px([c["t"] for c in cands]) if t.tm_wday >= 5 else {}
        if t.tm_wday >= 5:
            head += ("\n🗓 <b>Выходные</b>: уровни — по закрытию основной сессии пятницы; цены торгов выходного дня показаны справочно, "
                     "вход — по правилам в понедельник (после проверки, что цена не ушла за стоп).")
        PW.say(admin, head)
        S = PW.S.setdefault("scan", {})
        for c in cands:
            key = f"{c['t']}{'L' if c['side'] > 0 else 'S'}{day.replace('-', '')}"
            S[key] = c
            wl = ""
            if c["t"] in wk:
                lp, ch = wk[c["t"]]
                beyond = (c["side"] > 0 and lp <= c["stop"]) or (c["side"] < 0 and lp >= c["stop"])
                wl = f"\n🗓 Торги выходного дня: {_fmt(lp)} ({ch:+.1%} к пятнице)" + (" — цена уже за стопом, сделку не открывать" if beyond else "")
            PW.say(admin, card(c, rec, PW) + wl + "\n\n<i>Не является индивидуальной инвестиционной рекомендацией.</i>",
                   reply_markup={"inline_keyboard": [[{"text": "📝 Оформить идею", "callback_data": f"scn:{key}"}]]})
        for k in sorted(S)[:-60]:
            S.pop(k, None)
        PW.save()
        log("вечерний сканер:", len(cands), "кандидатов")
    except Exception as e:  # noqa: BLE001
        log("вечерний сканер:", e)
        try:
            PW.say(admin, f"⚠️ Вечерний сканер не отработал: {html.escape(str(e))[:200]}")
        except Exception:  # noqa: BLE001
            pass


def _emergency(t, side):
    """Аварийный стоп (за уровнем / 2,5 ATR) по дневным свечам для внутридневного сигнала."""
    try:
        import scan_core as SC
        df = daily(t, 400)
        B = SC.base_arrays(df)
        i = len(df) - 1
        return SC.plan(B, i, side)
    except Exception as e:  # noqa: BLE001
        log("аварийный стоп", t, e)
        return None


def _w(strat):
    """Доля капитала на сделку текстом: 5%, 2,5%."""
    return f"{WEIGHT.get(strat, 0.1) * 100:.1f}".rstrip("0").rstrip(".").replace(".", ",") + "%"


def _live(x):
    """Сделка сборной стратегии: S1 — все, F2/F4 — только «верхние 30%» модель-фильтра."""
    return x.get("strat", "S1") == "S1" or bool(x.get("top"))


def book(st, reserve_day=None):
    """Открытые позиции сборной стратегии в лимите и загрузка счёта (S1/F4 — 5% капитала, F2 — 2,5%).
    reserve_day — добавить к загрузке выставленные сегодня лимиты S1 в лимите (место под них зарезервировано)."""
    inlim = _M.get("inlim") or {}
    op = [x for x in st.get("trades") or [] if x.get("entry") and not x.get("exit") and _live(x) and _in(x, inlim)]
    load = sum(WEIGHT.get(x.get("strat", "S1"), 0.1) for x in op)
    if reserve_day:
        load += sum(WEIGHT["S1"] for o in st.get("orders") or [] if o.get("day") == reserve_day and inlim.get(_trade_key(o)) is True)
    load += _v3_load()     # вторая стратегия (v3) — в общем потолке загрузки
    return op, load


def _held(st, day, exclude=None):
    """Бумаги, по которым уже есть позиция или зарезервированный лимит: сборная в лимите (открытые + сегодняшние лимиты S1) и v3 → {тикер: что}."""
    inlim = _M.get("inlim") or {}
    out = {}
    for x in st.get("trades") or []:
        if x.get("entry") and not x.get("exit") and _live(x) and _in(x, inlim) and _trade_key(x) != exclude:
            out.setdefault(x["t"], f"{x.get('strat', 'S1')} с {x.get('day')}")
    for o in st.get("orders") or []:
        k = _trade_key(o)
        if o.get("day") == day and inlim.get(k) is True and k != exclude:
            out.setdefault(o["t"], f"лимит S1 от {o.get('day')}")
    for o in (_v3() or {}).get("open") or []:
        out.setdefault(o["t"], f"v3 с {o.get('d0')}")
    return out


def _load_line(st):
    op, load = book(st)
    js = _v3()
    v3n, v3l = len((js or {}).get("open") or []), _v3_load(js)
    s = (f"Открыто позиций в лимите: {len(op)}" + (f" + v3: {v3n}" if v3n else "") + f", загрузка счёта {load:.0%} из {LOAD_CAP:.0%}"
         + (f", из них v3 {v3l:.0%}" if v3l else "")).replace(".", ",")
    if load > LOAD_CAP + 1e-9:
        s += " ⚠️ выше потолка из-за позиций, открытых до его введения — новые сигналы временно не принимаются"
    return s


def _trade_key(x):
    # после смены тикера (paper_anom: t_old) ключ сделки прежний — решения «в лимите», убранные сделки и размеры не теряются
    return f"{x.get('strat', 'S1')}:{x.get('t_old') or x['t']}:{x['day']}"


def _in(x, inlim=None):
    """Сделка в лимите: решение сохранено при сигнале; сделки до введения потолка (раньше inlim_since) считаются в лимите."""
    inlim = _M.get("inlim") or {} if inlim is None else inlim
    k = _trade_key(x)
    if k in inlim:
        return bool(inlim[k])
    return (x.get("day") or "") < (_M.get("inlim_since") or "9999")


def _signals(PW, st, day, admin, allowed):
    """Новые сигналы сборной стратегии за сегодня → администратору (каждый — один раз, без ограничения числа)."""
    seen = PW.S.setdefault("intra_seen", {})
    items = [x for x in (st.get("orders") or []) + (st.get("trades") or []) if x.get("day") == day]
    for x in items:
        strat = x.get("strat", "S1")
        key = f"{strat}:{x['t']}:{day}"
        if key in seen:
            continue
        if strat in ("F2", "F4") and not x.get("top"):
            seen[key] = time.time()
            continue
        if strat == "S1" and x.get("limit") is None:
            continue
        seen[key] = time.time()
        inlim = PW.S.setdefault("inlim", {})
        _M["inlim"] = inlim
        _M["inlim_since"] = PW.S.setdefault("inlim_since", day)
        _, load_now = book(st, reserve_day=day)
        fits = load_now + WEIGHT.get(strat, 0.1) <= LOAD_CAP + 1e-9
        held = _held(st, day, exclude=key)
        dup = held.get(x["t"])
        why_out = f"потолок загрузки счёта {LOAD_CAP:.0%} достигнут (сейчас {load_now:.0%})"
        why_code = "ok" if fits else "cap"            # аудит, строка 47: код причины «вне лимита» хранится рядом с inlim
        if load_now > LOAD_CAP + 1e-9:
            why_out = (f"загрузка счёта {load_now:.0%} — выше потолка {LOAD_CAP:.0%} из-за позиций, открытых до его введения; "
                       "новые сигналы временно не принимаются")
        if strat == "F2" and fits:
            op_now, _ = book(st)
            n_f2 = sum(1 for z in op_now if z.get("strat") == "F2")
            if load_now + WEIGHT["F2"] > F2_LOAD_MAX + 1e-9:
                why_code = "f2_load"
                fits, why_out = False, f"F2 берётся только при загрузке до {F2_LOAD_MAX:.0%} (сейчас {load_now:.0%}) — место оставлено для S1 и F4"
            elif n_f2 >= F2_MAX_OPEN:
                why_code = "f2_open"
                fits, why_out = False, f"уже открыто {n_f2} сделок F2 (максимум {F2_MAX_OPEN}) — место оставлено для S1 и F4"
        if dup and fits:     # аудит B1-1: правило «по бумаге уже есть позиция в любой стратегии — сигнал не берётся»
            why_code = "dup"
            fits, why_out = False, (f"по этой бумаге уже есть позиция ({dup}) — по правилам одна позиция на бумагу, "
                                    "без докупки и усреднения")
        if x.get("wkd") and not WEEKEND_LIVE and fits:
            why_code = "wkd"
            fits, why_out = False, ("торги выходного дня — по правилам только наблюдение: на истории стратегия проверялась на будних сессиях, "
                                    "ликвидность в выходные ниже (WEEKEND_LIVE=1 — брать в учёт)")
        g = event_guard(x["t"])
        if g["block"] and fits:
            why_code = "guard"
            fits, why_out = False, ("событийная защита — по бумаге за последние " + f"{EVENT_DAYS:g} дн. новость о событии, при котором падение "
                                    "не «паника», а переоценка (делистинг, остановка торгов, санкции, изъятие, банкротство); такие сигналы стратегия не берёт")
        inlim[key] = bool(fits and allowed)
        PW.S.setdefault("inlim_why", {})[key] = why_code if allowed or not fits else "stop"
        em = _emergency(x["t"], 1)
        mv = float(x.get("move") or 0)
        if strat == "S1":
            lim = float(x["limit"])
            body = (f"Лимит на покупку: <b>{_fmt(lim)}</b> (откат 50% хода, до конца дня) · тейк <b>{_fmt(lim * (1 + 0.25 * mv))}</b> "
                    f"(+25% хода, {0.25 * mv:+.1%}) · выход не позже 5-го торгового дня после исполнения (по закрытию)")
            entry = lim
            tp = lim * (1 + 0.25 * mv)
        else:
            entry = float(x.get("entry") or x.get("p0"))
            tp = x.get("tp")
            body = (f"Покупка сразу: ~<b>{_fmt(entry)}</b> · " + (f"тейк <b>{_fmt(float(tp))}</b> (+200% хода, {float(tp) / entry - 1:+.1%}) · " if tp else "без тейка · ")
                    + _exit_txt(x) + (f" · оценка модели {float(x.get('score') or 0):+.1%}" if x.get("score") is not None else ""))
        em_stop = entry - em["risk"] if em else None   # расстояние за уровнем / 2,5 ATR — от цены входа сигнала
        stop = (f"\nАварийный стоп (в проверках стратегии стоп не ставился — он снижал результат): {_fmt(em_stop)} "
                f"({'за уровнем' if em['level'] else '2,5 ATR'}, риск {em['risk'] / entry:.1%})" if em else "")
        size = (f"\nРазмер позиции: {_w(strat)} текущего капитала (по закрытым сделкам) ≈ "
                f"{abs(WEIGHT.get(strat, 0.1) * _cap(PW) * (1 + float(_M.get('realized') or 0))):,.0f} ₽".replace(",", " "))
        if strat == "F4":
            size += _f4_tag(PW, key)
        half = (" (половинный риск: на 2023–2026 F2 держится на редких крупных сделках, тест перестановкой p = 0,09)") if strat == "F2" else ""
        halt = ("" if allowed else "\n🛑 Сейчас действует аварийная остановка — по правилу предохранителя вход пропускается, "
                                   "сделка в учёт сборной стратегии не идёт (/risk, /resume).")
        if allowed and not fits:
            halt += f"\n⚠️ <b>Сигнал вне лимита</b>: {why_out} — только для наблюдения, в учёт сборной стратегии не идёт."
        txt = (f"{'⚡' if inlim[key] else '▫️'} <b>Сигнал{'' if inlim[key] else ' вне лимита'} · {strat} · {html.escape(PW.tlabel(x['t']))}</b> "
               f"({float(x.get('exc') or 0):+.1%} к индексу, {x.get('sig_at', '')[11:16]})\n"
               + ("🗓 <b>Торги выходного дня</b> (ход к закрытию пятницы)\n" if x.get("wkd") else "")
               + f"{INTRA.get(strat, '')}\n\n{body}{stop}{size}{half}\n"
               + (_guard_text(g) + "\n" if g["hits"] else "") + g["bg"] + "\n"
               f"{_load_line(st)}{halt}\n\n<i>Не является индивидуальной инвестиционной рекомендацией.</i>")
        try:
            c = dict(t=x["t"], side=1, entry=float(entry), stop=float(em_stop) if em else None, target=float(tp) if tp else None, strat=strat)
            sk = f"{x['t']}{strat}{day.replace('-', '')}"
            PW.S.setdefault("scan", {})[sk] = c
            mk = {"inline_keyboard": [[{"text": "📝 Оформить идею", "callback_data": f"scn:{sk}"}]]} if c["stop"] and c["target"] else None
            PW.say(admin, txt, **({"reply_markup": mk} if mk else {}))
        except Exception as e:  # noqa: BLE001
            log("сигнал не отправлен:", e)
    for k in [k for k, v in seen.items() if time.time() - v > 5 * 86400]:
        seen.pop(k, None)


# ---------------- макрорежим для F4 (проверки №37–38; пока только пометка — paper-тест, размер не меняется) ----------------
# №37: F4 (выкуп паники) заметно сильнее, когда рубль ослаб > 3% за 20 торговых дней или ключевая ставка выросла за 90 дней;
# вне этих режимов F4 в среднем около нуля. Подтверждено на 5-мин 2020–26 и дневных 2014–26, но на 5-мин мало сделок (20–38) →
# сигналы только помечаются, итоги по режимам копятся в PW.S["f4_regime"] для решения после paper-теста.
F4_USD_THR = float(os.environ.get("F4_USD_THR", "0.03"))
F4_RATE_THR = float(os.environ.get("F4_RATE_THR", "0.25"))
MACRO_STALE_DAYS = int(os.environ.get("MACRO_STALE_DAYS", "4"))   # курс: сколько дней можно опираться на сохранённую копию ЦБ
RATE_STALE_DAYS = int(os.environ.get("RATE_STALE_DAYS", "30"))    # ставка: меняется только на заседаниях ЦБ
# Определения (те же, что в проверках №37–38):
#  • курс — официальный курс доллара ЦБ (XML_dynamic, R01235) по дате, на которую ЦБ его установил: берётся курс с самой поздней
#    датой строго раньше сегодняшней (то есть действовавший вчера или в последний день до выходных; курс на сегодня и на завтра,
#    уже опубликованный ЦБ, не используется — так в любой день недели правило одно), против курса с самой поздней датой раньше
#    «сегодня − 28 календарных дней» (≈ 20 торговых); рубль ослаб — рост курса больше F4_USD_THR;
#  • ставка — ключевая ставка ЦБ (cbr.ru/hd_base/KeyRate), действовавшая на вчера, против действовавшей 90 календарных дней назад;
#    росла — разница больше F4_RATE_THR п.п. (0,25 — минимальный шаг ЦБ; условие строгое, поэтому одно повышение на 0,25 не
#    считается — так было и в проверках №37–38; другие пороги не проверялись);
#  • двойной стресс — оба условия; стресс — ровно одно; спокойный — ни одного; неизвестен — данных ЦБ нет (не «спокойный»).


def _cbr(url):
    import urllib.request
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (moex-newsbot)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def _macro_part(name, fetch, max_age):
    """Ряд ЦБ: свежая загрузка или сохранённая копия в состоянии бота (paywall.json переживает перезапуск) не старше max_age дней."""
    import datetime as _dt
    store = _M.get("PW_S")
    td = _dt.date.today()
    try:
        ser = fetch(td)
        if not ser:
            raise ValueError("пустой ответ")
        if store is not None:
            store[name] = {"on": str(td), "ser": [[str(d), v] for d, v in ser]}
        return ser, None          # свежие данные
    except Exception as e:  # noqa: BLE001
        log(f"{name}: ЦБ недоступен:", e)
        c = (store or {}).get(name)
        if c:
            age = (td - _dt.date.fromisoformat(c["on"])).days
            if age <= max_age:
                return [(_dt.date.fromisoformat(d), v) for d, v in c["ser"]], age
        return None, -1


def macro_regime():
    """Курс доллара ЦБ за 20 торговых дней и ключевая ставка за 90 дней (на вчера), кэш 6 ч.
    Курс и ставка хранятся отдельно: при сбое ЦБ курс берётся из копии не старше MACRO_STALE_DAYS дней, ставка — не старше
    RATE_STALE_DAYS (она меняется только на заседаниях ЦБ). Нет любой из двух частей — режим «неизвестен»."""
    m = _M.get("macro")
    if m and time.time() - m["ts"] < 6 * 3600:
        return m
    import datetime as _dt
    import re as _re
    td = _dt.date.today()

    def f_usd(day):
        x = _cbr("https://www.cbr.ru/scripts/XML_dynamic.asp?date_req1=" + (day - _dt.timedelta(days=80)).strftime("%d/%m/%Y")
                 + "&date_req2=" + day.strftime("%d/%m/%Y") + "&VAL_NM_RQ=R01235")
        ser = sorted((_dt.datetime.strptime(d, "%d.%m.%Y").date(), float(v.replace(",", ".")))
                     for d, v in _re.findall(r'Date="(\d\d\.\d\d\.\d{4})"[^>]*>.*?<Value>([\d,]+)</Value>', x, _re.S))
        if len(ser) < 20:
            raise ValueError(f"мало дней курса: {len(ser)}")
        return ser

    def f_rate(day):
        h = _cbr("https://www.cbr.ru/hd_base/KeyRate/?UniDbQuery.Posted=True&UniDbQuery.From=" + (day - _dt.timedelta(days=200)).strftime("%d.%m.%Y")
                 + "&UniDbQuery.To=" + day.strftime("%d.%m.%Y"))
        ser = sorted((_dt.datetime.strptime(d, "%d.%m.%Y").date(), float(v.replace(",", ".")))
                     for d, v in _re.findall(r"<td>(\d\d\.\d\d\.\d{4})</td>\s*<td>([\d,]+)</td>", h))
        if len(ser) < 50:
            raise ValueError(f"мало дней ставки: {len(ser)}")
        return [z for i, z in enumerate(ser) if i == 0 or z[1] != ser[i - 1][1]] + ser[-1:]   # только точки изменения + последняя

    def asof(ser, d):
        v = [b for a, b in ser if a < d]
        return v[-1] if v else None
    m = dict(ts=time.time())
    usd, u_age = _macro_part("macro_usd", f_usd, MACRO_STALE_DAYS)
    kr, r_age = _macro_part("macro_rate", f_rate, RATE_STALE_DAYS)
    if usd:
        u1, u0 = asof(usd, td), asof(usd, td - _dt.timedelta(days=28))
        if u1 and u0:
            m.update(usd=u1, usd20=u1 / u0 - 1, usd_age=u_age, usd_on=str(max(a for a, _ in usd if a < td)))
            m["rub"] = m["usd20"] > F4_USD_THR
    if kr:
        r1, r0 = asof(kr, td), asof(kr, td - _dt.timedelta(days=90))
        if r1 is not None and r0 is not None:
            m.update(rate=r1, rate90=r1 - r0, rate_age=r_age)
            m["hike"] = m["rate90"] > F4_RATE_THR
    if "rub" in m and "hike" in m:
        m["stress"] = m["rub"] or m["hike"]
    if not usd or not kr:
        m["ts"] = time.time() - 5 * 3600   # повтор через час
    _M["macro"] = m
    return m


def macro_line(m=None):
    m = m or macro_regime()
    parts = []
    if "usd20" in m:
        parts.append(f"доллар ЦБ {m['usd']:.2f} ₽ (курс на {m['usd_on'][8:10]}.{m['usd_on'][5:7]}), за 20 торговых дней {m['usd20']:+.1%} "
                     f"(порог ослабления рубля +{F4_USD_THR:.0%}) {'✅' if m['rub'] else '—'}"
                     + (f" — сохранённая копия ({m['usd_age']} дн.), ЦБ не отвечает" if m.get("usd_age") is not None else ""))
    else:
        parts.append("курс ЦБ: нет данных")
    if "rate90" in m:
        parts.append(f"ключевая {m['rate']:g}%, за 90 дней {m['rate90']:+.2f} п.п. {'✅ росла' if m['hike'] else '— не росла'}"
                     + (f" — сохранённая копия ({m['rate_age']} дн.), ЦБ не отвечает" if m.get("rate_age") is not None else ""))
    else:
        parts.append("ставка ЦБ: нет данных")
    if "stress" not in m:
        st = "<b>неизвестен</b> (не «спокойный»; сигналы F4 помечаются «неизвестен» и в сравнение режимов не идут)"
    elif m["rub"] and m["hike"]:
        st = "<b>двойной стресс</b> (рубль и ставка; на дневной истории 2020–26 F4 в среднем +8,7% на сделку против +2,6% у всех)"
    elif m["stress"]:
        st = "<b>стресс</b> (одно из условий; на дневной истории 2020–26 F4 «рубль ИЛИ ставка» +5,6% против +2,6% у всех)"
    else:
        st = "<b>спокойный</b> (на истории F4 вне стресса в среднем около нуля или в минусе)"
    return ("🌡 Макрорежим: " + "; ".join(parts) + f" → {st}. "
            "Пока только пометка (paper-тест, проверки №37–38: на 5-мин 2023–26 эффект не отличим от случайного), размер F4 не меняется.")


def _f4_tag(PW, key):
    m = macro_regime()
    if "stress" not in m:
        PW.S.setdefault("f4_regime", {})[key] = dict(unknown=True)
        return "\n" + macro_line(m)
    PW.S.setdefault("f4_regime", {})[key] = dict(rub=bool(m["rub"]), hike=bool(m["hike"]), usd20=round(m["usd20"], 4), rate90=round(m["rate90"], 2),
                                                 usd_age=m.get("usd_age"), rate_age=m.get("rate_age"))
    return "\n" + macro_line(m)


def f4_regime_stats(PW, st):
    """Итоги закрытых F4 с пометкой режима: стресс / спокойный."""
    reg = PW.S.get("f4_regime") or {}
    res = {"двойной стресс": [], "стресс": [], "спокойный": [], "неизвестен": []}
    for x in st.get("trades") or []:
        if x.get("strat") != "F4" or x.get("ret") is None or x.get("exit") is None:
            continue
        r = reg.get(f"F4:{x['t']}:{x.get('day')}")
        if r:
            res["неизвестен" if r.get("unknown") else "двойной стресс" if (r["rub"] and r["hike"]) else "стресс" if (r["rub"] or r["hike"]) else "спокойный"].append(float(x["ret"]))
    return res


# ---------------- событийная защита и новостной фон по бумаге ----------------
# Стратегии покупают аномальные движения; падение из-за делистинга, остановки торгов, санкций или национализации — не «паника»,
# которую выкупают (пример 24.11.2026: обсуждение делистинга ЛСР → падение → сигнал на покупку). Такие события за последние
# EVENT_DAYS дней (кластеры новостного бота newsbot.json: тикер, тип, число источников, текст) переводят сигнал во «вне лимита».
# Это защита от редкого крупного ущерба, а не фильтр по «фону»: обычные новости (отчётность, дивиденды, суды) только показываются.
EVENT_GUARD = os.environ.get("EVENT_GUARD", "1") != "0"
EVENT_DAYS = float(os.environ.get("EVENT_DAYS", "3"))
import re as _re_ev   # noqa: E402
EV_BLOCK = [
    ("делистинг", _re_ev.compile(r"делистинг|исключ\w*[^.]{0,40}(из|с) (котировальн|списк\w* ценн|торгов)|прекращ\w*[^.]{0,30}торг|"
                                r"уход\w* с бирж|добровольн\w* делист|выкуп\w*[^.]{0,30}(у миноритари|акций у акционер)|принудительн\w* выкуп", _re_ev.I)),
    ("остановка торгов", _re_ev.compile(r"приостанов\w*[^.]{0,30}торг|торг\w*[^.]{0,30}приостановлен|остановк\w* торгов|"
                                        r"(дискретн\w* аукцион)", _re_ev.I)),
    ("санкции против компании", _re_ev.compile(r"\bsdn\b|\bofac\b|(вв[её]л|введен|включ\w*|внес\w*|попал\w*)[^.]{0,40}(санкц|sdn)", _re_ev.I)),
    ("национализация / изъятие", _re_ev.compile(r"национализ|изъяти\w*|в доход государства|временн\w* управлени|обращ\w* в доход", _re_ev.I)),
    ("банкротство", _re_ev.compile(r"банкрот|дефолт|техническ\w* дефолт|реструктуризац\w* долг", _re_ev.I)),
]
EV_TY_RU = {"div_rec": "дивиденды", "div_cut": "отказ от дивидендов", "buyback": "обратный выкуп", "spo": "допэмиссия", "results_up": "рост прибыли",
            "results_down": "снижение прибыли", "guidance_up": "прогноз повышен", "guidance_down": "прогноз понижен", "analyst_up": "аналитики повысили",
            "analyst_down": "аналитики понизили", "sanctions": "санкции", "legal": "суды/обыски/штрафы", "tax": "налоги", "mna": "сделка M&A",
            "delist_redom": "делистинг/редомициляция", "management": "смена руководства", "production_up": "рост добычи/продаж",
            "production_down": "снижение добычи/продаж", "tone+": "позитив", "tone-": "негатив"}


NEWS_STALE_H = float(os.environ.get("NEWS_STALE_H", "6"))   # аудит, строка 43: новостной бот обновляет состояние каждые несколько минут


def news_age():
    """Возраст состояния новостного бота (newsbot.json) в часах; None — файла нет."""
    base = os.environ.get("NEWS_STATE") or os.environ.get("STATE_DIR") or os.path.join(HERE, "..", "state")
    try:
        return (time.time() - os.path.getmtime(os.path.join(base, "newsbot.json"))) / 3600
    except OSError:
        return None


def _news_clusters(t, days=EVENT_DAYS):
    base = os.environ.get("NEWS_STATE") or os.environ.get("STATE_DIR") or os.path.join(HERE, "..", "state")
    try:
        S = json.load(open(os.path.join(base, "newsbot.json"), encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None   # нет состояния новостного бота — «нет данных», а не «новостей нет»
    now = time.time()
    out = []
    for c in (S.get("cl") or {}).values():
        ts = c.get("ts") or 0
        ts = ts / 1000 if ts > 1e11 else ts
        if now - ts > days * 86400:
            continue
        tk, ty = ((c.get("key") or "|") + "|").split("|")[:2]
        if tk != t and t not in (c.get("tks") or []):
            continue
        txt = " ".join([(c.get("first") or {}).get("tx") or ""] + [v.get("tx") or "" for v in (c.get("srcs") or {}).values()])
        out.append(dict(ty=ty, ts=ts, n=max(1, len(c.get("srcs") or {})), official=bool(c.get("official")), rumor=bool(c.get("rumorOnly")),
                        tx=txt, link=(c.get("first") or {}).get("link")))
    out.sort(key=lambda z: -z["ts"])
    return out


def event_guard(t):
    """→ dict(block, hits[(что, кластер)], bg — строка новостного фона, known — есть ли данные новостного бота)."""
    cl = _news_clusters(t)
    if cl is None:
        return dict(block=False, hits=[], known=False, stale=True,
                    bg="📰 Новостной фон: нет данных новостного бота (это не «новостей нет»); событийная защита не проверена.")
    age = news_age()
    stale = age is not None and age > NEWS_STALE_H
    asof = time.strftime("%d.%m %H:%M", time.gmtime(time.time() - (age or 0) * 3600 + MSK))
    hits = []
    for c in cl:
        for nm, rx in EV_BLOCK:
            if rx.search(c["tx"]) or (nm == "делистинг" and c["ty"] == "delist_redom" and not _re_ev.search(r"редомицил|переезд|конвертац", c["tx"], _re_ev.I)):
                hits.append((nm, c))
                break
    if not cl:
        bg = f"📰 Новостной фон за {EVENT_DAYS:g} дн.: новостей по бумаге нет."
    else:
        tys = {}
        for c in cl:
            tys[EV_TY_RU.get(c["ty"], c["ty"] or "прочее")] = tys.get(EV_TY_RU.get(c["ty"], c["ty"] or "прочее"), 0) + 1
        conf = sum(1 for c in cl if c["n"] >= 2 or c["official"])
        bg = (f"📰 Новостной фон за {EVENT_DAYS:g} дн.: {len(cl)} сюжет(ов) — " + ", ".join(f"{k} {v}" for k, v in sorted(tys.items(), key=lambda z: -z[1])[:4])
              + f"; подтверждено ≥2 источниками или официально: {conf}. Справочно — на вход не влияет.")
    bg += (f" ⚠️ Данные новостного бота от {asof} — устарели, событийная защита проверена не полностью." if stale else f" (данные на {asof})")
    return dict(block=bool(hits) and EVENT_GUARD, hits=hits, known=not stale, stale=stale, bg=bg)


def _guard_text(g):
    out = []
    for nm, c in g["hits"][:2]:
        when = time.strftime("%d.%m %H:%M", time.gmtime(c["ts"] + MSK))
        conf = ("официально" if c["official"] else f"источников: {c['n']}") + (", не подтверждено" if c["rumor"] and c["n"] < 2 and not c["official"] else "")
        snip = html.escape(_re_ev.sub(r"\s+", " ", c["tx"])[:160])
        out.append(f"⛔ <b>{nm}</b> ({when}, {conf}): «{snip}…»" + (f" <a href=\"{html.escape(c['link'])}\">источник</a>" if c.get("link") else ""))
    return "\n".join(out)


def _stop_of(PW, x):
    c = (PW.S.get("scan") or {}).get(f"{x['t']}{x.get('strat', 'S1')}{x['day'].replace('-', '')}") or {}
    return c.get("stop")


def _lifecycle(PW, st, admin):
    """Исполнение лимита S1, неисполненные лимиты и закрытия сделок (тейк / срок) → администратору, каждое событие один раз."""
    life = PW.S.setdefault("life_seen", {})
    first = not PW.S.get("life_init")
    lo = time.strftime("%Y-%m-%d", time.gmtime(time.time() + MSK - 45 * 86400))
    for x in st.get("trades") or []:
        if not _live(x) or (x.get("day") or "") < lo:
            continue
        k = _trade_key(x)
        strat, name = x.get("strat", "S1"), html.escape(PW.tlabel(x["t"]))
        if not _in(x, PW.S.get("inlim") or {}):
            name += " (вне лимита, только наблюдение)"
        ev = []
        if strat == "S1" and x.get("entry"):
            ev.append(("fill", None))
        if strat == "S1" and x.get("status") == "не исполнена" and not x.get("entry"):
            ev.append(("nofill", None))
        if x.get("exit") is not None and x.get("ret") is not None:
            ev.append(("exit", None))
        for e, _ in ev:
            kk = f"{k}:{e}"
            if kk in life:
                continue
            life[kk] = time.time()
            if first:
                continue          # при первом запуске старые события не присылаем
            stp = _stop_of(PW, x)
            if e == "fill" and not stp:
                em = _emergency(x["t"], 1)
                stp = float(x["entry"]) - em["risk"] if em else None
            try:
                if e == "fill":
                    tp = x.get("tp")
                    PW.say(admin, f"✅ <b>Куплено · S1 · {name}</b> — лимит {_fmt(float(x['entry']))} исполнен ({str(x.get('entry_at', ''))[11:16]}"
                                  + (", цена коснулась лимита между снимками — по минимуму бара" if x.get("fill") == "минимум" else "") + ")\n"
                                  f"Тейк <b>{_fmt(float(tp))}</b> ({float(tp) / float(x['entry']) - 1:+.1%}) · "
                                  + (f"аварийный стоп {_fmt(float(stp))} · " if stp else "")
                                  + _exit_txt(x) + f"\nРазмер позиции: {_w('S1')} капитала\n{_load_line(st)}")
                elif e == "nofill":
                    PW.say(admin, f"▫️ S1 · {name}: лимит {_fmt(float(x['limit']))} за {x['day']} не исполнился — сделки нет.")
                else:
                    rs = risk_state(PW, st)
                    w = _sz(x)
                    why = {"тейк": "🎯 тейк", "срок": "⏱ по сроку"}.get(x.get("exit_why"), x.get("exit_why") or "")
                    PW.say(admin, f"🏁 <b>Закрыта · {strat} · {name}</b> — {why}\n"
                                  f"Вход {_fmt(float(x['entry']))} ({str(x.get('entry_at') or x['day'])[:10]}) → выход {_fmt(float(x['exit']))} ({x.get('exit_day')})\n"
                                  f"Результат {float(x['ret']):+.2%} (с издержками), в капитале {w * float(x['ret']):+.2%}"
                                  + (f" · аварийный стоп был {_fmt(float(stp))}" if stp else "")
                                  + f"\nВиртуальный счёт сборной стратегии: итог {rs['eq']:+.1%}, просадка от пика {rs['dd']:.1%}\n{_load_line(st)}")
            except Exception as ex:  # noqa: BLE001
                log("событие сделки не отправлено:", kk, ex)
    PW.S["life_init"] = True
    for k in [k for k, v in life.items() if time.time() - v > 60 * 86400]:
        life.pop(k, None)


MODEL_FILES = ("meta.json", "daily_y.pkl", "intra_y.pkl", "filter_R4.pkl", "filter_R2.pkl")


def models_missing():
    """Аудит P6-1б: каких файлов моделей аномалий нет в ANOM_MODELS (без них прогноз и сигналы S1/F4/F2 не строятся)."""
    base = os.environ.get("ANOM_MODELS") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "anomaly", "models")
    return [f for f in MODEL_FILES if not os.path.exists(os.path.join(base, f))]


def news_check(PW, admin):
    """Аудит, строка 43: одно предупреждение за цикл, если состояния новостного бота нет или оно старше NEWS_STALE_H часов —
    событийная защита без данных молча пропускает всё (тихая деградация)."""
    age = news_age()
    bad = age is None or age > NEWS_STALE_H
    _M["news_stale"] = bad
    if bad and not _M.get("news_warned"):
        _M["news_warned"] = True
        PW.say(admin, "⚠️ <b>Событийная защита без свежих данных</b>: " + ("нет состояния новостного бота (newsbot.json)." if age is None
                      else f"состояние новостного бота обновлялось {age:.0f} ч назад.") + "\nСигналы S1/F4/F2 проверяются на делистинг, остановку "
                      "торгов, санкции и т.п. только по новостям — пока данных нет, защита их не видит. Проверьте запуск «Новостной бот».")
    return bad


def models_check(PW, admin):
    """Одно предупреждение администратору за цикл бота (процесс), если моделей нет; 29.11.2026 бот 17 часов работал без моделей молча."""
    miss = models_missing()
    _M["models_missing"] = miss
    if miss and not _M.get("models_warned"):
        _M["models_warned"] = True
        PW.say(admin, "⚠️ <b>Модели аномалий не найдены</b>: нет " + ", ".join(miss) + ".\n"
                      "Без них прогноз аномалий и сигналы S1/F4/F2 не строятся (виртуальный счёт новых сделок не получит). "
                      "Проверьте последний запуск «Модель аномалий» и кэш anomaly-models (Actions → Caches), при необходимости перезапустите обучение.")
    return miss


def intraday(PW):
    """Сигналы и все события сделок сборной стратегии (S1 + F4/F2 «верхние 30%») → администратору; лимита позиций нет."""
    t = msk()
    hm = time.strftime("%H:%M", t)
    if not PW.ADMINS:
        return
    if time.time() - _M.get("intra_t", 0) < 60:
        return
    _M["intra_t"] = time.time()
    _ctx(PW)
    st = _paper()
    if not st:
        return
    day = time.strftime("%Y-%m-%d", t)
    admin = sorted(PW.ADMINS)[0]
    _M["inlim"] = PW.S.setdefault("inlim", {})
    _M["inlim_since"] = PW.S.setdefault("inlim_since", time.strftime("%Y-%m-%d", msk()))
    allowed = guard(PW, admin)
    try:
        models_check(PW, admin)
        news_check(PW, admin)
    except Exception as e:  # noqa: BLE001
        log("модели:", e)
    if (t.tm_wday < 5 or WEEKEND) and "10:00" <= hm <= "18:50":
        _signals(PW, st, day, admin, allowed)
    _lifecycle(PW, st, admin)
    try:
        _v3_events(PW, admin, st)
    except Exception as e:  # noqa: BLE001
        log("v3:", e)
    PW.save()
    try:
        daily_summary(PW)
    except Exception as e:  # noqa: BLE001
        log("вечерняя сводка:", e)
    try:
        daily_report(PW)
    except Exception as e:  # noqa: BLE001
        log("отчёт за день:", e)


def open_text(PW):
    """/trades — открытые сделки и активные лимиты сборной стратегии со всеми уровнями."""
    _ctx(PW)
    st = _paper() or {}
    _M["inlim"] = PW.S.setdefault("inlim", {})
    _M["inlim_since"] = PW.S.setdefault("inlim_since", time.strftime("%Y-%m-%d", msk()))
    op, load = book(st)
    day = time.strftime("%Y-%m-%d", msk())
    L = [f"📒 <b>Сборная стратегия: открытые сделки в лимите</b> ({len(op)}, загрузка счёта {load:.0%} из {LOAD_CAP:.0%})"]
    for x in sorted(op, key=lambda x: x.get("entry_at") or ""):
        stp = _stop_of(PW, x)
        L.append(f"• {x.get('strat', 'S1')} {html.escape(PW.tlabel(x['t']))}: вход {_fmt(float(x['entry']))} ({str(x.get('entry_at') or x['day'])[:10]})"
                 + (f", тейк {_fmt(float(x['tp']))}" if x.get("tp") else ", без тейка")
                 + (f", аварийный стоп {_fmt(float(stp))}" if stp else "") + ", " + _exit_txt(x)
                 + f", {_w(x.get('strat', 'S1'))} капитала")
    js = _v3()
    if js and js.get("open"):
        L.append(f"\n<b>Вторая стратегия v3</b> (загрузка {_v3_load(js):.0%}):")
        L += [_v3_open_line(PW, z) for z in js["open"]]
    orders = [o for o in st.get("orders") or [] if o.get("day") == day]
    if orders:
        L.append("\nЛимиты S1 на сегодня:")
        for o in orders:
            L.append(f"• {html.escape(PW.tlabel(o['t']))}: лимит {_fmt(float(o['limit']))}, тейк после исполнения +25% хода ({0.25 * float(o['move']):+.1%})")
    if len(L) == 1:
        L.append("Открытых сделок нет.")
    rs = risk_state(PW, st)
    L.append(f"\nВиртуальный счёт: закрыто {rs['n']}, итог {rs['eq']:+.1%}, просадка от пика {rs['dd']:.1%}. "
             "Не является индивидуальной инвестиционной рекомендацией.")
    return "\n".join(L)


def on_cb(PW, uid, key):
    """Кнопка «📝 Оформить идею»: обычный разбор и превью с кнопками публикации."""
    c = (PW.S.get("scan") or {}).get(key)
    if not c or uid not in PW.ADMINS:
        return "Кандидат устарел."
    if not c.get("stop") or not c.get("target"):
        return "Нет стопа или цели — оформите идею вручную."
    sd = "лонг" if c["side"] > 0 else "шорт"
    idea = PW.parse_idea(f"/idea {c['t']} {sd} {c['entry']:.6g} {c['stop']:.6g} {c['target']:.6g} сканер {c.get('strat') or 'дневной'}")
    if isinstance(idea, str):
        return idea[:180]
    PW.say(uid, "⏳ Разбираю кандидата: история бумаги и модель аномалий…")
    PW.judge_async(uid, idea, publish=True)
    return "Готовлю разбор"


def status_text(PW):
    rs = risk_state(PW)
    ks = PW.S.get("ks") or {}
    st = "🛑 остановлены: " + html.escape(rs["why"]) if rs["halted"] else "✅ сигналы идут"
    return (f"<b>Аварийная остановка</b>: {st}\n"
            f"Виртуальный счёт сборной стратегии (S1 и F4 — {WEIGHT['S1']:.0%} на сделку, F2 — {WEIGHT['F2']:.1%}, потолок загрузки {LOAD_CAP:.0%}): "
            f"закрыто {rs['n']}, итог {rs['eq']:+.1%}; открыто {rs.get('open', 0)}, их переоценка {rs.get('mtm', 0):+.1%}; "
            f"с переоценкой {rs.get('eq_m', 0):+.1%}, пик {rs.get('peak_m', 0):+.1%}, просадка {rs['dd']:.1%}; сегодня {rs['day_pnl']:+.1%}; "
            f"убыточных подряд {rs['streak']}.\n"
            f"Пороги: день {KS_DAY:.0%}, серия {KS_STREAK}, просадка {KS_DD:.0%} "
            + ("(после неё — только командой /resume)." if KS_DD_MODE == "halt" else "(сигнал «остановитесь и разберитесь», входы не блокируются).")
            + ("" if not ks.get("dd_halt") else "\nЧтобы возобновить — /resume."))


def resume(PW):
    rs = risk_state(PW)
    ks = PW.S.setdefault("ks", {})
    ks.pop("dd_halt", None)
    ks.pop("dd_why", None)
    ks.pop("dd_alert", None)
    ks.pop("day", None)
    ks["dd_reset_n"] = rs["n"]   # пик для просадки считается с текущего уровня
    ks["peak_mtm"] = rs.get("eq_m", rs["eq"])
    ks["peak_tot"] = rs.get("tot_m", rs.get("eq_m", rs["eq"]))
    PW.save()
    return "▶️ Сигналы возобновлены. Пик для расчёта просадки сброшен на текущий уровень виртуального счёта."


def test_signal(PW, uid=None):
    """/testsignal — проверочные сообщения сборной стратегии в боевом формате: сигналы S1 / F4 / F2, исполнение лимита и закрытие.
    Берутся последние реальные сделки из бумажного счёта (нет — образец по последней цене SBER); состояние бота не меняется."""
    import copy
    import types
    uid = uid or sorted(PW.ADMINS)[0]
    st = copy.deepcopy(_paper() or {"orders": [], "trades": []})
    st.setdefault("orders", [])
    st.setdefault("trades", [])
    day = time.strftime("%Y-%m-%d", msk())
    keep = dict(_M)
    sent = []
    head = "🧪 <b>ТЕСТ — проверка формата, это не новая сделка</b>\n\n"

    def say(u, txt, **kw):
        sent.append(1)
        return PW.say(uid, head + txt)
    sh = types.SimpleNamespace(S=copy.deepcopy(PW.S), tlabel=PW.tlabel, ADMINS=PW.ADMINS, say=say, save=lambda: None)
    sh.S["intra_seen"] = {}
    sh.S.setdefault("inlim", {})
    sh.S.setdefault("inlim_since", day)
    pool = st["orders"] + st["trades"]
    px = None
    try:
        px = float(daily("SBER", 30)["close"].iloc[-1])
    except Exception as e:  # noqa: BLE001
        log("тест: цена SBER", e)
    px = px or 300.0
    last = time.strftime("%Y-%m-%d", time.gmtime(time.time() + MSK + 28 * 86400))
    demo = {"S1": dict(strat="S1", t="SBER", limit=round(px * 0.985, 2), move=0.03, exc=0.03, p0=px),
            "F4": dict(strat="F4", t="SBER", top=True, entry=px, p0=px, tp=round(px * 1.08, 2), last_day=last, score=0.06, exc=-0.04, move=-0.04),
            "F2": dict(strat="F2", t="SBER", top=True, entry=px, p0=px, tp=None, last_day=last, score=0.04, exc=0.04, move=0.04)}
    try:
        for strat in ("S1", "F4", "F2"):
            c = [x for x in pool if x.get("strat", "S1") == strat and ((strat == "S1" and x.get("limit") is not None) or (strat != "S1" and x.get("top")))]
            x = copy.deepcopy(max(c, key=lambda z: z.get("day") or "")) if c else copy.deepcopy(demo[strat])
            x.update(day=day, sig_at=x.get("sig_at") or f"{day}T11:05:00")
            x.pop("exit", None)
            x.pop("ret", None)
            if strat == "S1":
                x.pop("entry", None)
            one = {"orders": [x] if strat == "S1" else [], "trades": st["trades"] + ([x] if strat != "S1" else [])}
            _signals(sh, one, day, uid, True)
        # исполнение лимита S1 и закрытие сделки
        lo = time.strftime("%Y-%m-%d", time.gmtime(time.time() + MSK - 45 * 86400))
        fills = [x for x in st["trades"] if x.get("strat", "S1") == "S1" and x.get("entry") and _live(x)]
        exits = [x for x in st["trades"] if x.get("exit") is not None and x.get("ret") is not None and _live(x)]
        fx = max(fills, key=lambda z: z.get("day") or "") if fills else dict(demo["S1"], entry=demo["S1"]["limit"], entry_at=f"{day}T12:40:00",
                                                                              tp=round(demo["S1"]["limit"] * 1.0075, 2), last_day=last, day=day)
        ex = max(exits, key=lambda z: z.get("exit_day") or "") if exits else dict(fx, exit=round(fx["entry"] * 1.0075, 2), ret=0.0062,
                                                                                exit_why="тейк", exit_day=day)
        if not fills:
            st["trades"].append(fx)
        if not exits:
            st["trades"].append(ex)
        for x in (fx, ex):
            if (x.get("day") or "") < lo:
                x["day"] = day
            sh.S["inlim"][_trade_key(x)] = True
        life = {}
        for x in st["trades"]:
            for e in ("fill", "nofill", "exit"):
                life[f"{_trade_key(x)}:{e}"] = time.time()
        life.pop(f"{_trade_key(fx)}:fill", None)
        life.pop(f"{_trade_key(ex)}:exit", None)
        sh.S["life_seen"] = life
        sh.S["life_init"] = True
        _lifecycle(sh, st, uid)
    finally:
        _M.clear()
        _M.update(keep)
    log("тест: отправлено сообщений", len(sent))
    return len(sent)


SUMMARY_AT = os.environ.get("SUMMARY_AT", "19:05")


def summary_text(PW, day=None):
    """Вечерняя сводка сборной стратегии за день — формализованно, по разделам (предварительно: вечерняя сессия ещё идёт)."""
    _ctx(PW)
    st = _paper() or {}
    day = day or time.strftime("%Y-%m-%d", msk())
    _M["inlim"] = PW.S.setdefault("inlim", {})
    _M["inlim_since"] = PW.S.setdefault("inlim_since", day)
    inlim = _M["inlim"]
    px = st.get("last_px") or {}
    trades = st.get("trades") or []
    orders = st.get("orders") or []
    tl = lambda t: html.escape(PW.tlabel(t))  # noqa: E731
    mark = lambda x: "" if _in(x, inlim) else " ▫️вне лимита"  # noqa: E731
    dd_ = f"{day[8:10]}.{day[5:7]}.{day[:4]}"
    wd = time.strptime(day, "%Y-%m-%d").tm_wday
    L = [f"📋 <b>Сводка сборной стратегии за {dd_}</b> (предварительно, {time.strftime('%H:%M', msk())} МСК)"
         + (f"\n🗓 Торги выходного дня ({WD_RU[wd]}): цены — сессии выходного дня; сигналы выходных "
            + ("в учёте" if WEEKEND_LIVE else "только для наблюдения") + "." if wd >= 5 else "")]
    C = _cap(PW)
    if models_missing():
        L.append("⚠️ <b>Модели аномалий не найдены</b> (" + ", ".join(models_missing()) + ") — прогноз и сигналы S1/F4/F2 сейчас не строятся.")
    pn = pnl_state(PW, st, _v3(), day)
    L.append(f"\n💰 <b>Портфель в цифрах</b> (капитал {f'{C:,.0f}'.replace(',', ' ')} ₽): за день <b>{_rub(pn['day'] * C)}</b> ({pn['day']:+.2%}) — "
             f"сборная {_rub(pn['day_sb'] * C)}, v3 {_rub(pn['day_v3'] * C)}; с начала <b>{_rub(pn['tot'] * C)}</b> ({pn['tot']:+.2%}) — "
             f"сборная {_rub(pn['sb'] * C)} (закрытые {_rub(pn['sb_closed'] * C)}, переоценка открытых {_rub(pn['sb_mtm'] * C)}), v3 {_rub(pn['v3'] * C)}")
    # 1. сигналы дня
    sig, seen = [], set()
    for x in orders + trades:
        k = _trade_key(x)
        if x.get("day") != day or k in seen or not (_live(x) or (x.get("strat", "S1") == "S1" and x.get("limit") is not None)):
            continue
        seen.add(k)
        sig.append(x)
    L.append(f"\n<b>1. Сигналы за день: {len(sig)}</b> (в лимите {sum(1 for x in sig if _in(x, inlim))}, вне лимита {sum(1 for x in sig if not _in(x, inlim))})")
    for x in sig:
        strat = x.get("strat", "S1")
        if strat == "S1":
            tr = next((z for z in trades if _trade_key(z) == _trade_key(x) and z.get("entry")), None)
            stt = (f"исполнен {str(tr.get('entry_at', ''))[11:16]} по {_fmt(float(tr['entry']))}" if tr else
                   ("не исполнен" if x.get("status") == "не исполнена" else "лимит активен до конца дня"))
            L.append(f"• S1 {tl(x['t'])}: лимит {_fmt(float(x['limit']))}, {stt}{mark(x)}")
        else:
            L.append(f"• {strat} {tl(x['t'])}: покупка ~{_fmt(float(x.get('entry') or x.get('p0') or 0))}, "
                     + (f"тейк {_fmt(float(x['tp']))}, " if x.get("tp") else "без тейка, ") + _exit_txt(x) + f"{mark(x)}")
    if not sig:
        L.append("• сигналов не было")
    # 2. закрытые сегодня
    done = [x for x in trades if x.get("exit_day") == day and x.get("ret") is not None and _live(x)]
    _build_sizes(st, inlim)
    tot = sum(_sz(x) * float(x["ret"]) for x in done if _in(x, inlim))
    L.append(f"\n<b>2. Закрыто за день: {len(done)}</b>, вклад в капитал (в лимите) {tot:+.2%} ({_rub(tot * C)})")
    for x in done:
        w = _sz(x)
        L.append(f"• {x.get('strat', 'S1')} {tl(x['t'])}: {x.get('exit_why')}, {_fmt(float(x['entry']))} → {_fmt(float(x['exit']))}, "
                 f"{float(x['ret']):+.2%} (в капитале {w * float(x['ret']):+.2%}, {_rub(w * float(x['ret']) * C)}){mark(x)}")
    # 3. открытые позиции
    op = [x for x in trades if x.get("entry") and not x.get("exit") and _live(x) and _in(x, inlim)]
    op.sort(key=lambda x: x.get("last_day") or "")
    _, load = book(st)
    L.append(f"\n<b>3. Открытые позиции в лимите: {len(op)}</b>, загрузка счёта {load:.0%} из {LOAD_CAP:.0%}")
    for x in op:
        e = float(x["entry"])
        p = px.get(x["t"])
        pnl = (f", сейчас {_fmt(float(p))} ({float(p) / e - 1:+.1%}, {_rub(_sz(x) * (float(p) / e - 1) * C)})" if p else "")
        stp = _stop_of(PW, x)
        L.append(f"• {x.get('strat', 'S1')} {tl(x['t'])}: вход {_fmt(e)} ({str(x.get('entry_at') or x['day'])[:10]}){pnl}; "
                 + (f"тейк {_fmt(float(x['tp']))}; " if x.get("tp") else "без тейка; ")
                 + (f"авар. стоп {_fmt(float(stp))}; " if stp else "") + _exit_txt(x) + f"; {_w(x.get('strat', 'S1'))}")
    if not op:
        L.append("• нет")
    # 4. на завтра
    nd = time.strftime("%Y-%m-%d", time.gmtime(time.time() + MSK + 86400 * {4: 3, 5: 2, 6: 1}.get(msk().tm_wday, 1)))
    due = [x for x in op if (x.get("last_day") or "9999") <= nd]
    L.append(f"\n<b>4. На следующий торговый день</b>: выход по сроку (по закрытию) — " + (", ".join(f"{x.get('strat', 'S1')} {tl(x['t'])}" for x in due) or "нет")
             + ". Неисполненные лимиты S1 снимаются; новые — только по новым сигналам.")
    # 5. риск
    rs = risk_state(PW, st, day)
    L.append(f"\n<b>5. Риск</b>: закрыто всего {rs['n']}, итог {rs['eq']:+.2%}; с переоценкой {rs.get('eq_m', rs['eq']):+.2%} "
             f"(пик {rs.get('peak_m', rs['peak']):+.2%}); просадка {rs['dd']:.2%} (порог {KS_DD:.0%}); за день {rs['day_pnl']:+.2%} (порог {KS_DAY:.0%}); "
             f"убыточных подряд {rs['streak']} (порог {KS_STREAK})")
    L.append(f"Весь счёт (сборная + v3 ×0,5): {rs.get('tot_m', 0):+.2%}, просадка {rs.get('dd_tot', 0):.2%} (порог {KS_DD:.0%} — общий для обеих стратегий)")
    old_ = [(t, d) for t, d in rs.get("stale") or [] if d]
    none_ = [t for t, d in rs.get("stale") or [] if not d]
    if old_:
        L.append("⚠️ Нет свежей цены (переоценка по последней известной): " + ", ".join(f"{html.escape(PW.tlabel(t))} — цена от {d[8:10]}.{d[5:7]}" for t, d in old_))
    if none_:
        L.append("⚠️ Цены нет с входа (оценка по цене входа, не рыночная): " + ", ".join(html.escape(PW.tlabel(t)) for t in none_))
    L.append("Предохранитель: " + ("🛑 " + html.escape(rs["why"]) if rs["halted"] else "✅ сигналы принимаются")
             + (f"; ⚠️ {html.escape(rs['dd_alert'])} — остановитесь и разберитесь" if rs.get("dd_alert") else ""))
    L.append(live_period_line(PW, st))
    # 5а. макрорежим (пометка для F4)
    L.append("\n" + macro_line())
    fr = f4_regime_stats(PW, st)
    if any(fr.values()):
        L.append("F4 по режимам (закрытые с пометкой): " + "; ".join(
            f"{k} {len(v)} сд., средняя {np.mean(v):+.1%}, прибыльных {np.mean([r > 0 for r in v]):.0%}" for k, v in fr.items() if v)
                 + f". Разбор — когда в стрессе (любом: стресс + двойной) и в спокойном режиме будет хотя бы по 10 закрытых: "
                 f"сейчас {len(fr['двойной стресс']) + len(fr['стресс'])} и {len(fr['спокойный'])}; «двойной стресс» — подгруппа для наблюдения, "
                 "«неизвестен» в сравнение не входит и разбор не задерживает. Разбор — не автоматическое изменение: размер F4 меняется "
                 "только отдельным решением.")
    # 5б. события по открытым позициям (делистинг, остановка торгов, санкции …) — повод для решения, а не автоматический выход
    try:
        op_ev, _ = book(st)
        warn = []
        for z in op_ev:
            g = event_guard(z["t"])
            if g["hits"]:
                warn.append(f"• {z.get('strat', 'S1')} {html.escape(PW.tlabel(z['t']))}:\n" + _guard_text(g))
        if warn:
            L.append("\n<b>5б. События по открытым позициям</b> (правило выхода стратегии прежнее — тейк или срок; решение по позиции — ваше, "
                     "убрать из учёта: /remove)\n" + "\n".join(warn))
    except Exception as e:  # noqa: BLE001
        log("события по позициям:", e)
    # 5в. аудит партии 2: позиции, которым нужна ручная проверка — срок вышел без торгов, сплит, отсечка дивидендов
    try:
        import divs as _dv
        op_all, _ = book(st)
        need = []
        for z in op_all:
            nm = f"{z.get('strat', 'S1')} {html.escape(PW.tlabel(z['t']))}"
            if z.get("overdue_since"):
                need.append(f"⏱ {nm}: срок выхода {z['last_day']} прошёл, торгов нет с {z['overdue_since']} — позиция не закрыта; "
                            "решение вручную (/remove: закрыть по последней цене или убрать из учёта) или ждать возобновления торгов")
            if z.get("t_old"):
                need.append(f"🔁 {nm}: бывший тикер {html.escape(z['t_old'])} — позиция та же, учёт продолжается под новым тикером"
                            + (f"; цены пересчитаны с коэффициентом {z['rename_k']:g}" if z.get("rename_k") else "")
                            + (f"; цена нового тикера ×{z['rename_check']:g} к старому, коэффициент неизвестен — цены НЕ пересчитаны, "
                               "требует решения (сверить с брокером)" if z.get("rename_check") else ""))
            for sp in z.get("splits") or []:
                need.append(f"✂️ {nm}: {sp['day']} {sp.get('kind', 'сплит')} ×{sp['k']:g} — " + (
                    "пересчитано автоматически, проверьте у брокера" if sp.get("auto", True)
                    else "коэффициент не похож на сплит (возможен гэп после остановки) — НЕ пересчитано, требует решения"))
            d_px = (st.get("px_t") or {}).get(z["t"])
            if not z.get("overdue_since") and d_px and d_px < _prev_wd_str(_prev_wd_str(_prev_wd_str(day))):
                need.append(f"⚠️ {nm}: торгов нет с {d_px[8:10]}.{d_px[5:7]} (остановка, делистинг или смена тикера, которой нет в словаре) — проверьте")
            if z.get("overdue_since") and any(nm_ == "делистинг" for nm_, _c in event_guard(z["t"])["hits"]):
                need.append(f"🏁 {nm}: по бумаге новости о делистинге — возможен выкуп по фиксированной цене; закрывайте по цене выкупа "
                            "у брокера, а не по последней биржевой")
            for d, a in _dv.ex_between(z["t"], str(z.get("entry_at") or z["day"])[:10], day):
                extra = f" — на реальном счёте ≈ {_rub(a / float(z['entry']) * _sz(z) * C)} сверх результата" if a and z.get("entry") else ""
                need.append(f"💸 {nm}: отсечка {d[8:10]}.{d[5:7]}" + (f", дивиденд {a:g} ₽ на акцию" if a else "")
                            + " — в результат виртуального счёта не входит (как в проверках)" + extra)
        if need:
            L.append("\n<b>5в. Требует внимания</b>\n" + "\n".join(need))
        cov, n_ = _dv.coverage({z["t"] for z in op_all} | {x["t"] for x in trades if x.get("day") == day})
        if n_:
            L.append(f"История отсечек (divhist): есть по {cov} из {n_} бумаг дня и открытых позиций; остальные — только по объявленным выплатам.")
    except Exception as e:  # noqa: BLE001
        log("требует внимания:", e)
    # 6. вторая стратегия
    js = _v3()
    if js:
        eqv = float(js.get("equity") or 0) / max(1.0, float(js.get("capital") or 1)) - 1
        L.append(f"\n<b>6. Вторая стратегия v3</b>: открыто {len(js.get('open') or [])}, загрузка {_v3_load(js):.0%} (половинный размер); модель v3 в полном размере с {js.get('start')}: {eqv:+.1%}")
        for o in js.get("open") or []:
            L.append(_v3_open_line(PW, o) + f"; {_rub(float(o.get('w') or 0) * float(o.get('pnl') or 0) * C)}")
        pend = js.get("pend") or []
        if pend:
            L.append("Сигналы v3 на завтра (заявка в аукцион открытия, не догонять): " + ", ".join(f"{html.escape(PW.tlabel(q['t']))} {'покупка' if q.get('side', 1) > 0 else 'шорт'}" for q in pend))
        fl = fills_line()
        if fl:
            L.append(fl)
        try:
            rl = v3_risk_line(PW, js, day)
            if rl:
                L.append(rl)
        except Exception as e:  # noqa: BLE001
            log("v3 риск по модулям:", e)
    L.append("\n<i>Цены — последние снимки виртуального счёта; окончательные итоги дня — после закрытия торгов. "
             "Не является индивидуальной инвестиционной рекомендацией.</i>")
    txt = "\n".join(L)
    return txt if len(txt) < 4000 else txt[:3900] + "\n…(сокращено, полный список — /trades)"


def live_period_line(PW, st):
    """Живой период на правилах аудита №47: исполнения S1 по способу и эпизоды просадки −20% (для разбора через 6 месяцев)."""
    s1 = [x for x in (st or {}).get("trades") or [] if x.get("strat", "S1") == "S1" and x.get("entry") and (x.get("day") or "") >= AUDIT47_SINCE]
    lo = sum(1 for x in s1 if x.get("fill") == "минимум")
    ep = [e for e in (PW.S.get("ks") or {}).get("dd_episodes") or [] if (e.get("start") or "") >= AUDIT47_SINCE]
    return (f"Живой период с {AUDIT47_SINCE[8:10]}.{AUDIT47_SINCE[5:7]}: S1 исполнено {len(s1)} (по минимуму цены {lo}, по снимку {len(s1) - lo}); "
            f"эпизодов просадки {KS_DD:.0%}: {len(ep)}")


def daily_summary(PW, force=False, uid=None):
    """Каждый торговый день в SUMMARY_AT (19:05 МСК) — сводка администратору; один раз в день."""
    t = msk()
    day = time.strftime("%Y-%m-%d", t)
    if not force and ((t.tm_wday >= 5 and not WEEKEND) or time.strftime("%H:%M", t) < SUMMARY_AT or PW.S.get("sum_day") == day):
        return
    if not PW.ADMINS:
        return
    PW.S["sum_day"] = day
    PW.save()
    PW.say(uid or sorted(PW.ADMINS)[0], summary_text(PW, day))


def _v3_open_line(PW, o):
    side = "покупка" if o.get("side", 1) > 0 else "шорт"
    return (f"• v3 {html.escape(PW.tlabel(o['t']))} ({side}, {V3_MODS.get(o.get('fam'), o.get('fam') or '').split(' — ')[0]}): вход {_fmt(float(o['entry']))} ({o.get('d0')}), "
            f"сейчас {_fmt(float(o['last']))} ({float(o.get('pnl') or 0):+.1%}); стоп {_fmt(float(o['stop']))}; "
            + (f"цель {_fmt(float(o['take']))}; " if o.get("take") else "без цели; ") + f"{float(o.get('w') or 0) * _v3_fit(o):.0%} капитала"
            + ((" (не взята: бумага занята сборной)" if (((_M.get("PW_S") or {}).get("v3_fit") or {}).get(_v3_key(o)) or {}).get("why") == "dup"
                else " (урезана потолком)") if _v3_fit(o) < 1 else ""))


def _v3_events(PW, admin, st):
    """Открытия и закрытия позиций второй стратегии (v3) → администратору, каждое один раз. Первый запуск — без рассылки."""
    js = _v3()
    if not js:
        return
    seen = PW.S.setdefault("v3_seen", {})
    first = not PW.S.get("v3_init")
    risk = float(js.get("riskPct") or 0.005)
    for o in js.get("open") or []:
        k = f"open:{o['t']}@{o['d0']}"
        if k in seen:
            continue
        seen[k] = time.time()
        if first:
            continue
        side = "Покупка" if o.get("side", 1) > 0 else "Шорт"
        cap_ = ""
        dup_ = next((v for t_, v in _held(st, o.get("d0") or "").items() if t_ == o["t"] and not v.startswith("v3")), None) \
            if (o.get("d0") or "") >= V3DUP_SINCE else None
        if dup_:      # аудит P1-3б: бумага занята сборной → доля 0 (как при нехватке места под потолком), модель учитывает сделку виртуально
            w_ = abs(float(o.get("w") or 0))
            PW.S.setdefault("v3_fit", {})[k] = {"fit": 0.0, "w0": w_, "t": o["t"], "d0": o.get("d0"), "r": 0.0, "why": "dup"}
            cap_ = (f"⚠️ <b>Одна позиция на бумагу</b>: по {html.escape(PW.tlabel(o['t']))} уже есть позиция сборной ({html.escape(dup_)}) — "
                    "вход v3 <b>не брать</b> (без докупки и усреднения); модель учитывает сделку виртуально.\n")
        elif V3_HARD_CAP and (o.get("d0") or "") >= V3CAP_SINCE:
            _ctx(PW)
            w_ = abs(float(o.get("w") or 0))
            load_wo = book(st)[1] - w_ * _v3_fit(o)
            if w_ > 0 and load_wo + w_ > LOAD_CAP + 1e-9:
                fit = max(0.0, (LOAD_CAP - load_wo) / w_)
                PW.S.setdefault("v3_fit", {})[k] = {"fit": round(fit, 4), "w0": w_, "t": o["t"], "d0": o.get("d0"), "r": 0.0}
                cap_ = (f"⚠️ <b>Потолок загрузки {LOAD_CAP:.0%}</b>: без этой позиции загрузка {load_wo:.0%} — "
                        + (f"вход v3 <b>не брать</b> (вне лимита); модель учитывает сделку виртуально.\n" if fit <= 0
                           else f"взять <b>{w_ * fit:.0%}</b> капитала вместо {w_:.0%} (влезает {fit:.0%} позиции).\n"))
        rs_ = risk_state(PW, st)
        halt_ = (f"🛑 <b>Действует аварийная остановка</b> ({html.escape(rs_['why'])}) — по правилам вход v3 не берётся; модель v3 учитывает сделку "
                 "только виртуально.\n") if rs_["halted"] and (PW.S.get("ks") or {}).get("dd_halt") else ""
        PW.say(admin, halt_ + cap_ + f"🔷 <b>v3 · {side} · {html.escape(PW.tlabel(o['t']))}</b> — открыта {o.get('d0')} (вход по цене открытия" + (f" утренней сессии, {V3_OPEN_HM} МСК" if V3_OPEN_HM else "") + ")\n"
                      f"Исполнение: {V3_EXEC.get(o.get('fam'), V3_EXEC['pull'])}" + (f"; {V3_THIN}" if V3_OPEN_HM else "") + f". Свою цену — /fill {o['t']} ЦЕНА ЧЧ:ММ [аукцион] (справочно)\n"
                      f"Вход {_fmt(float(o['entry']))} · стоп <b>{_fmt(float(o['stop']))}</b> (−3%) · "
                      + (f"цель <b>{_fmt(float(o['take']))}</b>" if o.get("take") else "без цели (выход по стопу/безубытку или ротации)") + "\n"
                      f"Правило выхода: {V3_MODS.get(o.get('fam'), '')}\n"
                      f"Размер: {float(o.get('w') or 0):.0%} капитала (половина от модели), риск {risk:.1%} капитала".replace(".", ",") + "\n"
                      + ("⚠️ Шорт: нужен доступ к маржинальной торговле, перенос позиции платный.\n" if o.get("side", 1) < 0 else "")
                      + f"{_load_line(st)}\n\n<i>Вторая стратегия (v3). Не является индивидуальной инвестиционной рекомендацией.</i>")
    for x in js.get("recent") or []:
        k = f"close:{x['t']}@{x['d0']}"
        if k in seen:
            continue
        seen[k] = time.time()
        if first or not x.get("d1"):
            continue
        PW.say(admin, f"{'✅' if float(x.get('pnl') or x.get('ret') or 0) >= 0 else '⛔️'} <b>v3 · закрыта · {html.escape(PW.tlabel(x['t']))}</b> — {html.escape(str(x.get('reason') or ''))}\n"
                      + (f"Вход {_fmt(float(x['entry']))} ({x['d0']}) → выход {_fmt(float(x['exit']))} ({x['d1']}), " if x.get("entry") and x.get("exit") else f"{x['d0']} → {x['d1']}, ")
                      + f"держали {x.get('days', '?')} дн.\nРезультат {float(x.get('ret') or 0):+.2%} по цене, {float(x.get('r') or 0):+.2f}R\n"
                      + (("Позиция на счёт не бралась: по бумаге была позиция сборной (одна позиция на бумагу); результат модели — только виртуально.\n"
                          if fr_.get("why") == "dup" else
                          f"Позиция была урезана потолком загрузки: на счёте {fr_['fit']:.0%} позиции ({fr_['fit'] * float(fr_['w0']):.0%} капитала вместо {float(fr_['w0']):.0%}).\n")
                         if (fr_ := (PW.S.get("v3_fit") or {}).get(f"open:{x['t']}@{x['d0']}")) else "")
                      + f"{_load_line(st)}\n\n"
                        "<i>Вторая стратегия (v3). Не является индивидуальной инвестиционной рекомендацией.</i>")
    PW.S["v3_init"] = True
    for k in [k for k, v in seen.items() if time.time() - v > 400 * 86400]:
        seen.pop(k, None)


V3_OPEN_HM = os.environ.get("V3_OPEN_HM", "07:00")     # №50в: цена открытия дневных данных v3 = первая сделка утренней сессии (2025–2026; до 2025 — 10:00); "" — время не указывать
V3_MODEL_SLIP = 0.0006                                  # модель v3: ≈0,06% на сторону (0,05/0,1/0,2% по обороту, в среднем по сделкам 2020–2026)
V3_EXEC = {"mom": "заявка в аукцион открытия или сразу на открытии; не догонять — у импульса вход в первые 15 минут исторически стоил примерно в 3 раза дороже модели",
           "sbrk": "заявка в аукцион открытия или сразу на открытии; не догонять — у шорта вход в первые 15 минут исторически стоил в 4–8 раз дороже модели",
           "pull": "заявка в аукцион открытия или сразу на открытии; откату опоздание почти не вредит, но он и так даёт мало — долю не увеличивать"}
V3_THIN = "оборот первых 5 минут утренней сессии невелик (2026: медиана ≈1,7 млн ₽) — крупную заявку лучше лимитом около цены открытия"


def _hm_add(hm, minutes):
    h, m = map(int, hm.split(":"))
    t = h * 60 + m + minutes
    return f"{t // 60:02d}:{t % 60:02d}"


def _fill_label(px, ref, at, auction=False):
    """Пометка фактического исполнения v3: «аукцион» — только если указано явно; «по цене открытия» (ref — цена без модельного проскальзывания);
    на открытии / в первые 15 минут / опоздание;
    без времени — «время не указано» (опоздание не ставится)."""
    if auction:
        return "аукцион"
    if ref and abs(px / ref - 1) <= 0.0001:
        return "по цене открытия"
    if at and V3_OPEN_HM:
        if at <= _hm_add(V3_OPEN_HM, 1):
            return "на открытии"
        return "в первые 15 минут" if at <= _hm_add(V3_OPEN_HM, 15) else "опоздание"
    return "время не указано"


def fill_cmd(PW, text):
    """/fill ТИКЕР ЦЕНА [ЧЧ:ММ] [вход|выход] — фактическое исполнение сделки v3 (справочно: виртуальный счёт не меняется).
    Ориентир — цена модели (открытие дня); проскальзывание считается против направления сделки."""
    p = text.replace(",", ".").split()[1:]
    if len(p) < 2:
        return ("Формат: /fill ТИКЕР ЦЕНА [ЧЧ:ММ] [вход|выход] [аукцион]\nНапример: /fill SBER 312.4 07:01 вход или /fill SBER 311.5 аукцион. "
                "Записывается в справочный журнал фактических исполнений v3; виртуальный счёт не меняется.")
    t = p[0].upper().lstrip("$")
    try:
        px = float(p[1])
    except ValueError:
        return "Цена — число, например /fill SBER 312.4"
    at = next((x for x in p[2:] if _re_ev.fullmatch(r"\d{1,2}:\d{2}", x)), "")
    at = at.zfill(5) if at else ""
    kind = "выход" if any(x.lower().startswith(("вых", "exit", "закр")) for x in p[2:]) else "вход"
    auction = any(x.lower().startswith(("аукц", "auct")) for x in p[2:])
    js = _v3() or {}
    pos = None
    if kind == "вход":
        pos = next((o for o in js.get("open") or [] if o["t"] == t), None)
        ref = float(pos["entry"]) if pos else None
        side = int(pos.get("side", 1)) if pos else 1
    else:
        pos = next((x for x in js.get("recent") or [] if x["t"] == t and x.get("d1")), None)
        ref = float(pos["exit"]) if pos and pos.get("exit") else None
        side = -int(pos.get("side", 1)) if pos else -1
    if not pos or not ref:
        return f"По {html.escape(t)} нет {'открытой' if kind == 'вход' else 'недавно закрытой'} позиции v3 — исполнение не записано."
    # аудит, партия 5: цена модели (entry/exit в signals.json) уже включает модельное проскальзывание (regime.run: px = открытие × (1 ± slip)).
    # Сравниваем с ценой БЕЗ него (открытие или уровень стопа/цели), а издержку модели ms берём по сделке (0,05/0,1/0,2% по обороту).
    ms = float(pos.get("slip") if pos.get("slip") is not None else V3_MODEL_SLIP)
    base = ref / (1 + side * ms)
    slip = side * (px / base - 1)
    lab = _fill_label(px, base, at, auction)
    rec = {"t": t, "px": px, "at": at, "kind": kind, "ref": round(base, 6), "ref_model": ref, "ms": ms, "slip": round(slip, 6), "fam": pos.get("fam") or "",
           "d0": pos.get("d0"), "label": lab, "day": time.strftime("%Y-%m-%d", msk()), "ts": int(time.time())}
    F = PW.S.setdefault("v3_fills", [])
    F[:] = [r for r in F if not (r["t"] == t and r["d0"] == rec["d0"] and r["kind"] == kind)] + [rec]
    PW.save()
    return (f"📝 Записано (справочно): v3 {html.escape(PW.tlabel(t))} — {kind} {_fmt(px)}" + (f" в {at}" if at else "")
            + f"; цена открытия по модели {_fmt(base)} → {slip:+.2%} {'против вас' if slip > 0 else 'в вашу пользу' if slip < 0 else ''} "
            f"(модель закладывает {ms:.2%}); метка «{lab}». Виртуальный счёт не меняется.")


def fills_line():
    """Строка сводки: фактическое проскальзывание v3 по /fill против модели, по модулям; опоздания."""
    F = (_M.get("PW_S") or {}).get("v3_fills") or []
    if not F:
        return ""
    old = [r for r in F if "ms" not in r]      # записи до исправления 30.11: от цены с модельным проскальзыванием — не смешиваем
    F = [r for r in F if "ms" in r]
    tail = f" Записей до исправления 30.11 (другая точка отсчёта, в расчёт не входят): {len(old)}." if old else ""
    if not F:
        return f"Фактическое исполнение v3 (/fill, справочно): новых записей нет.{tail}" if old else ""
    by = {}
    for r in F:
        by.setdefault(r.get("fam") or "?", []).append(r["slip"])
    bl = {}
    for r in F:
        bl.setdefault(r.get("label") or "?", []).append(r["slip"])
    parts = [f"{V3_MODS.get(k, k).split(' — ')[0]} {len(v)} ст., {sum(v) / len(v):+.2%}" for k, v in by.items()]
    labs = [f"{k} {len(v)} ст., {sum(v) / len(v):+.2%}" for k, v in sorted(bl.items())]
    avg = sum(r["slip"] for r in F) / len(F)
    mavg = sum(float(r["ms"]) for r in F) / len(F)
    return (f"Фактическое исполнение v3 (/fill, справочно): {len(F)} сторон, среднее проскальзывание от цены открытия {avg:+.2%} на сторону; "
            f"модель закладывает {mavg:.2%}" + (f" (×{avg / mavg:.1f})" if mavg > 0 else "") + "; по модулям: " + "; ".join(parts) + "; по способу: " + "; ".join(labs) + tail)


def _v3_closed(js):
    """Закрытые сделки модели v3: полный список из signals.json (closed: [t, fam, d0, d1, ret, pnl₽]), иначе последние 10 (recent)."""
    c = (js or {}).get("closed")
    if c:
        return [dict(t=x[0], fam=x[1], d0=x[2], d1=x[3], ret=float(x[4]), pnl=float(x[5])) for x in c if x and x[3]]
    return [dict(t=x["t"], fam=x.get("fam"), d0=x["d0"], d1=x["d1"], ret=float(x.get("ret") or 0), pnl=float(x.get("pnl") or 0))
            for x in (js or {}).get("recent") or [] if x.get("d1")]


def _v3_mod_snap(PW, js, day):
    """Снимок дня по модулям v3 в долях капитала счёта (половинный размер): закрытые с начала + переоценка открытых.
    Только для справочной строки «худший месяц по эквити»; на счёт и загрузку не влияет."""
    cap = max(1.0, float(js.get("capital") or 1))
    sc = float(js.get("scale") or 0.5)
    v = {}
    for x in _v3_closed(js):
        v[x["fam"]] = v.get(x["fam"], 0.0) + x["pnl"] / cap * sc
    for o in js.get("open") or []:
        last, ent = float(o.get("last") or 0), float(o.get("entry") or 0)
        if last > 0 and ent > 0:
            v[o.get("fam")] = v.get(o.get("fam"), 0.0) + float(o.get("w") or 0) * int(o.get("side") or 1) * (last - ent) / last * _v3_fit(o)
    H = PW.S.setdefault("v3_mod_hist", {})
    H[day] = {k: round(x, 6) for k, x in v.items() if k}
    for k in sorted(H)[:-500]:
        H.pop(k, None)
    return H


def _worst_month(series):
    """series: [(день, значение)] по возрастанию → худшее изменение за календарный месяц (от последнего значения прошлого месяца)."""
    worst, prev, cur_m, last = None, None, None, None
    for d, x in series:
        m = d[:7]
        if m != cur_m:
            if cur_m is not None:
                ch = last - (prev if prev is not None else first)
                worst = ch if worst is None else min(worst, ch)
                prev = last
            else:
                first = x
            cur_m = m
        last = x
    if cur_m is not None:
        ch = last - (prev if prev is not None else first)
        worst = ch if worst is None else min(worst, ch)
    return worst


def v3_risk_line(PW, js, day=None):
    """Строка сводки (справочно): по модулям v3 — худший месяц по эквити (с переоценкой, с начала снимков), худший месяц по закрытым
    сделкам, длиннейшая серия убыточных закрытых сделок. Счёт, размеры, входы и выходы не меняются."""
    if not js:
        return ""
    day = day or time.strftime("%Y-%m-%d", msk())
    H = _v3_mod_snap(PW, js, day)
    cap = max(1.0, float(js.get("capital") or 1))
    sc = float(js.get("scale") or 0.5)
    C = _v3_closed(js)
    days = sorted(H)
    parts = []
    for fam in ("mom", "sbrk", "pull"):
        tr = sorted((x for x in C if x["fam"] == fam), key=lambda x: (x["d1"], x["d0"]))
        streak = best = 0
        for x in tr:
            streak = streak + 1 if x["pnl"] <= 0 else 0
            best = max(best, streak)
        mon = {}
        for x in tr:
            mon[x["d1"][:7]] = mon.get(x["d1"][:7], 0.0) + x["pnl"] / cap * sc
        wc = min(mon.values()) if mon else None
        ser = [(d, H[d].get(fam, 0.0)) for d in days if fam in H[d]]
        we = _worst_month(ser) if len(ser) >= 2 else None
        nm = V3_MODS.get(fam, fam).split(" — ")[0]
        eq_s = (f"по эквити {we:+.1%}" if we is not None else "по эквити — копится")
        parts.append(f"{nm}: худший месяц {eq_s}, по закрытым {wc:+.1%}" if wc is not None else f"{nm}: худший месяц {eq_s}, закрытых нет")
        parts[-1] += f", серия убытков {best} (сделок {len(tr)})"
    since = days[0] if days else day
    return (f"Риск v3 по модулям (справочно, доля капитала счёта; эквити — с {since[8:10]}.{since[5:7]}.{since[:4]}, закрытые — с {js.get('start')}): "
            + "; ".join(parts) + ". Счёт не меняется.")


SCAN_MODE = os.environ.get("SCAN_MODE", "strategy")   # strategy — вечерний прогноз по сборной стратегии и v3; trend — прежний трендовый сканер (№24)
THR_TIER = {1: 0.04, 2: 0.06, 3: 0.08}


def _anom_next():
    base = os.environ.get("STATE_DIR") or os.environ.get("NEWS_STATE") or ""
    for p in (os.path.join(base, "channel", "anom_next.json"), os.path.join(os.environ.get("CHANNEL_STATE") or "", "anom_next.json")):
        try:
            js = json.load(open(p, encoding="utf-8"))
            if js.get("rows"):
                return js
        except (OSError, ValueError):
            continue
    return None


def forecast_text(PW):
    """Вечерний прогноз по действующим стратегиям: кандидаты на сигналы сборной (S1/F4/F2) по модели аномалий на следующий торговый день,
    сигналы и список наблюдения v3, выходы по сроку, свободное место под потолком загрузки."""
    _ctx(PW)
    t = msk()
    st = _paper() or {}
    _M["inlim"] = PW.S.setdefault("inlim", {})
    _M["inlim_since"] = PW.S.setdefault("inlim_since", time.strftime("%Y-%m-%d", t))
    nd = time.strftime("%Y-%m-%d", time.gmtime(time.time() + MSK + 86400 * {4: 3, 5: 2, 6: 1}.get(t.tm_wday, 1)))
    ndt = f"{nd[8:10]}.{nd[5:7]}"
    tl = lambda x: html.escape(PW.tlabel(x))  # noqa: E731
    _, load = book(st)
    free = max(0.0, LOAD_CAP - load)
    rs = risk_state(PW, st)
    L = [f"🔭 <b>Вечерний прогноз стратегий на {ndt}</b>",
         f"<i>Действующие правила (проверки №29–36): сборная — S1 и F4 по 5% капитала, F2 по 2,5%; v3 — половинный размер (риск 0,5%); "
         f"общий потолок загрузки {LOAD_CAP:.0%}. Сейчас загрузка {load:.0%}, свободно ≈ {free:.0%} (мест под сделки по 5%: {int(free / WEIGHT["S1"] + 1e-9)}).</i>"]
    if t.tm_wday >= 5:
        L.append("🗓 Выходные: уровни — по закрытию пятницы, торги выходного дня — справочно; вход — в понедельник.")
    L.append(macro_line())
    if rs["halted"]:
        L.append(f"🛑 Действует аварийная остановка: {html.escape(rs['why'])} — новые входы не принимаются.")
    # 1. сборная: кандидаты на аномалию завтра
    an = _anom_next()
    L.append(f"\n<b>1. Сборная (S1 / F4 / F2): вероятные аномалии на {ndt}</b>")
    if an and an.get("date") >= time.strftime("%Y-%m-%d", t):
        from common import active_shares
        act = active_shares()
        rows = {k: v for k, v in an["rows"].items() if (v.get("lval") or 0) >= 7 and (not act or k in act)}
        top = sorted(rows, key=lambda k: -(rows[k].get("p_y") or 0))[:8]
        L.append(f"<i>Модель аномалий (обучена {an.get('trained') or '—'}); сигнал придёт внутри дня, если ход к индексу превысит порог. "
                 "Рост → S1 (лимит на откате 50% хода) и F2 (если модель-фильтр даст «верхние 30%»); падение → F4 (покупка сразу, «верхние 30%»).</i>")
        for k in top:
            r = rows[k]
            pu = r.get("p_dir_up")
            thr = max(THR_TIER.get(int(r.get("tier") or 3), 0.08), 3 * float(r.get("sd60") or 0))
            dirw = ("направление неясно" if pu is None or abs(pu - 0.5) < 0.1 else
                    (f"вверх {pu:.0%} → S1/F2" if pu > 0.5 else f"вниз {1 - pu:.0%} → F4"))
            L.append(f"• {tl(k)} — аномалия {float(r.get('p_y') or 0):.0%}, {dirw}; порог сигнала ±{thr:.0%} к индексу")
        if not top:
            L.append("• ликвидных кандидатов нет")
    else:
        L.append("• прогноз модели аномалий на следующий день ещё не посчитан (обычно готов к 19:00–23:00)")
    # выходы по сроку
    op = [x for x in st.get("trades") or [] if x.get("entry") and not x.get("exit") and _live(x) and _in(x)]
    due = [x for x in op if (x.get("last_day") or "9999") <= nd]
    L.append("Выход по сроку " + ndt + " (по закрытию): " + (", ".join(f"{x.get('strat', 'S1')} {tl(x['t'])}" for x in due) or "нет")
             + f"; открыто позиций сборной {len(op)}.")
    # 2. v3
    js = _v3()
    L.append(f"\n<b>2. v3: сигналы на {ndt}</b> (вход на открытии)")
    if js:
        pend = js.get("pend") or []
        for q in pend:
            w = float(js.get("riskPct") or 0.005) / 0.03
            L.append(f"• {tl(q['t'])} — {'покупка' if q.get('side', 1) > 0 else 'шорт'} ({V3_MODS.get(q.get('fam'), q.get('fam') or '').split(' — ')[0]}): "
                     f"вход ≈ {_fmt(float(q['entry']))}, стоп {_fmt(float(q['stop']))} (−3%)" + (f", цель {_fmt(float(q['take']))}" if q.get("take") else ", без цели")
                     + f"; размер ≈ {w:.0%} капитала" + (" ⚠️ не влезает в потолок — пропустить" if w > free + 1e-9 else ""))
        if not pend:
            L.append("• новых входов нет")
        watch = (js.get("watch") or [])[:5]
        if watch:
            L.append("Наблюдение v3 (возможные входы в ближайшие дни): " + "; ".join(f"{tl(w_['t'])} — {html.escape(w_.get('note') or '')}" for w_ in watch))
        L.append(f"Открыто v3: {len(js.get('open') or [])}, загрузка {_v3_load(js):.0%}; режим рынка: {html.escape(str(js.get('regimeText') or ''))}.")
    else:
        L.append("• данных v3 нет (новостной бот ещё не обновил signals.json)")
    L.append("\nПолная картина дня — в сводке 19:05; все уровни входа приходят отдельными сообщениями в момент сигнала.\n\n"
             "<i>Не является индивидуальной инвестиционной рекомендацией.</i>")
    txt = "\n".join(L)
    return txt if len(txt) < 4000 else txt[:3900] + "\n…"


REPORT_AT = os.environ.get("REPORT_AT", "23:55")          # итоговый отчёт за день (будни); в выходные — REPORT_AT_WKD
REPORT_AT_WKD = os.environ.get("REPORT_AT_WKD", "19:15")
EXPECT = {"S1": (0.014, 0.87, "+1,4% на сделку, 87–90% прибыльных"), "F4": (0.069, 0.65, "+6,9…8,1% на сделку, ~65% прибыльных"),
          "F2": (0.033, 0.50, "+3,3…4,3% на сделку, ~50% прибыльных")}


def pnl_state(PW, st, js, day):
    """Результат портфеля в долях капитала: сборная (закрытые + переоценка) и v3 (модель × половинный размер с момента подключения);
    дневной итог — разница с последним снимком предыдущего дня (снимки — PW.S["eq_hist"])."""
    rs = risk_state(PW, st, day)
    sb, sb_closed, sb_mtm = float(rs.get("eq_m", rs["eq"])), float(rs["eq"]), float(rs.get("mtm") or 0)
    v3 = 0.0
    if js and js.get("equity"):
        PW.S.setdefault("v3_base", {"day": day, "eq": float(js["equity"])})
        v3 = _v3_part(PW)     # аудит P1-8: с поправкой на урезанные потолком позиции, как в risk_state (раньше — модель × 0,5 без поправки)
    tot = sb + v3
    hist = PW.S.setdefault("eq_hist", {})
    prev = [k for k in hist if k < day]
    p = hist[max(prev)] if prev else {"sb": sb - rs["day_pnl"], "v3": v3}
    hist[day] = {"sb": round(sb, 6), "v3": round(v3, 6)}
    for k in sorted(hist)[:-400]:
        hist.pop(k, None)
    d_sb, d_v3 = sb - float(p.get("sb") or 0), v3 - float(p.get("v3") or 0)
    return dict(sb=sb, sb_closed=sb_closed, sb_mtm=sb_mtm, v3=v3, tot=tot, day_sb=d_sb, day_v3=d_v3, day=d_sb + d_v3, rs=rs,
                peak=max(float((PW.S.get("ks") or {}).get("peak_tot", 0.0)), tot))   # аудит P1-7: тот же пик, что у предохранителя (risk_state)


def report_text(PW, day=None):
    """Итоговый отчёт за день по стратегиям — формализованно: результат в рублях и процентах, сделки дня, статистика по стратегиям
    против ожиданий из проверок, риск, вывод."""
    _ctx(PW)
    st = _paper() or {}
    day = day or time.strftime("%Y-%m-%d", msk())
    C = _cap(PW)
    js = _v3()
    pn = pnl_state(PW, st, js, day)
    rs = pn["rs"]
    inlim = _M["inlim"]
    tl = lambda x: html.escape(PW.tlabel(x))  # noqa: E731
    trades = st.get("trades") or []
    live = [x for x in trades if _live(x) and _in(x, inlim)]
    dd_ = f"{day[8:10]}.{day[5:7]}.{day[:4]}"
    L = [f"📊 <b>Отчёт за день {dd_}</b> (итоговый, {time.strftime('%H:%M', msk())} МСК)"]
    # 1. результат
    ddp = (1 + pn["tot"]) / (1 + pn["peak"]) - 1
    L.append(f"\n<b>1. Результат портфеля</b> (капитал {C:,.0f} ₽)".replace(",", " "))
    L.append(f"• За день: <b>{_rub(pn['day'] * C)}</b> ({pn['day']:+.2%}) — сборная {_rub(pn['day_sb'] * C)}, v3 {_rub(pn['day_v3'] * C)}")
    L.append(f"• С начала учёта: <b>{_rub(pn['tot'] * C)}</b> ({pn['tot']:+.2%}) — сборная {_rub(pn['sb'] * C)} "
             f"(закрытые {_rub(pn['sb_closed'] * C)}, переоценка {_rub(pn['sb_mtm'] * C)}), v3 {_rub(pn['v3'] * C)}"
             + (f" (с {PW.S.get('v3_base', {}).get('day')})" if js else ""))
    L.append(f"• Пик {pn['peak']:+.2%}, просадка от пика {ddp:.1%} (порог {'остановки' if KS_DD_MODE == 'halt' else 'разбора'} {KS_DD:.0%})")
    # 2. сделки дня
    sig = [x for x in (st.get("orders") or []) + trades if x.get("day") == day and (_live(x) or x.get("limit") is not None)]
    sig = list({_trade_key(x): x for x in sig}.values())
    opened = [x for x in live if x.get("entry") and str(x.get("entry_at") or x.get("day"))[:10] == day]
    closed = [x for x in live if x.get("exit_day") == day and x.get("ret") is not None]
    why = {}
    for x in closed:
        why[x.get("exit_why") or "?"] = why.get(x.get("exit_why") or "?", 0) + 1
    _build_sizes(st, inlim)
    cl_rub = sum(_sz(x) * float(x["ret"]) for x in closed) * C
    L.append(f"\n<b>2. Сделки дня</b>")
    L.append(f"• Сигналов: {len(sig)} (в лимите {sum(1 for x in sig if _in(x, inlim))}, вне лимита/наблюдение {sum(1 for x in sig if not _in(x, inlim))})")
    L.append(f"• Открыто: {len(opened)}" + (" — " + ", ".join(f"{x.get('strat', 'S1')} {tl(x['t'])}" for x in opened) if opened else ""))
    L.append(f"• Закрыто: {len(closed)}" + (f" ({', '.join(f'{k} {v}' for k, v in why.items())}), прибыльных {sum(1 for x in closed if float(x['ret']) > 0)} из {len(closed)}, "
                                           f"итог {_rub(cl_rub)}" if closed else ""))
    for x in closed:
        w = _sz(x)
        L.append(f"   – {x.get('strat', 'S1')} {tl(x['t'])}: {float(x['ret']):+.2%}, {_rub(w * float(x['ret']) * C)} ({x.get('exit_why')})")
    rm_today = [k for k, v in (PW.S.get("removed") or {}).items() if v.get("day") == day]
    if rm_today:
        L.append("• Убрано вручную: " + ", ".join(k.split(":")[1] if not k.startswith("v3:") else k[3:].split("@")[0] + " (v3)" for k in rm_today))
    # 3. по стратегиям
    L.append(f"\n<b>3. По стратегиям</b> (с начала учёта; ожидание — по проверкам)")
    warn = []
    for strat in ("S1", "F4", "F2"):
        g = [x for x in live if x.get("strat", "S1") == strat and x.get("ret") is not None and x.get("exit")]
        o = [x for x in live if x.get("strat", "S1") == strat and x.get("entry") and not x.get("exit")]
        w = WEIGHT.get(strat, 0.1)
        if g:
            avg = sum(float(x["ret"]) for x in g) / len(g)
            wr = sum(1 for x in g if float(x["ret"]) > 0) / len(g)
            res = sum(_sz(x) * float(x["ret"]) for x in g) * C
            L.append(f"• {strat}: закрыто {len(g)}, прибыльных {wr:.0%}, средняя {avg:+.2%}, итог {_rub(res)}; открыто {len(o)} "
                     f"(ожидание {EXPECT[strat][2]})")
            if (strat == "S1" and len(g) >= 30 and (wr < 0.70 or avg < 0)) or (strat != "S1" and len(g) >= 20 and avg < 0):
                warn.append(f"{strat} хуже порога пересмотра правил")
        else:
            L.append(f"• {strat}: закрытых сделок пока нет; открыто {len(o)} (ожидание {EXPECT[strat][2]})")
    if js:
        eqv = float(js.get("equity") or 0) / max(1.0, float(js.get("capital") or 1)) - 1
        L.append(f"• v3: открыто {len(js.get('open') or [])}, загрузка {_v3_load(js):.0%}; результат на счёте {_rub(pn['v3'] * C)}; модель в полном размере с {js.get('start')}: {eqv:+.1%} "
                 "(ожидание: ~+17% в год у полной модели, прибыльных ~28%, прибыль — от редких долгих трендов)")
    # 4. риск
    _, load = book(st)
    L.append(f"\n<b>4. Риск</b>: загрузка {load:.0%} из {LOAD_CAP:.0%}" + (f" (из них v3 {_v3_load(js):.0%})" if js else "")
             + f"; закрытые за день {rs['day_pnl']:+.2%} (порог {KS_DAY:.0%}); убыточных подряд {rs['streak']} (порог {KS_STREAK}); "
             f"просадка сборной {rs['dd']:.1%} (порог {KS_DD:.0%})")
    L.append("Предохранитель: " + ("🛑 " + html.escape(rs["why"]) if rs["halted"] else "✅ сигналы принимаются")
             + (f"; ⚠️ {html.escape(rs['dd_alert'])} — остановитесь и разберитесь" if rs.get("dd_alert") else ""))
    # 5. вывод
    if ddp <= -0.30:
        warn.append("просадка портфеля глубже −30% — по правилам снизить доли вдвое")
    nclosed = sum(1 for x in live if x.get("exit"))
    L.append("\n<b>5. Вывод</b>: " + ("⚠️ " + "; ".join(warn) + "." if warn else
             ("статистики пока мало для оценки (закрыто сделок сборной: " + str(nclosed) + "), правила не меняем." if nclosed < 20
              else "результаты в пределах ожиданий проверок, правила не меняем.")))
    L.append("\n<i>Расчёт по виртуальному счёту бота (без учёта ваших фактических цен исполнения). Не является индивидуальной инвестиционной рекомендацией.</i>")
    txt = "\n".join(L)
    return txt if len(txt) < 4000 else txt[:3900] + "\n…"


def daily_report(PW, force=False, uid=None):
    t = msk()
    day = time.strftime("%Y-%m-%d", t)
    at = REPORT_AT_WKD if t.tm_wday >= 5 else REPORT_AT
    if not force and ((t.tm_wday >= 5 and not WEEKEND) or time.strftime("%H:%M", t) < at or PW.S.get("rep_day") == day):
        return
    if not PW.ADMINS:
        return
    PW.S["rep_day"] = day
    PW.save()
    PW.say(uid or sorted(PW.ADMINS)[0], report_text(PW, day))


# ---------------- ручное удаление сделок из портфеля (/remove) ----------------
def _px_now(t):
    try:
        from common import iss, table
        js = iss(f"engines/stock/markets/shares/boards/TQBR/securities/{t}.json", **{"iss.only": "marketdata", "marketdata.columns": "SECID,LAST"})
        r = (table(js, "marketdata") or [{}])[0]
        return float(r["LAST"]) if r.get("LAST") else None
    except Exception as e:  # noqa: BLE001
        log("цена", t, e)
        return None


def remove_menu(PW):
    """/remove — открытые сделки и лимиты обеих стратегий с кнопками: убрать (не учитывать) / закрыть по рынку; убранные — вернуть."""
    _ctx(PW)
    st = _paper() or {}
    day = time.strftime("%Y-%m-%d", msk())
    rows, L = [], ["🗂 <b>Портфель бота: что убрать</b>",
                   "«🗑 Убрать» — сделка не учитывается совсем (как будто её не было); «✋ Закрыть» — закрыть по текущей цене и учесть результат."]
    for x in [x for x in st.get("trades") or [] if x.get("entry") and not x.get("exit") and _live(x) and _in(x)]:
        k = _trade_key(x)
        L.append(f"• {x.get('strat', 'S1')} {html.escape(PW.tlabel(x['t']))}: вход {_fmt(float(x['entry']))} ({str(x.get('entry_at') or x['day'])[:10]})")
        rows.append([{"text": f"🗑 {x['t']} {x.get('strat', 'S1')}", "callback_data": f"rm:d:{k}"[:64]},
                     {"text": f"✋ Закрыть {x['t']}", "callback_data": f"rm:c:{k}"[:64]}])
    for o in [o for o in st.get("orders") or [] if o.get("day") == day and _in(o)]:
        k = _trade_key(o)
        L.append(f"• лимит S1 {html.escape(PW.tlabel(o['t']))}: {_fmt(float(o['limit']))} (сегодня)")
        rows.append([{"text": f"🗑 Отменить лимит {o['t']}", "callback_data": f"rm:d:{k}"[:64]}])
    js = _v3()
    for o in (js or {}).get("open") or []:
        k = f"v3:{o['t']}@{o['d0']}"
        L.append(f"• v3 {html.escape(PW.tlabel(o['t']))}: вход {_fmt(float(o['entry']))} ({o['d0']})")
        rows.append([{"text": f"🗑 {o['t']} v3", "callback_data": f"rm:d:{k}"[:64]},
                     {"text": f"✋ Закрыть {o['t']} v3", "callback_data": f"rm:c:{k}"[:64]}])
    rm = PW.S.get("removed") or {}
    if rm:
        L.append("\nУбрано раньше:")
        for k, v in list(rm.items())[-8:]:
            nm = k[3:].split("@")[0] + " v3" if k.startswith("v3:") else k.split(":")[1] + " " + k.split(":")[0]
            L.append(f"• {nm}: {'закрыта ' + _fmt(float(v['px'])) if v.get('mode') == 'close' else 'не учитывается'} ({v.get('day')})")
            rows.append([{"text": f"↩️ Вернуть {nm}", "callback_data": f"rm:u:{k}"[:64]}])
    if len(L) == 2:
        L.append("Открытых сделок и лимитов нет.")
    return "\n".join(L), ({"inline_keyboard": rows} if rows else None)


def on_remove(PW, uid, data):
    """Кнопки /remove: d — убрать, c — закрыть по рынку, u — вернуть."""
    if uid not in PW.ADMINS:
        return "Только для администратора."
    mode, _, key = data.partition(":")
    _ctx(PW)
    rm = PW.S.setdefault("removed", {})
    day = time.strftime("%Y-%m-%d", msk())
    if mode == "u":
        rm.pop(key, None)
        PW.save()
        PW.say(uid, f"↩️ Сделка {html.escape(key)} снова учитывается в портфеле.")
        return "Вернул"
    tk = key[3:].split("@")[0] if key.startswith("v3:") else key.split(":")[1]
    rec = {"mode": "drop" if mode == "d" else "close", "day": day, "at": time.strftime("%Y-%m-%dT%H:%M", msk())}
    txt = f"🗑 <b>{html.escape(PW.tlabel(tk))}</b> убрана из портфеля бота — в учёте и загрузке больше не участвует."
    if mode == "c":
        px = _px_now(tk)
        if not px and not key.startswith("v3:"):   # аудит B2-1: торгов нет (остановка, делистинг) — по последней известной цене, с пометкой
            px = ((_paper() or {}).get("last_px") or {}).get(tk)
            rec["stale_px"] = bool(px)
        if not px:
            return "Нет текущей цены — попробуйте позже"
        rec["px"] = px
        entry, w = None, 0.0
        if key.startswith("v3:"):
            o = next((o for o in (_v3() or {}).get("open") or [] if f"v3:{o['t']}@{o['d0']}" == key), None)
            if o:
                entry, w = float(o["entry"]) * (1 if o.get("side", 1) > 0 else -1), float(o.get("w") or 0)
        else:
            x = next((x for x in (_paper() or {}).get("trades") or [] if _trade_key(x) == key), None)
            if x and x.get("entry"):
                _build_sizes(_paper() or {})
                entry, w = float(x["entry"]), _sz(x)
        if entry:
            ret = (px / abs(entry) - 1) * (1 if entry > 0 else -1) - 0.001
            rec["ret"] = round(ret, 5)
            txt = (f"✋ <b>{html.escape(PW.tlabel(tk))}</b> закрыта вручную по {_fmt(px)}"
                   + (" (последняя известная цена — торгов нет)" if rec.get("stale_px") else "") + f": {ret:+.2%} по цене, "
                   f"{_rub(w * ret * _cap(PW))} в капитале. Дальше сделка в портфеле бота не ведётся.")
    if key.startswith("v3:"):
        PW.S.setdefault("v3_seen", {})[f"close:{key[3:]}"] = time.time()
        txt += "\nМодель v3 продолжает вести эту позицию у себя; строка «v3» в сводках и отчёте считается по модели."
    rm[key] = rec
    life = PW.S.setdefault("life_seen", {})
    for e in ("fill", "nofill", "exit"):
        life[f"{key}:{e}"] = time.time()
    PW.save()
    PW.say(uid, txt + "\nВернуть — /remove → «↩️ Вернуть». <i>Не является индивидуальной инвестиционной рекомендацией.</i>")
    return "Готово"
