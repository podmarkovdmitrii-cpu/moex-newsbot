# -*- coding: utf-8 -*-
"""Утренняя сводка ручной торговли (morning_brief.py): триггеры Т1/Т2/Т3, фильтры, размер и PDF — на подставных данных, без сети.
Не является индивидуальной инвестиционной рекомендацией."""
import datetime as dt
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
D = tempfile.mkdtemp()
os.environ["CHANNEL_STATE"] = os.environ["NEWS_STATE"] = D
import morning_brief as MB  # noqa: E402

TODAY = "2026-12-01"                       # вторник; последний завершённый день — 30.11 (понедельник)
DAYS = []
d = dt.date(2025, 9, 1)
while d.isoformat() < TODAY:
    if d.weekday() < 5:
        DAYS.append(d.isoformat())
    d += dt.timedelta(days=1)


def walk(seed, p0, drift=0.0, vol=0.012, value=2e9):
    r = random.Random(seed)
    out, p = [], p0
    for t in DAYS:
        o = p
        p *= 1 + drift + r.gauss(0, vol)
        out.append(dict(t=t, o=o, h=max(o, p) * 1.004, l=min(o, p) * 0.996, c=p, v=value * (0.8 + 0.4 * r.random())))
    return out


IX = walk(1, 2800, 0.0, 0.006)
IX[-1].update(c=IX[-2]["c"] * 1.001)                 # индекс вчера почти на месте
BARS = {}
b = walk(2, 300, 0.0, 0.012)                          # SBER: −6% к индексу вчера → Т1
b[-1].update(c=b[-2]["c"] * 0.94, l=b[-2]["c"] * 0.93)
BARS["SBER"] = b
b = walk(3, 7000, 0.0025, 0.008)                      # LKOH: устойчивый рост, новый максимум, оборот выше среднего → Т2
b[-1].update(c=max(x["c"] for x in b[:-1]) * 1.01, v=5e9)
BARS["LKOH"] = b
b = walk(4, 150, 0.0018, 0.008)                      # GAZP: в 3% от максимума → «наблюдать»
b[-1].update(c=max(x["c"] for x in b[:-1]) * 0.97, v=6e9)
BARS["GAZP"] = b
BARS["MTSS"] = walk(5, 250, 0.0, 0.009, 9e8)          # MTSS: дивиденд 8% через ~15 торговых дней → Т3
b = walk(6, 50, 0.0, 0.012, 3e7)                      # KMAZ: провал, но оборот 30 млн → отсев по ликвидности
b[-1].update(c=b[-2]["c"] * 0.88)
BARS["KMAZ"] = b
b = walk(7, 0.02, 0.0, 0.012, 5e9)                    # VTBR: провал, но новость о допэмиссии → отсев
b[-1].update(c=b[-2]["c"] * 0.92)
BARS["VTBR"] = b
lb = dt.date(2026, 12, 1)
n = 0
while n < 15:
    lb += dt.timedelta(days=1)
    if lb.weekday() < 5:
        n += 1
LOTS = {"SBER": 10, "LKOH": 1, "GAZP": 10, "MTSS": 10, "KMAZ": 10, "VTBR": 10000}

SECIX = {c: walk(10 + i, 1000, 0.0006 * (i - 4), 0.007) for i, c in enumerate(sorted(MB.SEC_IX_RU))}
RVI = walk(30, 30, 0.0, 0.03)
FX = walk(31, 11.0, 0.0005, 0.004)
BR = walk(32, 65, 0.0, 0.015)


def fidx(t="IMOEX"):
    return {"IMOEX": IX, "RVI": RVI}.get(t) or SECIX[t]


MB.fetch_index = fidx
MB.fetch_fx = lambda: FX
MB.fetch_brent = lambda: BR
MB.fetch_macro = lambda: dict(usd=95.0, usd20=0.012, usd_on="2026-11-28", rub=False, rate=16.5, rate90=-0.5, hike=False, stress=False)
MB.fetch_anom = lambda target: {"SBER": dict(p_y=0.31, p_dir_up=0.7), "GAZP": dict(p_y=0.22, p_dir_up=0.3)}
MB.ex_dates = lambda day: {}
MB.fetch_bars = lambda t: BARS[t]
MB.fetch_securities = lambda: {t: dict(name=t + " ао", lot=LOTS[t], last=BARS[t][-1]["c"], status="T", val=BARS[t][-1]["v"]) for t in BARS}
MB.fetch_day_values = lambda day: {t: BARS[t][-1]["v"] for t in BARS} if day < "2026-11-30" else {}   # история за последний день пуста — оборот берётся из котировок
MB.fetch_divs = lambda: [dict(t="MTSS", name="МТС", period="9 мес. 2026", amount=20.0, yld=0.08, reg=lb.isoformat(), last_buy=lb.isoformat(), declared=True)]
MB.ex_between = lambda t, d0, d1: [(lb.isoformat(), 20.0)] if t == "MTSS" and d0 < lb.isoformat() <= d1 else []
MB.is_ex_day = lambda t, day: False
MB.news_guard = lambda t: (True, "допэмиссия", False) if t == "VTBR" else (False, "", False)

R = MB.scan(100000, TODAY)
got = {(x["trig"], x["t"]) for x in R["ideas"]}
assert R["d"] == "2026-11-30", R["d"]
assert ("Т1", "SBER") in got, got
assert ("Т2", "LKOH") in got, got
assert ("Т3", "MTSS") in got, got
assert not any(t == "GAZP" for _, t in got) and any(x["t"] == "GAZP" and x["trig"] == "Т2" for x in R["watch"]), R["watch"]
rej = {x["t"]: x["why"] for x in R["rejected"]}
assert "ликвидность" in rej.get("KMAZ", ""), rej
assert "допэмиссия" in rej.get("VTBR", ""), rej
for x in R["ideas"]:
    s = x["size"]
    assert x["stop"] < x["lim"], x
    assert s["risk"] <= 100000 * MB.RISK + 1e-6 and s["pos"] <= 100000, (x["t"], s)
    assert s["qty"] % LOTS[x["t"]] == 0
print("триггеры OK:", sorted(got), "| наблюдать:", [x["t"] for x in R["watch"]], "| отсеяно:", sorted(rej))

# Т1 запрещён в шоковый день рынка
IX2 = [dict(x) for x in IX]
IX2[-1]["c"] = IX2[-2]["c"] * 0.96
MB.fetch_index = lambda t="IMOEX": IX2 if t == "IMOEX" else fidx(t)
R2 = MB.scan(100000, TODAY)
assert R2["shock"] and not any(x["trig"] == "Т1" for x in R2["ideas"]), R2["ideas"]
print("шоковый рынок OK: Т1 запрещён,", [x["t"] for x in R2["rejected"] if x["trig"] == "Т1"])

# Т2: цена уже выше лимита → догонять нельзя
MB.fetch_index = fidx
sec = MB.fetch_securities()
sec["LKOH"]["last"] = BARS["LKOH"][-1]["c"] * 1.02
MB.fetch_securities = lambda: sec
R3 = MB.scan(100000, TODAY)
assert not any(x["t"] == "LKOH" for x in R3["ideas"]) and "догонять нельзя" in {x["t"]: x["why"] for x in R3["rejected"]}["LKOH"]
print("Т2 без догоняния OK")

# размер: бета > 1,3 уменьшает позицию; 1 лот дороже риска → 0 лотов с пометкой
s1 = MB.size_plan(100000, 100, 95, 1.0, 1, 1e9)
s2 = MB.size_plan(100000, 100, 95, 2.0, 1, 1e9)
assert s1["qty"] == 100 and s2["qty"] == 50 and "бета" in s2["note"], (s1, s2)
s3 = MB.size_plan(100000, 7000, 6000, 1.0, 1, 1e9)
assert s3["lots"] == 0 and "1 лот" in s3["note"], s3
print("размер OK")

# фон рынка: сектора, RVI, рубль, ставка, нефть, прогноз аномалий — есть; план не меняет
bg = R["bg"]
assert len(bg["sectors"]) == len(MB.SEC_IX_RU) and bg["rvi"] and bg["fx"] and bg["brent"] and bg["macro"]["rate"] == 16.5 and bg["anom"], bg.keys()
assert bg["breadth"]["n"] == len(BARS) and all("сектор" in x["bgline"] for x in R["ideas"]), [x.get("bgline") for x in R["ideas"]]
assert R["advice"] and any("Выкуп паники" in a for a in R["advice"])
print("фон OK: секторов", len(bg["sectors"]), "| советов", len(R["advice"]))

# вечер: по закрытию сегодняшнего дня, план на завтра; импульс — в аукцион 06:50–07:00; Т1 — лимит на завтра
TODAY_E = "2026-11-30"
RE = MB.scan(100000, TODAY_E, "evening")
assert RE["d"] == "2026-11-30" and RE["plan"] == "2026-12-01", (RE["d"], RE["plan"])
ge = {(x["trig"], x["t"]): x for x in RE["ideas"]}
assert ("Т1", "SBER") in ge and ("Т2", "LKOH") in ge, list(ge)
assert "06:50–07:00" in ge[("Т2", "LKOH")]["entry"] and "01.12" in ge[("Т1", "SBER")]["entry"]
assert any("аукцион открытия" in a for a in RE["advice"]), RE["advice"]
try:
    MB.scan(100000, "2026-11-29", "evening")          # воскресенье: свечи IMOEX за день нет
    raise AssertionError("вечерняя сводка без торгов")
except RuntimeError:
    pass
print("вечер OK:", sorted(ge), "| план на", RE["plan"])

# пятница вечером → план на понедельник
assert MB.next_wd(dt.date(2026, 11, 27)) == dt.date(2026, 11, 30)


# история: Т1 SBER по закрытию 30.11, вход 01.12 (вт) → выход на закрытии 5-го торгового дня после входа = 08.12 (вт)
class PWs:
    S = {}

    @staticmethod
    def save():
        pass


MB.remember(PWs, RE)
H = PWs.S["mbrief_hist"]
h1 = next(h for h in H if h["t"] == "SBER")
assert h1["exit_day"] == "2026-12-08", h1
print("история OK:", [(h["trig"], h["t"], h["exit_day"]) for h in H])

# прошлые идеи: лимит исполнился, срок истекает в день плана; стоп задет на закрытии; трейлинг Т2; неисполненный лимит — молча
c20 = next(b for b in BARS["MTSS"] if b["t"] == "2026-11-20")["c"]
hist = [dict(day="2026-11-20", d="2026-11-20", trig="Т1", t="MTSS", lim=c20 * 1.5, stop=c20 * 0.5, atr=1.0, exit_day="2026-12-01"),
        dict(day="2026-11-20", d="2026-11-20", trig="Т3", t="SBER", lim=1e9, stop=1e8, atr=1.0, exit_day="2026-12-15"),
        dict(day="2026-11-20", d="2026-11-20", trig="Т1", t="GAZP", lim=0.001, stop=0.0005, atr=0.1, exit_day="2026-12-01"),
        dict(day="2026-11-20", d="2026-11-20", trig="Т2", t="LKOH", lim=BARS["LKOH"][-8]["c"], stop=1.0, atr=50.0, exit_day="")]
RP = MB.scan(100000, TODAY_E, "evening", hist)
pp = {p_["t"]: p_["st"] for p_ in RP["past"]}
assert "срок истекает" in pp.get("MTSS", "") and "ниже стопа" in pp.get("SBER", "") and "трейлинг" in pp.get("LKOH", "") and "GAZP" not in pp, pp
assert any("MTSS" in a for a in RP["advice"])
print("прошлые идеи OK:", pp)

# качество данных: сверка с официальной ценой, официальное закрытие вечером, сбой источников, устаревшие данные
sec0 = {t: dict(name=t + " ао", lot=LOTS[t], last=BARS[t][-1]["c"], status="T", val=BARS[t][-1]["v"],
                prev_close=BARS[t][-1]["c"] * (1.05 if t == "SBER" else 1.0), prev_date="2026-11-30", lclose=None) for t in BARS}
MB.fetch_securities = lambda: sec0
RQ = MB.scan(100000, TODAY)
assert not any(x["t"] == "SBER" for x in RQ["ideas"]) and "не сошлись" in {x["t"]: x["why"] for x in RQ["rejected"]}["SBER"], RQ["rejected"]
assert any(r_[0].startswith("Сверка") and r_[2] == "✗" for r_ in RQ["quality"]), RQ["quality"]
print("сверка с официальной ценой OK: SBER исключён")
sec1 = {t: dict(v, prev_close=None, lclose=BARS[t][-1]["c"] * 0.9) for t, v in sec0.items()}
MB.fetch_securities = lambda: sec1
RL = MB.scan(100000, TODAY_E, "evening")
assert any(r_[0].startswith("Официальная") and "взята для 6" in r_[3] for r_ in RL["quality"]), RL["quality"]
print("официальное закрытие вечером OK")


def bad_divs():
    raise RuntimeError("dohod.ru: список выплат не получен")


_fd, _fb = MB.fetch_divs, MB.fetch_bars
MB.fetch_divs = bad_divs
MB.fetch_bars = lambda t: (_ for _ in ()).throw(IOError("ISS")) if t == "GAZP" else BARS[t]
MB.fetch_securities = lambda: {t: dict(v, prev_close=None) for t, v in sec0.items()}
RD = MB.scan(100000, TODAY)
assert not any(x["trig"] == "Т3" for x in RD["ideas"]) and any("дивиденды" in g.lower() for g in RD["gaps"]), RD["gaps"]
assert any(r_[0].startswith("Дневные") and "GAZP" in r_[3] for r_ in RD["quality"]) and "неполная" in MB.caption(RD), MB.caption(RD)
print("неполные данные OK:", RD["gaps"])
MB.fetch_divs, MB.fetch_bars = _fd, _fb
try:
    MB.scan(100000, "2026-12-15")                     # свечи IMOEX кончаются 30.11 → устарели
    raise AssertionError("устаревшие данные не замечены")
except RuntimeError as e:
    assert "устарели" in str(e)
print("устаревшие данные OK")
MB.fetch_securities = lambda: sec

p = MB.build_pdf(R, os.path.join(D, "brief.pdf"), "10:00")
pe = MB.build_pdf(RP, os.path.join(D, "brief_eve.pdf"), "19:10")
assert os.path.getsize(pe) > 5000
assert os.path.getsize(p) > 5000
print("PDF OK:", p, os.path.getsize(p), "байт")
if len(sys.argv) > 1:
    import shutil
    shutil.copy(p, sys.argv[1])
    shutil.copy(pe, sys.argv[1].replace(".pdf", "_eve.pdf"))
