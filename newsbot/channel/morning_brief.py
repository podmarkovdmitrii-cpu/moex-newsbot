# -*- coding: utf-8 -*-
"""Сводки ручной торговли (PDF) — по «Мануалу ручной торговли на MOEX» (Claude Docs, 30.11.2026, Части 1–4 и 8).

Торговые будни, администратору в личку:
  • утро, MBRIEF_AT (10:00 МСК) — идеи по закрытию вчерашнего дня + что уже произошло сегодня (утренняя сессия 07:00–09:50,
    события дня); лимиты действуют сегодня;
  • вечер, MBRIEF_EVE_AT (19:10 МСК, после закрытия основной сессии 18:50) — идеи по закрытию сегодняшнего дня с планом на
    следующий торговый день (импульс — заявкой в утренний аукцион 06:50–07:00), события завтра, сроки и стопы идей прошлых
    дней, советы «на что обратить внимание».
Ручной запуск: /brief [утро|вечер]. Капитал для размера позиций — /mcap (по умолчанию 100 000 ₽).

Триггеры (Часть 1 мануала), по последнему завершённому дню d:
  Т1 выкуп паники — бумага за день d упала к IMOEX сильнее max(4/6/8% по эшелону, 3σ дневных доходностей за 60 дней);
     запрет, если IMOEX за день d упал больше чем на 3% или d — дивидендная отсечка бумаги. План: лимит на закрытии d,
     стоп — дальний из (лимит − 3 ATR) и (минимум d − 0,5 ATR), выход — закрытие 5-го торгового дня после дня входа (как у S1 бота).
  Т2 импульс у максимума — закрытие d в пределах 5% от максимума 250 дней, рост за 126 дней выше индекса, оборот d выше
     среднего за 20 дней; идея — только при закрытии у/выше прежнего максимума (≥ 99%), иначе «наблюдать». Лимит = закрытие
     d + 0,5%; цена уже выше — не догонять. Стоп — дальний из (лимит − 3 ATR) и (прежний максимум − 0,5 ATR); трейлинг.
  Т3 дивидендная отсечка — объявленный дивиденд ≥ 5%, последний день с правом через 10–20 торговых дней. Выход — закрытие
     последнего дня с правом.
Фильтры (Часть 2): медиана оборота 20 дней ≥ 50 млн ₽; событийная защита бота; отсечка внутри срока — пометка; бета > 1,3 —
размер × 1/β. Размер (Часть 4): риск 0,5% капитала, без плеча, целыми лотами.

Фон рынка (Часть 8 мануала) — индекс, широта, сектора, волатильность (RVI), рубль, ставка и заседание ЦБ, нефть, оборот,
прогноз аномалий модели бота — показывается справочно и план сделки НЕ меняет: кроме правил выше (шоковый день, отсечка,
новости, ликвидность, бета) эти факторы на истории MOEX как фильтры для покупок не подтверждены (№19, №21, №37–38, №54).
Сводка — описание правил, а не сигнал к сделке. Не является индивидуальной инвестиционной рекомендацией.
"""
import ast
import datetime as dt
import html
import json
import os
import re
import statistics as S
import threading
import time

from common import DISCLAIMER, NEWS_STATE, OUT, atr, currency_candles, ema, fut_continuous, index_candles, iss, load_json, log, share_candles, table

HERE = os.path.dirname(os.path.abspath(__file__))
BRIEF_AT = os.environ.get("MBRIEF_AT", "10:00")
BRIEF_UNTIL = os.environ.get("MBRIEF_UNTIL", "13:00")          # бот перезапускался и опоздал — после 13:00 утреннюю не шлём
EVE_AT = os.environ.get("MBRIEF_EVE_AT", "19:10")
EVE_UNTIL = os.environ.get("MBRIEF_EVE_UNTIL", "23:30")
RISK = 0.005
MAX_OPEN_RISK = 0.03
THR = {1: 0.04, 2: 0.06, 3: 0.08}
LIQ_MIN = 50e6
PRE_MIN = 10e6                                                   # предварительный отбор по обороту дня (медиана 20 дн. ≥ 50 млн проверяется дальше)
STALE_DAYS = 4                                                   # последний торговый день старше — данные устарели, сводка не строится
XCHK = 0.01                                                      # расхождение цены закрытия свечи и официальной цены биржи > 1% — идея исключается
FAIL_SHARE = 0.10                                                # не загрузилось > 10% бумаг — сводка помечается неполной
# Расписание фондового рынка Мосбиржи с 14.09.2026 (сообщение биржи от 14.08.2026, moex.com/n103379; сверено по finuslugi.ru 01.12.2026):
SCHEDULE = ("утренняя сессия 06:50–09:00 (аукцион открытия 06:50–07:00), основная 09:00–19:00, вечерняя 19:00–23:50; "
            "выходные дни 09:50–19:00")
# Заседания Банка России по ключевой ставке — cbr.ru/DKP/cal_mp (проверено 01.12.2026); пресс-релиз в 13:30 МСК.
CBR_VERIFIED = ["2026-02-13", "2026-03-20", "2026-04-24", "2026-06-19", "2026-07-24", "2026-09-11", "2026-10-23", "2026-12-18",
                "2027-02-12", "2027-03-19", "2027-04-30", "2027-06-11", "2027-07-30", "2027-09-10", "2027-10-22", "2027-12-17"]
MANUAL_URL = "https://claude.ai/artifact/KVdmZF33esoYwGzBJTB832"
MCAP_DEFAULT = 100000.0
HIST_DAYS = 45
try:
    SEC_OF = json.load(open(os.path.join(HERE, "..", "impact.json"), encoding="utf-8"))["secOf"]
except Exception:  # noqa: BLE001
    SEC_OF = {}
SEC_RU = {"bank": "банки", "oil": "нефтегаз", "metal": "металлурги", "retail": "ритейл", "tech": "IT и связь", "power": "энергетика",
          "chem": "химия", "devel": "девелоперы", "transport": "транспорт", "consumer": "потребсектор", "industry": "машиностроение"}
SEC_IX = {"bank": "MOEXFN", "oil": "MOEXOG", "metal": "MOEXMM", "retail": "MOEXCN", "consumer": "MOEXCN", "tech": "MOEXIT",
          "power": "MOEXEU", "chem": "MOEXCH", "devel": "MOEXRE", "transport": "MOEXTN"}
SEC_IX_RU = {"MOEXFN": "финансы", "MOEXOG": "нефть и газ", "MOEXMM": "металлы и добыча", "MOEXCN": "потребительский", "MOEXIT": "IT",
             "MOEXEU": "электроэнергетика", "MOEXCH": "химия", "MOEXRE": "недвижимость", "MOEXTN": "транспорт", "MOEXTL": "телеком"}
WD_RU = ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"]
TREND_RU = {1: "вверх", -1: "вниз", 0: "боковик"}
_RUN = {"busy": False}


def _cbr_days():
    try:
        src = open(os.path.join(HERE, "jobs.py"), encoding="utf-8").read()
        return ast.literal_eval(re.search(r"^CBR_DAYS = (\[.*?\])", src, re.M).group(1))
    except Exception:  # noqa: BLE001
        return []


CBR_DAYS = sorted(set(CBR_VERIFIED) | {d for d in _cbr_days() if d > CBR_VERIFIED[-1]})   # проверенный календарь ЦБ; дальше — jobs.py


def msk_now():
    return dt.datetime.utcnow() + dt.timedelta(hours=3)


def money(x):
    return f"{x:,.0f}".replace(",", " ") + " ₽"


def mln(x):
    return (f"{x / 1e9:.1f} млрд ₽" if x >= 1e9 else f"{x / 1e6:.0f} млн ₽").replace(".", ",")


def px(x):
    if x is None:
        return "—"
    d = 2 if x >= 10 else (3 if x >= 1 else 5)
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


def pct(x, d=1, sign=True):
    if x is None:
        return "—"
    return (f"{x * 100:+.{d}f}%" if sign else f"{x * 100:.{d}f}%").replace(".", ",")


def ddmm(s):
    return f"{s[8:10]}.{s[5:7]}"


def add_wd(d, n):
    """Дата через n будних дней после d (праздники биржи не учитываются — оценка срока)."""
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def next_wd(d):
    return add_wd(d, 1)


def wd_between(d0, d1):
    n, d = 0, d0
    while d < d1:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


# ---------------------------------------------------------------- данные (отдельными функциями — тесты подменяют их)
def fetch_securities():
    """{SECID: dict(name, lot, last, prev, status)} — акции TQBR (без фондов); цена — в реальном времени при ALGOPACK."""
    js = iss("engines/stock/markets/shares/boards/TQBR/securities.json",
             **{"iss.only": "securities,marketdata", "securities.columns": "SECID,SHORTNAME,LOTSIZE,INSTRID,STATUS,PREVPRICE,PREVLEGALCLOSEPRICE,PREVDATE",
                "marketdata.columns": "SECID,LAST,TRADINGSTATUS,VALTODAY,LCLOSEPRICE,SYSTIME"})
    md = {r["SECID"]: r for r in table(js, "marketdata")}
    out = {}
    for r in table(js, "securities"):
        if (r.get("INSTRID") or "EQIN") != "EQIN" or (r.get("STATUS") or "A") != "A":
            continue
        m = md.get(r["SECID"]) or {}
        out[r["SECID"]] = dict(name=r.get("SHORTNAME") or r["SECID"], lot=int(r.get("LOTSIZE") or 1), last=m.get("LAST"),
                               prev=r.get("PREVPRICE"), status=m.get("TRADINGSTATUS"), val=float(m.get("VALTODAY") or 0),
                               prev_close=r.get("PREVLEGALCLOSEPRICE"), prev_date=r.get("PREVDATE"), lclose=m.get("LCLOSEPRICE"),
                               systime=m.get("SYSTIME"))
    return out


def fetch_day_values(day):
    """{SECID: оборот ₽} за торговый день day (история ISS)."""
    out, start = {}, 0
    while True:
        js = iss("history/engines/stock/markets/shares/boards/TQBR/securities.json",
                 **{"date": day, "start": start, "history.columns": "SECID,VALUE"})
        rows = table(js, "history")
        for r in rows:
            out[r["SECID"]] = float(r.get("VALUE") or 0)
        if len(rows) < 100:
            break
        start += len(rows)
    return out


def fetch_bars(t):
    return share_candles(t, 420)


def fetch_index(t="IMOEX"):
    return index_candles(t, 420)


def fetch_fx():
    return currency_candles("CNYRUB_TOM", 120)


def fetch_brent():
    return fut_continuous("BR", 120)


def fetch_macro():
    """Курс доллара ЦБ за 20 торговых дней и ключевая ставка за 90 дней — те же определения, что в №37–38 (idea_scan.macro_regime)."""
    import idea_scan as IS
    return IS.macro_regime()


def fetch_anom(target):
    """Прогноз аномалий модели бота на день target (anom_next.json / anom_today.json) → {тикер: {p_y, p_dir_up}} или {}."""
    for base in (None, os.path.join(NEWS_STATE, "channel"), os.environ.get("CHANNEL_STATE_DIR")):
        if base is False:
            continue
        for name in ("anom_next.json", "anom_today.json"):
            try:
                cur = load_json(name, {}, base)
            except Exception:  # noqa: BLE001
                continue
            if cur.get("date") == target and cur.get("rows"):
                return {t: r for t, r in cur["rows"].items() if r.get("p_y") is not None}
    return {}


def fetch_divs():
    """Объявленные дивиденды (dohod.ru, кэш на день). Пустой ответ при ошибке источника не отличим от «выплат нет» — поэтому
    отдельно проверяется, что сегодняшний кэш действительно записан."""
    import divs
    rows = divs.upcoming(45)
    c = load_json("div_upcoming.json", {})
    if c.get("date") != dt.date.today().isoformat():
        raise RuntimeError("dohod.ru: список выплат не получен")
    return rows


def ex_between(t, d0, d1):
    import divs
    return divs.ex_between(t, d0, d1)


def ex_dates(day):
    import divs
    return divs.ex_dates(day)


def is_ex_day(t, day):
    return t in ex_dates(day)


def news_guard(t):
    """Событийная защита сигналов бота (idea_scan.event_guard) → (block, причина, данные устарели)."""
    try:
        import idea_scan as IS
        g = IS.event_guard(t)
        why = ", ".join(sorted({nm for nm, _ in g.get("hits") or []}))
        return bool(g.get("hits")), why, bool(g.get("stale"))
    except Exception as e:  # noqa: BLE001
        log("сводка ручной торговли, новости:", e)
        return False, "", True


def realtime_state():
    """Котировки: реальное время (ALGOPACK) или бесплатный ISS с задержкой 15 минут."""
    try:
        import common as C
        if not (os.environ.get("ALGOPACK_TOKEN") or "").strip():
            return "задержка 15 мин (нет ALGOPACK)"
        if time.time() < C._apim_until():
            return "задержка 15 мин (ALGOPACK временно недоступен)"
        return "реальное время (ALGOPACK)" if C._APIM.get("said") else "ALGOPACK — нет ответа, возможна задержка 15 мин"
    except Exception:  # noqa: BLE001
        return "неизвестно"


def traded_today(today):
    """Сегодня торговый день: у SBER есть дневная свеча с сегодняшней датой."""
    B = share_candles("SBER", 5)
    return bool(B) and B[-1]["t"][:10] == today


# ---------------------------------------------------------------- расчёт
def _rets(c):
    return [c[i] / c[i - 1] - 1 for i in range(1, len(c))]


def trend_of(c):
    """+1: цена > EMA 50 > EMA 200; −1: цена < EMA 50 < EMA 200; 0 — иначе (как в недельном обзоре паблика)."""
    if len(c) < 60:
        return 0
    e50, e200 = ema(c, 50)[-1], ema(c, min(200, len(c)))[-1]
    return 1 if c[-1] > e50 > e200 else (-1 if c[-1] < e50 < e200 else 0)


def series_stats(B):
    c = [b["c"] for b in B]
    if len(c) < 23:
        return None
    hi = max(c[-250:])
    r = _rets(c[-21:])
    return dict(close=c[-1], day=c[-1] / c[-2] - 1, week=c[-1] / c[-6] - 1, month=c[-1] / c[-22] - 1,
                m3=c[-1] / c[-64] - 1 if len(c) >= 64 else None, trend=trend_of(c), dd=c[-1] / hi - 1,
                vol20=S.pstdev(r) * 252 ** 0.5 if len(r) > 5 else None, d=B[-1]["t"][:10])


def beta_1y(B, ixc):
    pairs = []
    for p, b in zip(B[-251:], B[-250:]):
        a0, a1 = ixc.get(p["t"][:10]), ixc.get(b["t"][:10])
        if a0 and a1 and p["c"] > 0:
            pairs.append((b["c"] / p["c"] - 1, a1 / a0 - 1))
    if len(pairs) < 120:
        return None
    mx, my = S.mean(x for _, x in pairs), S.mean(y for y, _ in pairs)
    var = sum((x - mx) ** 2 for _, x in pairs)
    return sum((y - my) * (x - mx) for y, x in pairs) / var if var > 0 else None


def size_plan(cap, entry, stop, beta, lot, med20):
    """Размер по Части 4: риск 0,5% капитала / (вход − стоп) × min(1, 1/β) при β > 1,3; целыми лотами, без плеча."""
    per = abs(entry - stop)
    if per <= 0 or entry <= 0:
        return dict(lots=0, qty=0, pos=0.0, risk=0.0, note="стоп не задан")
    k = min(1.0, 1 / beta) if beta and beta > 1.3 else 1.0
    q = cap * RISK / per * k
    lots = int(q // lot)
    lots = min(lots, int(cap // (entry * lot)))
    qty = lots * lot
    pos = qty * entry
    note = []
    if lots == 0:
        note.append(f"1 лот ({lot} шт.) даёт риск {money(lot * per)} — больше 0,5% капитала; сделку пропустить или поднять капитал")
    if k < 1:
        note.append(f"бета {beta:.2f} — размер ×{k:.2f}".replace(".", ","))
    if med20 and pos > 0.01 * med20:
        note.append(f"заявка {pos / med20:.1%} дневного оборота — больше 1%".replace(".", ","))
    return dict(lots=lots, qty=qty, pos=pos, risk=qty * per, note="; ".join(note))


def _safe(fn, *a, what=""):
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        log(f"сводка ручной торговли, {what}:", e)
        return None


def background(IXall, d, mode, today, plan_day, breadth, sec_bars):
    """Фон рынка (Часть 8 мануала): только факты, план сделки не меняется."""
    IX = [b for b in IXall if b["t"][:10] <= d]
    ix = series_stats(IX)
    ixc = [b["c"] for b in IX]
    vols = [S.pstdev(_rets(ixc[i - 20:i])) * 252 ** 0.5 for i in range(len(ixc) - 250, len(ixc) + 1) if i >= 21]
    ix["vol_med"] = S.median(vols) if vols else None
    v = [b.get("v") or 0 for b in IX]
    ix["val"] = v[-1] / S.mean(v[-21:-1]) if len(v) > 21 and S.mean(v[-21:-1]) > 0 else None
    today_ix = None
    if mode == "morning" and IXall and IXall[-1]["t"][:10] == today:
        today_ix = IXall[-1]["c"] / ix["close"] - 1
    rvi = _safe(lambda: [b for b in fetch_index("RVI") if b["t"][:10] <= d], what="RVI")
    rv = None
    if rvi and len(rvi) > 60:
        rc = [b["c"] for b in rvi]
        rv = dict(last=rc[-1], pctl=sum(1 for x in rc[-250:] if x <= rc[-1]) / len(rc[-250:]), day=rc[-1] - rc[-2], d=rvi[-1]["t"][:10])
    sectors = []
    for code, B in (sec_bars or {}).items():
        st = series_stats([b for b in B if b["t"][:10] <= d]) if B else None
        if st and st["d"] == d:
            st.update(code=code, name=SEC_IX_RU.get(code, code), rel1m=st["month"] - ix["month"])
            sectors.append(st)
    sectors.sort(key=lambda s: -s["rel1m"])
    sec_miss = sorted(set(SEC_IX_RU) - {z["code"] for z in sectors})
    fx = _safe(fetch_fx, what="юань")
    fxs = series_stats([b for b in fx if b["t"][:10] <= d]) if fx else None
    br = _safe(fetch_brent, what="нефть")
    brs = series_stats([b for b in br if b["t"][:10] <= d]) if br else None
    macro = _safe(fetch_macro, what="ЦБ") or {}
    nxt = next((x for x in CBR_DAYS if x >= today), None)
    cbr = dict(day=nxt, wd=wd_between(dt.date.fromisoformat(today), dt.date.fromisoformat(nxt)) if nxt else None)
    anom = _safe(fetch_anom, plan_day, what="прогноз аномалий") or {}
    return dict(ix=ix, today_ix=today_ix, rvi=rv, breadth=breadth, sectors=sectors, sec_miss=sec_miss, fx=fxs, brent=brs, macro=macro, cbr=cbr, anom=anom)


def news_state():
    """Возраст данных новостного бота (часы) или None."""
    try:
        import idea_scan as IS
        return IS.news_age()
    except Exception:  # noqa: BLE001
        return None


def quality(R, Q, cands_n):
    """Таблица «Данные: источник, дата, статус» и итог полноты (требования к информации: полнота, достоверность, актуальность)."""
    bg, d, eve = R["bg"], R["d"], R["mode"] == "evening"
    rows = []

    def row(name, asof, ok, note=""):
        rows.append((name, asof, "✓" if ok is True else ("!" if ok is None else "✗"), note))
    row("Котировки и обороты акций (Мосбиржа ISS)", "сейчас", True, realtime_state())
    n_bad = len(Q["fail"]) + len(Q["nocandle"])
    row("Дневные свечи акций (ISS, поправка на сплиты)", ddmm(d), n_bad <= FAIL_SHARE * max(cands_n, 1) or None,
        f"проверено {cands_n}; не загрузилось {len(Q['fail'])}" + (f" ({', '.join(Q['fail'][:6])})" if Q["fail"] else "")
        + f"; без свечи за {ddmm(d)}: {len(Q['nocandle'])}" + (f" ({', '.join(Q['nocandle'][:6])})" if Q["nocandle"] else ""))
    if eve:
        row("Официальная цена закрытия основной сессии", ddmm(d), True if not Q["lclose_miss"] else None,
            f"взята для {Q['lclose_ok']} бумаг; цена дня с вечерней сессией будет в утренней сводке, она пересчитает идеи" + (f"; нет у {Q['lclose_miss']} — взята последняя сделка (может включать вечернюю сессию)" if Q["lclose_miss"] else ""))
    else:
        row("Сверка закрытия свечи с последней сделкой дня (биржа)", ddmm(d), not Q["xchk"],
            "расхождений > 1% нет" if not Q["xchk"] else f"расходится: {', '.join(Q['xchk'][:8])} — идеи по ним не выдаются")
    row("Индекс IMOEX", ddmm(bg["ix"]["d"]), bg["ix"]["d"] == d)
    row("Отраслевые индексы", ddmm(d), not bg["sec_miss"] or None, f"нет данных: {', '.join(bg['sec_miss'])}" if bg["sec_miss"] else "все 10")
    for nm, key in (("Индекс волатильности RVI", "rvi"), ("Юань/рубль (CNYRUB_TOM)", "fx"), ("Нефть Brent (фьючерс FORTS)", "brent")):
        z = bg.get(key)
        row(nm, ddmm(z["d"]) if z else "—", (z["d"] == d or None) if z else False, "" if not z or z["d"] == d else "данные отстают от дня сводки")
    m = bg.get("macro") or {}
    m_ok = ("rate" in m and "usd20" in m) and (True if not (m.get("usd_age") or m.get("rate_age")) else None)
    row("Курс доллара и ключевая ставка (cbr.ru)", ddmm(m["usd_on"]) if m.get("usd_on") else "—", m_ok if m_ok is not False else False,
        ("сохранённая копия: курс " + str(m.get("usd_age")) + " дн., ставка " + str(m.get("rate_age")) + " дн." if (m.get("usd_age") or m.get("rate_age")) else ""))
    row("Даты заседаний ЦБ", "проверено 01.12.2026", True, "cbr.ru/DKP/cal_mp; пресс-релиз 13:30 МСК")
    row("Объявленные дивиденды (dohod.ru)", "сегодня" if Q["divs_ok"] else "—", Q["divs_ok"],
        "доходность пересчитана от цены закрытия" if Q["divs_ok"] else "Т3 и отсечки внутри срока не проверены")
    age = news_state()
    row("Новости для событийной защиты (новостной бот)", (f"{age:.0f} ч назад" if age is not None else "—"),
        (age is not None and age <= 6) or (None if age is not None else False), "" if age is not None and age <= 6 else "проверьте новости по бумаге вручную")
    row("Прогноз аномалий модели бота", ddmm(R["plan"]) if bg["anom"] else "—", bool(bg["anom"]) or None,
        "" if bg["anom"] else ("вечером строится после закрытия вечерней сессии" if eve else "прогноза на сегодня нет"))
    row("Расписание торгов", "с 14.09.2026", True, SCHEDULE)
    gaps = [r_[0] for r_ in rows if r_[2] == "✗"] + [r_[0] for r_ in rows if r_[2] == "!" and r_[0].startswith(("Дневные", "Объявленные", "Новости", "Официальная"))]
    return rows, gaps


def scan(cap, today=None, mode="morning", hist=None):
    """→ dict для PDF. mode: 'morning' — по закрытию вчера, план на сегодня; 'evening' — по закрытию сегодня, план на завтра.
    hist — идеи прошлых сводок (для сроков и стопов), из состояния бота."""
    today = today or msk_now().date().isoformat()
    T = dt.date.fromisoformat(today)
    IXall = fetch_index()
    if mode == "evening":
        IX = [b for b in IXall if b["t"][:10] <= today]
        if not IX or IX[-1]["t"][:10] != today:
            raise RuntimeError("сегодня по IMOEX торгов нет — вечерняя сводка не строится")
        plan = next_wd(T)
    else:
        IX = [b for b in IXall if b["t"][:10] < today]
        plan = T
    if len(IX) < 30:
        raise RuntimeError("нет дневных свечей IMOEX")
    P = plan.isoformat()
    d = IX[-1]["t"][:10]
    if (T - dt.date.fromisoformat(d)).days > STALE_DAYS:
        raise RuntimeError(f"последняя свеча IMOEX за {ddmm(d)} — данные устарели, сводка не строится")
    Q = dict(src=[], warn=[], fail=[], nocandle=[], xchk=[], lclose_ok=0, lclose_miss=0, divs_ok=True)
    ixc = {b["t"][:10]: b["c"] for b in IX}
    ixs = [b["c"] for b in IX]
    ix_day = ixs[-1] / ixs[-2] - 1
    shock = ix_day <= -0.03
    secs = fetch_securities()
    vals = fetch_day_values(d) if d < today else {}
    if not vals:          # история ISS за сегодняшний день появляется только после закрытия торгов — берём оборот дня из котировок
        vals = {t: s_.get("val") or 0 for t, s_ in secs.items()}
    cands = sorted((t for t in secs if vals.get(t, 0) >= PRE_MIN), key=lambda t: -vals.get(t, 0))
    try:
        dv = {r["t"]: r for r in fetch_divs() if r.get("declared")}
    except Exception as e:  # noqa: BLE001
        log("сводка ручной торговли, дивиденды:", e)
        dv = {}
        Q["divs_ok"] = False
        Q["warn"].append("дивиденды dohod.ru не получены — триггер Т3 и отсечки внутри срока не проверены")
    ideas, watch, rej, movers = [], [], [], []
    news_stale = None
    up = above = nb = 0
    for t in cands:
        try:
            B = [b for b in fetch_bars(t) if b["t"][:10] <= d]
        except Exception as e:  # noqa: BLE001
            log("сводка ручной торговли, свечи", t, e)
            Q["fail"].append(t)
            continue
        if not B or B[-1]["t"][:10] != d:
            Q["nocandle"].append(t)
            continue
        if len(B) < 60:
            continue
        info = secs[t]
        if mode == "evening":
            # вечером свеча дня содержит и сделки вечерней сессии (с 19:00) — берём официальную цену закрытия основной сессии
            lc = info.get("lclose")
            if lc:
                B = B[:-1] + [dict(B[-1], c=float(lc), h=max(B[-1]["h"], float(lc)), l=min(B[-1]["l"], float(lc)))]
                Q["lclose_ok"] += 1
            else:
                Q["lclose_miss"] += 1
        xbad = ""
        # свеча дня закрывается последней сделкой (с вечерней сессией) — сверяем с ценой последней сделки дня по данным биржи (PREVPRICE),
        # а не с официальной ценой закрытия основной сессии (она по определению другая)
        if mode == "morning" and info.get("prev") and str(info.get("prev_date") or "")[:10] == d:
            pc_ = float(info["prev"])
            if pc_ > 0 and abs(B[-1]["c"] / pc_ - 1) > XCHK:
                xbad = f"данные не сошлись: закрытие свечи {px(B[-1]['c'])}, последняя сделка дня по данным биржи {px(pc_)}"
                Q["xchk"].append(t)
        c = [b["c"] for b in B]
        nb += 1
        up += c[-1] > c[-2]
        above += c[-1] > ema(c, 50)[-1]
        if mode == "morning" and info.get("last") and c[-1] > 0:
            movers.append((t, info["name"], info["last"] / c[-1] - 1, vals.get(t, 0)))
        if len(B) < 130:
            continue
        med20 = S.median(b["v"] for b in B[-20:])
        tier = 1 if med20 >= 1e9 else (2 if med20 >= 1e8 else 3)
        a = atr(B, 14) or 0.0
        beta = beta_1y(B, ixc)
        last = info.get("last")
        sk = SEC_OF.get(t, "")
        base = dict(t=t, name=info["name"], sec=SEC_RU.get(sk, "—"), sk=sk, tier=tier, med20=med20, atr=a, beta=beta, last=last, close=c[-1],
                    trend=trend_of(c), xbad=xbad)
        hits = []
        if len(c) >= 62:
            rel = (c[-1] / c[-2] - 1) - ix_day
            sd60 = S.pstdev(_rets(c[-62:-1]))
            thr = max(THR[tier], 3 * sd60)
            if rel <= -thr:
                lim = c[-1]
                hits.append(dict(trig="Т1", sig=f"к IMOEX {pct(rel)} при пороге {pct(thr, 1, False)} (эшелон {tier}: {pct(THR[tier], 0, False)}, 3σ {pct(3 * sd60, 1, False)})",
                                 lim=lim, stop=min(lim - 3 * a, B[-1]["l"] - 0.5 * a), hold=5, exit_=f"закрытие 5-го торгового дня после входа (≈{ddmm(add_wd(plan, 5).isoformat())}); без тейка",
                                 entry=f"лимитной заявкой {ddmm(P)}, до конца дня",
                                 kill="новость о делистинге/допэмиссии/отмене дивидендов → выйти на открытии; лимит не исполнился до конца дня → сделки нет",
                                 forbid=("рынок: IMOEX за день " + pct(ix_day) + " (хуже −3%) — Т1 не работает") if shock else
                                 (f"{ddmm(d)} — дивидендная отсечка бумаги: гэп, а не паника") if is_ex_day(t, d) else ""))
        if len(c) >= 252 and ixc.get(B[-127]["t"][:10]):
            hi = max(c[-251:-1])
            r6 = c[-1] / c[-127] - 1
            ix6 = ixs[-1] / ixc[B[-127]["t"][:10]] - 1
            v_ok = B[-1]["v"] > S.mean(b["v"] for b in B[-21:-1])
            if c[-1] >= 0.95 * hi and r6 > ix6 and v_ok:
                sig = f"закрытие {pct(c[-1] / hi - 1)} к максимуму 52 нед. ({px(hi)}); 6 мес. {pct(r6, 0)} против IMOEX {pct(ix6, 0)}; оборот выше среднего 20 дн."
                if c[-1] >= 0.99 * hi:
                    lim = c[-1] * 1.005
                    hits.append(dict(trig="Т2", sig=sig, lim=lim, stop=min(lim - 3 * a, hi - 0.5 * a), hold=20,
                                     exit_="без тейка; трейлинг: максимум закрытия − 3 ATR (сейчас " + px(c[-1] - 3 * a) + "), проверка раз в день по закрытию",
                                     entry=(f"лимит в аукцион открытия {ddmm(P)} 06:50–07:00" if mode == "evening" else "лимитной заявкой сегодня (аукцион 07:00 уже прошёл)"),
                                     kill="дневное закрытие ниже прежнего максимума " + px(hi) + " в первые дни → пробой не подтверждён, выйти",
                                     forbid="цена " + px(last) + " уже выше лимита " + px(lim) + " — догонять нельзя, пропуск" if mode == "morning" and last and last > lim else ""))
                else:
                    watch.append(dict(base, trig="Т2", why=sig + " — ждать закрытия у/выше максимума"))
        r = dv.get(t)
        if r and r.get("amount") and c[-1] > 0:
            y_src = r.get("yld")
            r = dict(r, yld=float(r["amount"]) / c[-1], y_src=y_src)          # доходность пересчитана от цены закрытия d
        if r and (r.get("yld") or 0) >= 0.05 and r.get("last_buy"):
            lb = dt.date.fromisoformat(r["last_buy"])
            n = wd_between(plan, lb)
            if 10 <= n <= 20:
                lim = c[-1]
                ysrc = (f"; dohod.ru: {pct(r['y_src'], 1, False)}" if r.get("y_src") and abs(r["y_src"] - r["yld"]) > 0.015 else "")
                hits.append(dict(trig="Т3", sig=f"дивиденд {px(r['amount'])} ₽ ({pct(r['yld'], 1, False)} к закрытию {ddmm(d)}{ysrc}; объявлен — dohod.ru), {html.escape(r.get('period') or '')}; последний день с правом {lb.strftime('%d.%m')} (через ≈{n} торг. дн.)",
                                 lim=lim, stop=lim - 3 * a, hold=n, exit_=f"закрытие {lb.strftime('%d.%m')} (последний день с правом), гэп не ловим",
                                 entry=f"лимитной заявкой {ddmm(P)}", lb=lb.isoformat(),
                                 kill="совет директоров/ГОСА отменили или снизили дивиденд → выйти на открытии", forbid=""))
            elif 20 < n <= 30:
                watch.append(dict(base, trig="Т3", why=f"дивиденд {pct(r['yld'], 1, False)}, последний день с правом через {n} торг. дн. — окно 10–20 дн. ещё не открылось"))
        for h in hits:
            x = dict(base, **h)
            if x["xbad"]:
                rej.append(dict(x, why=x["xbad"] + " — идея не выдаётся до сверки"))
                continue
            if med20 < LIQ_MIN:
                rej.append(dict(x, why=f"ликвидность: медиана оборота за 20 дн. {mln(med20)} < 50 млн ₽"))
                continue
            blk, why, stale = news_guard(t)
            news_stale = stale if news_stale is None else (news_stale or stale)
            if blk:
                rej.append(dict(x, why=f"новостной фильтр: {why}"))
                continue
            if x["forbid"]:
                rej.append(dict(x, why=x["forbid"]))
                continue
            notes = []
            hz = add_wd(plan, x["hold"])
            ex = [e for e in (ex_between(t, d, hz.isoformat()) or []) if x["trig"] != "Т3"]
            if ex:
                notes.append(f"отсечка {ddmm(ex[0][0])} внутри срока — гэп ≈ дивиденд; не открывать или учесть в стопе")
            sz = size_plan(cap, x["lim"], x["stop"], beta, info["lot"], med20)
            if sz["note"]:
                notes.append(sz["note"])
            if mode == "morning" and x["trig"] in ("Т1", "Т3") and last and last > x["lim"] * 1.01:
                notes.append(f"сейчас {px(last)} — выше лимита; ждать лимит, не догонять")
            x.update(size=sz, notes=notes, exit_day=(x.get("lb") or (add_wd(plan, 5).isoformat() if x["trig"] == "Т1" else "")))
            ideas.append(x)
    order = {"Т1": 0, "Т2": 1, "Т3": 2}
    ideas.sort(key=lambda x: (order[x["trig"]], -x["med20"]))
    secs_n = {}
    for x in ideas:
        secs_n[x["sec"]] = secs_n.get(x["sec"], 0) + 1
    for x in ideas:
        if x["sec"] != "—" and secs_n[x["sec"]] > 2:
            x["notes"].append(f"в секторе «{x['sec']}» {secs_n[x['sec']]} идеи — не больше 2 позиций в одном секторе")
    need = sorted({SEC_IX[x["sk"]] for x in ideas + watch if x.get("sk") in SEC_IX} | set(SEC_IX_RU))
    sec_bars = {}
    for code in need:
        B = _safe(fetch_index, code, what=f"индекс {code}")
        if B:
            sec_bars[code] = B
    bg = background(IXall, d, mode, today, P, dict(n=nb, up=up / nb if nb else None, above=above / nb if nb else None), sec_bars)
    for x in ideas + watch:
        s = next((z for z in bg["sectors"] if z["code"] == SEC_IX.get(x.get("sk"))), None)
        x["bgline"] = (f"сектор {s['name']}: тренд {TREND_RU[s['trend']]}, за мес. {pct(s['rel1m'])} к IMOEX" if s else "сектор: нет индекса")
        x["bgline"] += f"; бумага: тренд {TREND_RU[x['trend']]}; IMOEX: тренд {TREND_RU[bg['ix']['trend']]}"
    movers.sort(key=lambda z: -z[2])
    events = day_events(P, dv, ideas, watch)
    past = past_ideas(hist or [], P, d, mode)
    R = dict(today=today, plan=P, mode=mode, d=d, cap=cap, shock=shock, ix_day=ix_day, ideas=ideas, watch=watch, rejected=rej,
             scanned=len(cands), risk_sum=sum(x["size"]["risk"] for x in ideas), news_stale=news_stale, bg=bg, events=events, past=past,
             movers=(movers[:5], movers[-5:][::-1]) if len(movers) >= 10 else ([], []))
    R["quality"], R["gaps"] = quality(R, Q, len(cands))
    R["advice"] = advice(R)
    return R


def day_events(P, dv, ideas, watch):
    """События дня плана P: отсечки (гэп), последние дни с правом, заседание ЦБ."""
    ev = []
    if P in CBR_DAYS:
        ev.append(f"заседание ЦБ по ключевой ставке — решение обычно в 13:30 МСК; сильные движения рынка и банков вероятны")
    ex = _safe(ex_dates, P, what="отсечки") or {}
    names = {x["t"] for x in ideas + watch}
    for t, r in sorted(ex.items()):
        ev.append(f"дивидендная отсечка {t}" + (f" ({pct(r['yld'], 1, False)})" if r.get("yld") else "") + ": цена откроется ниже примерно на дивиденд"
                  + (" — бумага есть в сводке" if t in names else ""))
    for t, r in sorted(dv.items()):
        if r.get("last_buy") == P:
            ev.append(f"последний день с правом на дивиденд {t} ({pct(r.get('yld'), 1, False)}) — выход по Т3 на закрытии")
    return ev


def past_ideas(hist, P, d, mode):
    """Идеи прошлых сводок: срок истекает в день плана, стоп задет на закрытии d (если вы входили), трейлинг Т2."""
    out = []
    seen = set()
    for h in sorted(hist, key=lambda z: z.get("day", "")):
        k = (h["trig"], h["t"], h.get("d"))
        if k in seen or h.get("d", "") >= d:
            continue
        seen.add(k)
        try:
            B = [b for b in fetch_bars(h["t"]) if h.get("d", "") < b["t"][:10] <= d]
        except Exception:  # noqa: BLE001
            continue
        if not B:
            continue
        lo = min(b["l"] for b in B)
        if lo > h["lim"] and h["trig"] != "Т2":
            continue                                           # лимит не исполнялся — позиции по плану нет
        c = B[-1]["c"]
        st = []
        if c <= h["stop"]:
            st.append(f"закрытие {ddmm(d)} {px(c)} ниже стопа {px(h['stop'])} — если позиция есть, выход по плану")
        if h.get("exit_day") == P:
            st.append(f"срок истекает: выход на закрытии {ddmm(P)}")
        if h["trig"] == "Т2":
            a = h.get("atr") or 0
            tr = max(b["c"] for b in B) - 3 * a
            st.append(f"трейлинг сейчас {px(max(tr, h['stop']))}")
        if st:
            out.append(dict(h, last=c, res=c / h["lim"] - 1, st="; ".join(st)))
    return out


def advice(R):
    """«На что обратить внимание» — правила мануала и факты фона; новых правил не вводит."""
    A, bg = [], R["bg"]
    if R.get("gaps"):
        A.append("Сводка неполная: " + "; ".join(R["gaps"]) + ". Перед заявкой проверьте эти данные вручную (раздел «Данные и источники»).")
    P = ddmm(R["plan"])
    t1 = [x["t"] for x in R["ideas"] if x["trig"] == "Т1"]
    t2 = [x["t"] for x in R["ideas"] if x["trig"] == "Т2"]
    if R["mode"] == "evening" and t2:
        A.append(f"Импульс ({', '.join(t2)}): заявку ставить в аукцион открытия утренней сессии {P} 06:50–07:00 лимитом из таблицы; утром не переставлять выше.")
    if t1:
        A.append(f"Выкуп паники ({', '.join(t1)}): лимит действует только {P}; не исполнился — сделки нет.")
    if R["shock"]:
        A.append(f"IMOEX за {ddmm(R['d'])} {pct(R['ix_day'])}: шоковый день — Т1 по правилам запрещён; новые покупки не ускорять.")
    if R["risk_sum"] > R["cap"] * MAX_OPEN_RISK:
        A.append(f"Суммарный риск идей {money(R['risk_sum'])} больше 3% капитала — брать не все, приоритет Т1, затем по обороту.")
    c = bg["cbr"]
    if c.get("day") and c["wd"] is not None and c["wd"] <= 2:
        A.append(f"Заседание ЦБ {ddmm(c['day'])} (через {c['wd']} торг. дн.): событийный риск — размер не увеличивать, стопы не сдвигать ближе.")
    for e in R["events"]:
        if "отсечка" in e and "есть в сводке" in e:
            A.append("Гэп: " + e + ".")
    rv = bg.get("rvi")
    if rv and rv["pctl"] >= 0.8:
        A.append(f"Волатильность высокая (RVI {px(rv['last'])}, выше {rv['pctl']:.0%} дней года): стопы по ATR шире — размер позиций сам меньше; не уменьшать стоп ради размера.")
    m = bg.get("macro") or {}
    if m.get("stress"):
        A.append("Режим ЦБ «стресс» (слабый рубль или рост ставки за 90 дней): по №37–38 он важен для шортов F4 бота; для покупок мануала не учитывается.")
    if bg["ix"]["trend"] == -1:
        A.append("IMOEX в нисходящем тренде (ниже EMA 50 и EMA 200): импульсных идей обычно мало; правила мануала это не меняет — фильтр по тренду не проверен.")
    for p in R["past"]:
        A.append(f"{p['trig']} {p['t']} (идея от {ddmm(p['d'])}): {p['st']}.")
    if R["news_stale"]:
        A.append("Данные новостного бота устарели — перед заявкой проверьте новости по бумаге вручную.")
    if not R["ideas"]:
        A.append("Идей нет — сделок нет. Не искать замену вне правил.")
    A.append("Позиции проверять раз в день, после закрытия. После 3 убытков подряд или −1,5% капитала за день — новых входов нет до следующей недели.")
    return A


# ---------------------------------------------------------------- PDF
def build_pdf(R, path=None, made_at=None):
    import matplotlib
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    fdir = os.path.join(matplotlib.get_data_path(), "fonts", "ttf")
    for nm, fn in (("DV", "DejaVuSans.ttf"), ("DVB", "DejaVuSans-Bold.ttf")):
        if nm not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(nm, os.path.join(fdir, fn)))
    NAVY, INK, MUTED, LINE, ZEBRA = (colors.HexColor(h) for h in ("#1a3d7c", "#1f2328", "#5b6270", "#c9ccd6", "#f5f6fa"))
    H1 = ParagraphStyle("h1", fontName="DVB", fontSize=16, leading=20, textColor=INK, spaceAfter=2)
    H2 = ParagraphStyle("h2", fontName="DVB", fontSize=12, leading=15, spaceBefore=10, spaceAfter=4, textColor=NAVY, keepWithNext=1)
    TX = ParagraphStyle("tx", fontName="DV", fontSize=8.8, leading=12, textColor=INK)
    SM = ParagraphStyle("sm", fontName="DV", fontSize=7.6, leading=10, textColor=MUTED)
    CL = ParagraphStyle("cl", fontName="DV", fontSize=7.4, leading=9.4, textColor=INK)
    CH = ParagraphStyle("ch", fontName="DVB", fontSize=7.4, leading=9.4, textColor=colors.white)
    page = landscape(A4)
    W = page[0] - 2.4 * cm
    T = dt.date.fromisoformat(R["today"])
    P = dt.date.fromisoformat(R["plan"])
    eve = R["mode"] == "evening"
    kind = "Вечерняя сводка" if eve else "Утренняя сводка"
    path = path or os.path.join(OUT, f"{'Vecher' if eve else 'Utro'}_{R['today']}.pdf")
    made_at = made_at or msk_now().strftime("%H:%M")
    bg = R["bg"]

    def tbl(rows, widths, head=True):
        data = [[Paragraph(str(v), CH if head and i == 0 else CL) for v in r] for i, r in enumerate(rows)]
        t = Table(data, colWidths=[W * w for w in widths], repeatRows=1 if head else 0)
        st = [("GRID", (0, 0), (-1, -1), 0.4, LINE), ("VALIGN", (0, 0), (-1, -1), "TOP"),
              ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]
        if head:
            st += [("BACKGROUND", (0, 0), (-1, 0), NAVY), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, ZEBRA])]
        t.setStyle(TableStyle(st))
        return t

    def footer(cv, doc):
        cv.saveState()
        cv.setFont("DV", 7)
        cv.setFillColor(MUTED)
        cv.drawString(1.2 * cm, 0.7 * cm, f"{kind} {T.strftime('%d.%m.%Y')} · правила: Мануал ручной торговли на MOEX · {DISCLAIMER}")
        cv.drawRightString(page[0] - 1.2 * cm, 0.7 * cm, f"стр. {doc.page}")
        cv.restoreState()

    doc = SimpleDocTemplate(path, pagesize=page, leftMargin=1.2 * cm, rightMargin=1.2 * cm, topMargin=1.1 * cm, bottomMargin=1.2 * cm,
                            title=f"{kind} {T.strftime('%d.%m.%Y')}", author="MOEX-бот")
    dd = ddmm(R["d"])
    nI = len(R["ideas"])
    title = (f"Вечерняя сводка {T.strftime('%d.%m.%Y')} — план на {P.strftime('%d.%m')}, {WD_RU[P.weekday()]}" if eve
             else f"Утренняя сводка ручной торговли — {T.strftime('%d.%m.%Y')}, {WD_RU[T.weekday()]}")
    E = [Paragraph(title, H1),
         Paragraph(f"Собрана в {made_at} МСК по закрытию {dd}" + (" (основная сессия; вечерняя ещё идёт)" if eve else "")
                   + f". Капитал для расчёта {money(R['cap'])} (/mcap), риск на сделку 0,5% = {money(R['cap'] * RISK)}, суммарный открытый риск "
                   f"не больше 3% = {money(R['cap'] * MAX_OPEN_RISK)}. Без маржинального плеча. Правила — "
                   f"<link href=\"{MANUAL_URL}\" color=\"#1a3d7c\">Мануал ручной торговли на MOEX</link>.", SM), Spacer(1, 4)]
    if nI:
        lead = f"Идей на {P.strftime('%d.%m')}: {nI} — " + ", ".join(f"{x['trig']} {x['t']}" for x in R["ideas"]) + f". Риск по всем вместе {money(R['risk_sum'])}"
        lead += " — больше 3% капитала: брать не все, сначала Т1." if R["risk_sum"] > R["cap"] * MAX_OPEN_RISK else "."
    else:
        lead = f"Идей на {P.strftime('%d.%m')} нет — это нормальный результат: сделка без триггера имеет только издержки."
    E.append(Paragraph(f"<b>{lead}</b>", TX))
    if R.get("gaps"):
        E.append(Paragraph("<font color='#b42318'><b>Сводка неполная:</b> " + "; ".join(R["gaps"]) + ". Подробности — раздел «Данные и источники»; "
                           "эти данные проверьте вручную перед заявкой.</font>", TX))

    # 1. на что обратить внимание
    E.append(Paragraph("1. На что обратить внимание " + ("завтра" if eve else "сегодня"), H2))
    for i, a in enumerate(R["advice"], 1):
        E.append(Paragraph(f"{i}. {a}", TX))
    if R["events"]:
        E.append(Spacer(1, 3))
        E.append(Paragraph(f"<b>События {P.strftime('%d.%m')}:</b> " + "; ".join(R["events"]) + ".", TX))

    # 2. идеи
    E.append(Paragraph(f"2. Идеи на {P.strftime('%d.%m')} — план сделки", H2))
    if nI:
        rows = [["Триггер, бумага", "Сигнал и фон", "Вход", "Стоп", "Выход", "Размер", "Отмена идеи (kill)", "Пометки"]]
        for x in R["ideas"]:
            s = x["size"]
            now_ = (f"<br/>сейчас {px(x['last'])} ({pct(x['last'] / x['close'] - 1)} к закрытию {dd})" if not eve and x.get("last") else "")
            rows.append([f"<b>{x['trig']} {x['t']}</b><br/>{html.escape(x['name'])}<br/>{x['sec']}; эшелон {x['tier']}; оборот {mln(x['med20'])}; β {('%.2f' % x['beta']).replace('.', ',') if x['beta'] else '—'}",
                         x["sig"] + f"<br/><font color='#5b6270'>Фон (справочно): {x['bgline']}</font>",
                         f"<b>{px(x['lim'])}</b><br/>{x['entry']}{now_}",
                         f"<b>{px(x['stop'])}</b><br/>{pct(x['stop'] / x['lim'] - 1)}; ATR {px(x['atr'])}",
                         x["exit_"],
                         (f"<b>{s['qty']} шт.</b> ({s['lots']} лот.)<br/>{money(s['pos'])}<br/>риск {money(s['risk'])}" if s["lots"] else "—"),
                         x["kill"], "; ".join(x["notes"]) or "—"])
        E.append(tbl(rows, [0.11, 0.2, 0.1, 0.08, 0.12, 0.09, 0.14, 0.16]))
    else:
        E.append(Paragraph("Ни одна бумага не прошла все условия триггеров и фильтров.", TX))

    if R["past"]:
        E.append(Paragraph("3. Идеи прошлых сводок: сроки, стопы, трейлинг (если вы входили по плану)", H2))
        rows = [["Идея", "От", "Лимит / стоп", "Закрытие " + dd, "Что сделать"]] + [
            [f"{p['trig']} {p['t']}", ddmm(p["d"]), f"{px(p['lim'])} / {px(p['stop'])}", f"{px(p['last'])} ({pct(p['res'])})", p["st"]] for p in R["past"]]
        E.append(tbl(rows, [0.1, 0.06, 0.14, 0.14, 0.56]))

    # 4. фон рынка
    E.append(Paragraph("4. Фон рынка (справочно — план сделки не меняет)", H2))
    ix = bg["ix"]
    m = bg.get("macro") or {}
    rv, fx, br, bd = bg.get("rvi"), bg.get("fx"), bg.get("brent"), bg.get("breadth") or {}
    rows = [["Фактор", "Сейчас", "Как читать", "Проверено на истории MOEX"],
            ["Индекс IMOEX", f"{px(ix['close'])}; день {pct(ix['day'])}, неделя {pct(ix['week'])}, месяц {pct(ix['month'])}; тренд {TREND_RU[ix['trend']]}; от максимума 52 нед. {pct(ix['dd'], 0)}"
             + (f"; сегодня с утра {pct(bg['today_ix'])}" if bg.get("today_ix") is not None else ""),
             "тренд: цена и EMA 50 выше EMA 200 — вверх; ниже — вниз", "фильтр: только запрет Т1 при падении индекса хуже −3% за день; тренд как фильтр не проверялся"],
            ["Широта рынка", (f"растущих за день {pct(bd['up'], 0, False)}, выше EMA 50 {pct(bd['above'], 0, False)} из {bd['n']} ликвидных" if bd.get("n") else "—"),
             "больше 60% выше EMA 50 — рост широкий; меньше 40% — держится на немногих бумагах", "не проверялось — справочно"],
            ["Волатильность", (f"RVI {px(rv['last'])} (выше {rv['pctl']:.0%} дней года)" if rv else "RVI: нет данных")
             + (f"; IMOEX 20 дн. {pct(ix['vol20'], 0, False)} годовых при медиане года {pct(ix['vol_med'], 0, False)}" if ix.get("vol20") and ix.get("vol_med") else ""),
             "высокая — стопы по ATR шире и размер меньше автоматически", "таргетирование волатильности (№54) снижало просадку, но резало доходность — не применяется"],
            ["Рубль", (f"юань {px(fx['close'])} ₽, за месяц {pct(fx['month'])}" if fx else "юань: нет данных")
             + (f"; доллар ЦБ за 20 торг. дн. {pct(m['usd20'])}" if "usd20" in m else ""),
             "слабеющий рубль — плюс экспортёрам (нефть, металлы, удобрения), минус импортёрам", "№37–38: важно только для шортов F4 бота (ослабление > 3% за 20 дн.)"],
            ["Ставка ЦБ", (f"ключевая {m['rate']:g}%, за 90 дн. {m['rate90']:+.2f} п.п." if "rate90" in m else "ставка: нет данных")
             + (f"; следующее заседание {ddmm(bg['cbr']['day'])} (через {bg['cbr']['wd']} торг. дн.)" if bg["cbr"].get("day") else ""),
             "день заседания — событийный риск, особенно для банков и девелоперов", "№37–38: рост ставки — стресс-режим для шортов F4; для покупок не проверено"],
            ["Нефть Brent", (f"{px(br['close'])} $; день {pct(br['day'])}, месяц {pct(br['month'])}" if br else "нет данных"),
             "важна для нефтегаза (LKOH, ROSN, TATN, SNGS)", "не проверялось — справочно"],
            ["Оборот рынка", (f"{ix['val']:.1f}".replace(".", ",") + "× среднего за 20 дн." if ix.get("val") else "—"),
             "оборот выше обычного подтверждает движение индекса", "не проверялось — справочно"]]
    if bg.get("anom"):
        top = sorted(bg["anom"].items(), key=lambda z: -(z[1].get("p_y") or 0))[:6]
        rows.append(["Прогноз аномалий модели бота", ", ".join(f"{t} {r['p_y']:.0%} ({'вверх' if (r.get('p_dir_up') or 0.5) >= 0.5 else 'вниз'})" for t, r in top),
                     "вероятность резкого движения бумаги в день плана", "модель сигналов S1/F4/F2 бота; для ручных идей — только внимание"])
    E.append(tbl(rows, [0.13, 0.37, 0.25, 0.25]))
    if bg["sectors"]:
        E.append(Spacer(1, 4))
        rows = [["Сектор (индекс Мосбиржи)", "День", "Месяц", "3 мес.", "К IMOEX за месяц", "Тренд", "От максимума 52 нед."]] + [
            [f"{s['name']} ({s['code']})", pct(s["day"]), pct(s["month"]), pct(s["m3"]), pct(s["rel1m"]), TREND_RU[s["trend"]], pct(s["dd"], 0)] for s in bg["sectors"]]
        E.append(tbl(rows, [0.25, 0.1, 0.1, 0.1, 0.15, 0.12, 0.18]))
        E.append(Paragraph("Сектора отсортированы по силе к индексу за месяц. Моментум секторов в проверке №54 не прошёл пороги (DSR 0,10) — "
                           "это фон для понимания, а не правило выбора.", SM))
    if not eve and R["movers"][0]:
        E.append(Spacer(1, 4))
        lead_, lag_ = R["movers"]
        rows = [["Лидеры утренней сессии (к закрытию " + dd + ")", "Отстающие"]] + [
            [f"{a[0]} {pct(a[2])}", f"{b[0]} {pct(b[2])}"] for a, b in zip(lead_, lag_)]
        E.append(tbl(rows, [0.5, 0.5]))
        E.append(Paragraph("Движение утренней сессии в правила триггеров не входит: идеи считаются по дневным закрытиям.", SM))

    if R["watch"]:
        E.append(Paragraph("5. Наблюдать (условия выполнены не полностью — сделки нет)", H2))
        rows = [["Триггер", "Бумага", "Что есть и чего не хватает", "Фон"]] + [[x["trig"], f"{x['t']} · {html.escape(x['name'])}", x["why"], x.get("bgline", "")] for x in R["watch"][:20]]
        E.append(tbl(rows, [0.07, 0.15, 0.48, 0.3]))
    if R["rejected"]:
        E.append(Paragraph("6. Сработал триггер, но отсеяно фильтрами", H2))
        rows = [["Триггер", "Бумага", "Сигнал", "Причина отказа"]] + [[x["trig"], f"{x['t']} · {html.escape(x['name'])}", x["sig"], x["why"]] for x in R["rejected"][:25]]
        E.append(tbl(rows, [0.07, 0.17, 0.4, 0.36]))
    E.append(Paragraph("Данные и источники: дата, свежесть, проверки", H2))
    rows = [["Источник", "Данные на", "Статус", "Примечание"]] + [[a, b, {"✓": "в порядке", "!": "с оговоркой", "✗": "нет данных"}[c], d_] for a, b, c, d_ in R["quality"]]
    E.append(tbl(rows, [0.3, 0.12, 0.1, 0.48]))
    E.append(Paragraph("Сроки выхода (≈) считаются по будням без учёта праздничных дней биржи. Цены в плане — дневные закрытия ISS с поправкой на сплиты; "
                       + ("вечером — официальная цена закрытия основной сессии (вечерняя сессия ещё идёт). " if eve else "утром закрытие свечи сверяется с ценой последней сделки дня по данным биржи. ")
                       + "Если данные не сошлись или устарели, идея не выдаётся или помечается.", SM))
    q = ["Какой триггер сработал — назовите его и числа?", "Кто на другой стороне сделки и почему он ошибается?",
         "Где стоп, по какой формуле, и какой размер из него следует (три числа)?", "Что должно случиться, чтобы признать идею ошибочной?",
         "Вхожу по цене из плана или догоняю?", "Какой результат за последние 3 сделки и что я сейчас чувствую? После 3 убытков подряд — стоп до следующей недели.",
         "Какой самый сильный аргумент ПРОТИВ сделки?"]
    E.append(KeepTogether([Paragraph("7. Перед нажатием «Купить» — ответить письменно в дневнике", H2)]
                          + [Paragraph(f"{i}. {s}", TX) for i, s in enumerate(q, 1)]
                          + [Spacer(1, 3), Paragraph("Ограничения риска: дневной убыток −1,5% капитала или 3 убытка подряд — новых входов нет до следующей недели; "
                                                     "просадка −10% от максимума — торговля останавливается. Дневник: триггер с числами, план (лимит/стоп/риск), "
                                                     "kill, состояние 1–5, факт, результат в R, отклонение от плана.", SM)]))
    E.append(Spacer(1, 6))
    E.append(Paragraph(f"Отсканировано бумаг: {R['scanned']} (оборот {dd} от 20 млн ₽). Новостной фильтр: "
                       + ("данные новостного бота устарели — проверить вручную. " if R["news_stale"] else ("проверен. " if R["news_stale"] is not None else "не потребовался. "))
                       + "Сводка описывает правила мануала, применённые к данным Мосбиржи автоматически; это не сигнал и не совет совершать сделку. "
                       "Данные могут содержать ошибки (дивиденды — dohod.ru, ставка и курс — cbr.ru, новости — новостной бот). " + DISCLAIMER, SM))
    doc.build(E, onFirstPage=footer, onLaterPages=footer)
    return path


def caption(R):
    T = dt.date.fromisoformat(R["today"])
    P = dt.date.fromisoformat(R["plan"])
    head = (f"Вечерняя сводка {T.strftime('%d.%m')}, план на {P.strftime('%d.%m')}" if R["mode"] == "evening" else f"Утренняя сводка {T.strftime('%d.%m')}")
    s = head + (f": идей {len(R['ideas'])} — " + ", ".join(f"{x['trig']} {x['t']}" for x in R["ideas"][:6]) if R["ideas"] else ": идей нет")
    if R["shock"]:
        s += ". Рынок в шоке — Т1 запрещён"
    if R.get("gaps"):
        s += ". ⚠️ Сводка неполная: " + "; ".join(R["gaps"])[:300]
    extra = [f"наблюдать {len(R['watch'])}", f"отсеяно {len(R['rejected'])}"]
    if R["past"]:
        extra.append(f"прошлые идеи: {len(R['past'])}")
    if R["events"]:
        extra.append(f"события: {len(R['events'])}")
    return s + ". " + ", ".join(extra).capitalize() + f".\n{DISCLAIMER}"


# ---------------------------------------------------------------- бот
def mcap(PW):
    return float(PW.S.get("mcap") or os.environ.get("MANUAL_CAPITAL") or MCAP_DEFAULT)


def remember(PW, R):
    """Идеи сводки → PW.S['mbrief_hist'] (для сроков/стопов в следующих сводках), 45 дней."""
    H = PW.S.setdefault("mbrief_hist", [])
    keys = {(h["trig"], h["t"], h["d"]) for h in H}
    for x in R["ideas"]:
        k = (x["trig"], x["t"], R["d"])
        if k in keys:
            continue
        H.append(dict(day=R["today"], d=R["d"], plan=R["plan"], trig=x["trig"], t=x["t"], lim=round(x["lim"], 6), stop=round(x["stop"], 6),
                      atr=round(x["atr"], 6), exit_day=x.get("exit_day") or ""))
    lim = (dt.date.fromisoformat(R["today"]) - dt.timedelta(days=HIST_DAYS)).isoformat()
    PW.S["mbrief_hist"] = [h for h in H if h.get("day", "") >= lim]


def send(PW, uid, mode="morning", today=None):
    R = scan(mcap(PW), today, mode, PW.S.get("mbrief_hist") or [])
    p = build_pdf(R)
    with open(p, "rb") as f:
        PW.tg_upload_doc(uid, os.path.basename(p), f.read(), caption(R), ctype="application/pdf")
    remember(PW, R)
    PW.save()
    return R


def run_async(PW, uid, mode="morning", today=None, auto=False):
    if _RUN["busy"]:
        if not auto:
            PW.say(uid, "Сводка уже собирается — пришлю файл.")
        return False

    def job():
        try:
            send(PW, uid, mode, today)
        except Exception as e:  # noqa: BLE001
            log("сводка ручной торговли:", e)
            try:
                PW.say(uid, f"⚠️ {'Вечерняя' if mode == 'evening' else 'Утренняя'} сводка не собрана: {html.escape(str(e)[:300])}. "
                            f"Повторить: /brief {'вечер' if mode == 'evening' else 'утро'}")
            except Exception:  # noqa: BLE001
                pass
        finally:
            _RUN["busy"] = False
    _RUN["busy"] = True
    threading.Thread(target=job, daemon=True).start()
    return True


def mode_of(text, hm):
    """/brief [утро|вечер]: без слова — до 15:00 утренняя, после — вечерняя."""
    w = (text or "").lower()
    if re.search(r"веч|eve|завтра", w):
        return "evening"
    if re.search(r"утр|morn|сегодня", w):
        return "morning"
    return "evening" if hm >= "15:00" else "morning"


def tick(PW):
    """Торговые будни: утренняя сводка в MBRIEF_AT (10:00), вечерняя — в MBRIEF_EVE_AT (19:10) МСК; каждая один раз в день."""
    if not PW.ADMINS or os.environ.get("MBRIEF", "1") == "0":
        return
    t = msk_now()
    day, hm = t.date().isoformat(), t.strftime("%H:%M")
    if t.weekday() >= 5 or _RUN["busy"]:
        return
    if BRIEF_AT <= hm < BRIEF_UNTIL and PW.S.get("mbrief_day") != day:
        mode, key = "morning", "mbrief_day"
    elif EVE_AT <= hm < EVE_UNTIL and PW.S.get("mbrief_eve_day") != day:
        mode, key = "evening", "mbrief_eve_day"
    else:
        return
    if time.time() - _RUN.get("chk", 0) < 300:
        return
    _RUN["chk"] = time.time()
    try:
        if not traded_today(day):
            PW.S[key] = day                   # праздник биржи — сводки нет
            PW.save()
            log("сводка ручной торговли: сегодня торгов нет")
            return
    except Exception as e:  # noqa: BLE001
        log("сводка ручной торговли, проверка торгового дня:", e)
        return
    PW.S[key] = day
    PW.save()
    run_async(PW, sorted(PW.ADMINS)[0], mode, auto=True)


if __name__ == "__main__":
    # Проверка на живых данных без отправки в Telegram: python morning_brief.py [утро|вечер] [ГГГГ-ММ-ДД] → PDF в MBRIEF_OUT (или out/).
    import sys
    day = next((a for a in sys.argv[1:] if len(a) == 10 and a[4] == "-"), None)
    modes = [m for m in ("morning", "evening") if any(mode_of(a, "00:00") == m and re.search(r"утр|веч|morn|eve", a) for a in sys.argv[1:])] or ["morning", "evening"]
    od = os.environ.get("MBRIEF_OUT") or OUT
    os.makedirs(od, exist_ok=True)
    for md in modes:
        try:
            R_ = scan(float(os.environ.get("MANUAL_CAPITAL") or MCAP_DEFAULT), day, md)
        except Exception as e:  # noqa: BLE001
            print(f"{md}: не собрана —", e)
            continue
        p_ = build_pdf(R_, os.path.join(od, f"{'Vecher' if md == 'evening' else 'Utro'}_{R_['today']}.pdf"))
        print(f"===== {md}:", caption(R_).replace("\n", " "))
        b_ = R_["bg"]
        print(f"рынок {R_['d']}: IMOEX {R_['ix_day']:+.2%}, тренд {b_['ix']['trend']}, шок={R_['shock']}; отсканировано {R_['scanned']}; "
              f"секторов {len(b_['sectors'])}; RVI {'есть' if b_['rvi'] else 'нет'}; юань {'есть' if b_['fx'] else 'нет'}; нефть {'есть' if b_['brent'] else 'нет'}; "
              f"ЦБ {'есть' if 'rate' in (b_['macro'] or {}) else 'нет'}; аномалии {len(b_['anom'])}")
        for x in R_["ideas"]:
            print(f"ИДЕЯ {x['trig']} {x['t']}: {x['sig']} | вход {px(x['lim'])} ({x['entry']}) стоп {px(x['stop'])} | {x['size']['qty']} шт. риск {x['size']['risk']:.0f} | {'; '.join(x['notes'])}")
        for x in R_["watch"]:
            print(f"НАБЛЮДАТЬ {x['trig']} {x['t']}: {x['why']}")
        for x in R_["rejected"]:
            print(f"ОТСЕВ {x['trig']} {x['t']}: {x['why']}")
        for a_ in R_["advice"]:
            print("СОВЕТ:", a_)
        print("PDF:", p_, os.path.getsize(p_))
