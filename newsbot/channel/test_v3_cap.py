# -*- coding: utf-8 -*-
"""Строка 22 карты расхождений (№48–50): общий потолок 150% жёсткий и для входов v3 — новая позиция v3 урезается до остатка,
загрузка и результат v3 считаются по взятой доле. Без сети."""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
D = tempfile.mkdtemp()
os.environ["STATE_DIR"] = os.environ["NEWS_STATE"] = D
import idea_scan as I  # noqa: E402

I._emergency = lambda t, side: None
I._cbr = lambda url: (_ for _ in ()).throw(OSError("без сети"))
day = time.strftime("%Y-%m-%d", I.msk())
I.V3_HARD_CAP, I.V3CAP_SINCE = True, "2000-01-01"


class PW:
    S = {}
    out = []

    @staticmethod
    def say(uid, txt, **k):
        PW.out.append(txt)

    @staticmethod
    def save():
        pass

    @staticmethod
    def tlabel(t):
        return t


def v3(open_, recent=(), equity=1_000_000):
    json.dump(dict(made=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()), equity=equity, capital=1_000_000, scale=0.5, riskPct=0.005,
                   open=list(open_), recent=list(recent)), open(os.path.join(D, "signals.json"), "w"))


ANOM = 1.40      # загрузка сборной
I.book = lambda st, reserve_day=None: ([], ANOM + I._v3_load())
st = {"orders": [], "trades": []}

# 1) влезает целиком — не урезается
PW.S = {"v3_init": True, "v3_base": {"day": day, "eq": 1_000_000}}
I._ctx(PW)
ANOM = 1.20
v3([dict(t="AAA", d0=day, side=1, entry=100, stop=97, w=0.17, pnl=0.0, fam="mom", last=100)])
I._v3_events(PW, 1, st)
assert not PW.S.get("v3_fit"), PW.S.get("v3_fit")
assert abs(I._v3_load() - 0.17) < 1e-9

# 2) не влезает — урезается до остатка 150% − 140% = 10% из 17%
PW.S, PW.out = {"v3_init": True, "v3_base": {"day": day, "eq": 1_000_000}}, []
I._ctx(PW)
ANOM = 1.40
o = dict(t="BBB", d0=day, side=1, entry=100, stop=97, w=0.17, pnl=0.0, fam="mom", last=100)
v3([o])
I._v3_events(PW, 1, st)
rec = PW.S["v3_fit"][f"open:BBB@{day}"]
assert abs(rec["fit"] - 0.10 / 0.17) < 1e-3, rec
assert abs(I._v3_load() - 0.10) < 1e-3, I._v3_load()
assert any("Потолок загрузки" in t and "взять <b>10%</b>" in t for t in PW.out), PW.out
# результат: модель +10% по позиции (капитал модели +1,7% × 0,5 = +0,85%), на счёте взято 10% вместо 17% → +0,5% (0,85% − 0,41 × 0,17 × 10% … в долях)
v3([dict(o, pnl=0.10, last=110)], equity=1_017_000)
v = I._v3_part(PW)
assert abs(v - (0.017 * 0.5 - (1 - rec["fit"]) * 0.17 * 0.10)) < 1e-6, v
# позиция закрыта с результатом +10% — поправка сохраняется
v3([], recent=[dict(t="BBB", d0=day, d1=day, ret=0.10, entry=100, exit=110, reason="Стоп")], equity=1_017_000)
v2 = I._v3_part(PW)
assert abs(v2 - v) < 1e-9, (v, v2)
PW.out = []
I._v3_events(PW, 1, st)
assert any("урезана потолком" in t and "на счёте 59% позиции" in t for t in PW.out), PW.out   # в журнале видно, что сделка урезана

# 3) потолок уже занят — вход не брать
PW.S, PW.out = {"v3_init": True}, []
I._ctx(PW)
ANOM = 1.55
v3([dict(t="CCC", d0=day, side=-1, entry=100, stop=103, w=0.17, pnl=0.0, fam="sbrk", last=100)])
I._v3_events(PW, 1, st)
assert PW.S["v3_fit"][f"open:CCC@{day}"]["fit"] == 0 and any("не брать" in t for t in PW.out), PW.out
assert I._v3_load() == 0

# 4) позиции до V3CAP_SINCE не урезаются; правило в таблице дат
I.V3CAP_SINCE = "2999-01-01"
PW.S, PW.out = {"v3_init": True}, []
I._ctx(PW)
v3([dict(t="DDD", d0=day, side=1, entry=100, stop=97, w=0.17, pnl=0.0, fam="mom", last=100)])
I._v3_events(PW, 1, st)
assert not PW.S.get("v3_fit")
I.V3CAP_SINCE = "2026-11-29"
assert I.rules_at("2026-11-28")["v3_cap"] == "soft" and I.rules_at("2026-11-29")["v3_cap"] == "hard"
print("v3 потолок OK: целиком / урезание до остатка / вне лимита / до даты правила; загрузка и результат по взятой доле")

# 5) /fill — фактическое исполнение v3 (справочно): проскальзывание против направления, метки, строка сводки; счёт не меняется
I.V3_OPEN_HM = "10:00"   # для теста; в боте по №50в — 07:00
PW.S, PW.out = {"v3_init": True}, []
I._ctx(PW)
v3([dict(t="EEE", d0=day, side=1, entry=100, stop=97, w=0.17, pnl=0.0, fam="mom", last=100, slip=0.0),
    dict(t="FFF", d0=day, side=-1, entry=50, stop=51.5, w=0.17, pnl=0.0, fam="sbrk", last=50, slip=0.0)],
   recent=[dict(t="GGG", d0="2026-11-01", d1=day, side=1, entry=10, exit=11, ret=0.1, fam="pull", reason="Цель", slip=0.0)])
r1 = I.fill_cmd(PW, "/fill EEE 100,3 10:07")
r2 = I.fill_cmd(PW, "/fill FFF 50 аукцион")
r3 = I.fill_cmd(PW, "/fill GGG 10,98 10:40 выход")
F = {x["t"]: x for x in PW.S["v3_fills"]}
assert abs(F["EEE"]["slip"] - 0.003) < 1e-9 and F["EEE"]["label"] == "в первые 15 минут", F["EEE"]
assert F["FFF"]["slip"] == 0 and F["FFF"]["label"] == "аукцион", F["FFF"]
# шорт продан дешевле модели — против вас (+), дороже — в вашу пользу (−); цена = модели без явного «аукцион» — «совпало с моделью»
I.fill_cmd(PW, "/fill FFF 49.9 10:03")
F = {x["t"]: x for x in PW.S["v3_fills"]}
assert abs(F["FFF"]["slip"] - 0.002) < 1e-6, F["FFF"]
I.fill_cmd(PW, "/fill FFF 50.1")
F = {x["t"]: x for x in PW.S["v3_fills"]}
assert abs(F["FFF"]["slip"] + 0.002) < 1e-6 and F["FFF"]["label"] == "время не указано", F["FFF"]
I.fill_cmd(PW, "/fill FFF 50")
F = {x["t"]: x for x in PW.S["v3_fills"]}
assert F["FFF"]["label"] == "по цене открытия", F["FFF"]
assert abs(F["GGG"]["slip"] - 0.02 / 11) < 1e-5 and F["GGG"]["label"] == "опоздание" and F["GGG"]["kind"] == "выход", F["GGG"]   # продажа ниже цели — против вас
assert "Виртуальный счёт не меняется" in r1 and "против вас" in r1
assert "нет открытой" in I.fill_cmd(PW, "/fill ZZZ 1")
ln = I.fills_line()
assert "3 сторон" in ln and "опоздание 1 ст." in ln and "по цене открытия 1 ст." in ln, ln
assert not PW.S.get("v3_fit")                       # учёт счёта не тронут
# аудит, партия 5: цена модели включает модельное проскальзывание — /fill считает от цены открытия без него
v3([dict(t="HHH", d0=day, side=1, entry=100.1, stop=97, w=0.17, pnl=0.0, fam="mom", last=100, slip=0.001),
    dict(t="JJJ", d0=day, side=-1, entry=49.95, stop=51.5, w=0.17, pnl=0.0, fam="sbrk", last=50, slip=0.001)])
I.fill_cmd(PW, "/fill HHH 100 аукцион")
I.fill_cmd(PW, "/fill JJJ 50 07:00")
F = {x["t"]: x for x in PW.S["v3_fills"]}
assert abs(F["HHH"]["slip"]) < 1e-9 and abs(F["HHH"]["ref"] - 100.0) < 1e-6 and F["HHH"]["ms"] == 0.001, F["HHH"]    # аукцион по открытию — 0, а не «−0,1% в вашу пользу»
assert abs(F["JJJ"]["slip"]) < 1e-9 and F["JJJ"]["label"] == "по цене открытия", F["JJJ"]                            # шорт: открытие 50 — тоже 0
ln = I.fills_line()
assert "модель закладывает" in ln, ln
# выход шорта (покупка): дороже уровня — против вас (+), дешевле — в вашу пользу (−); уровень = цена модели без проскальзывания
v3([], recent=[dict(t="KKK", d0="2026-11-01", d1=day, side=-1, entry=50, exit=103 * 1.001, ret=-0.06, fam="sbrk", reason="Стоп 3%", slip=0.001)])
I.fill_cmd(PW, "/fill KKK 103.3 выход")
F = {x["t"]: x for x in PW.S["v3_fills"]}
assert abs(F["KKK"]["ref"] - 103.0) < 1e-6 and abs(F["KKK"]["slip"] - (103.3 / 103 - 1)) < 1e-6 and F["KKK"]["slip"] > 0, F["KKK"]
I.fill_cmd(PW, "/fill KKK 102.9 выход")
F = {x["t"]: x for x in PW.S["v3_fills"]}
assert F["KKK"]["slip"] < 0, F["KKK"]
# записи до исправления (без ms) — помечаются и в расчёт не входят, без пересчёта плоским сдвигом
PW.S["v3_fills"] = [dict(t="OLD", slip=-0.0006, fam="mom", label="аукцион", kind="вход")]
I._M["PW_S"] = PW.S
ln = I.fills_line()
assert "новых записей нет" in ln and "до исправления" in ln and ": 1." in ln, ln
print("v3 /fill OK: проскальзывание по направлению, метки аукцион / 15 мин / опоздание, выход, строка сводки; от цены открытия без модельного проскальзывания")

# 6) риск v3 по модулям (справочно): худший месяц по эквити и по закрытым, серия убытков — счёт, загрузка и v3_fit не меняются
PW.S, PW.out = {"v3_init": True, "v3_base": {"day": day, "eq": 1_000_000}}, []
I._ctx(PW)
cl = [["M1", "mom", "2026-01-05", "2026-02-10", -0.03, -5000], ["M2", "mom", "2026-02-11", "2026-03-02", -0.03, -5000],
      ["M3", "mom", "2026-03-03", "2026-06-01", 0.50, 80000], ["S1", "sbrk", "2026-04-01", "2026-04-03", -0.03, -4000],
      ["S2", "sbrk", "2026-04-06", "2026-04-08", -0.03, -4000], ["S3", "sbrk", "2026-04-09", "2026-04-10", -0.03, -4000],
      ["P1", "pull", "2026-05-01", "2026-05-20", 0.09, 8000]]


def v3c(open_, closed, equity=1_070_000):
    json.dump(dict(made=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()), start="2026-01-01", equity=equity, capital=1_000_000, scale=0.5,
                   riskPct=0.005, open=list(open_), recent=[], closed=closed), open(os.path.join(D, "signals.json"), "w"))


oo = dict(t="M4", d0="2026-10-01", side=1, entry=100, stop=97, w=0.10, pnl=0.0, fam="mom", last=100)
v3c([oo], cl)
p0, l0 = I._v3_part(PW), I._v3_load()
js = I._v3()
ln1 = I.v3_risk_line(PW, js, "2026-10-30")
v3c([dict(oo, last=90, pnl=-0.10)], cl)
js = I._v3()
ln2 = I.v3_risk_line(PW, js, "2026-11-27")
# серия убытков: импульс 2 (M1, M2), шорт 3; худший месяц по закрытым: шорт апрель −12 000 ₽ × 0,5 / 1 млн = −0,6%; импульс февраль −0,25%
assert "серия убытков 2 (сделок 3)" in ln2 and "серия убытков 3 (сделок 3)" in ln2 and "серия убытков 0 (сделок 1)" in ln2, ln2
assert "шорт пробоя на падающем рынке: худший месяц по эквити +0.0%, по закрытым -0.6%" in ln2 and "по закрытым -0.2%" in ln2, ln2
# эквити импульса: 30.10 → 27.11 открытая −10% × вес 0,10 × (90−100)/90 → ≈ −1,1% за ноябрь
H = PW.S["v3_mod_hist"]
assert abs((H["2026-11-27"]["mom"] - H["2026-10-30"]["mom"]) - 0.10 * (-10 / 90)) < 1e-6, H
assert "по эквити -1.1%" in ln2, ln2
assert I._v3_load() == l0 == 0.10 and not PW.S.get("v3_fit")         # загрузка и урезания не тронуты
v3c([oo], cl)
assert abs(I._v3_part(PW) - p0) < 1e-12                              # результат v3 на счёте тот же
assert "закрытые — с 2026-01-01" in ln1 and "Счёт не меняется" in ln1
print(ln2)
print("v3 риск по модулям OK: худший месяц по эквити и по закрытым, серия убытков; счёт и загрузка не меняются")

# 7) аудит P1-7/P1-8: сводка берёт тот же пик, что предохранитель (ks.peak_tot), и результат v3 с поправкой на урезание
PW.S, PW.out = {"v3_init": True, "v3_base": {"day": day, "eq": 1_000_000}}, []
I._ctx(PW)
ANOM = 1.40
o7 = dict(t="HHH", d0=day, side=1, entry=100, stop=97, w=0.17, pnl=0.0, fam="mom", last=100)
v3([o7])
I._v3_events(PW, 1, st)                                   # урезана до 10% из 17%
v3([dict(o7, pnl=0.10, last=110)], equity=1_017_000)
PW.S["eq_hist"] = {"2024-01-01": {"sb": 0.9, "v3": 0.0}}   # старый снимок с высоким «пиком» (вне окна предохранителя)
st0 = {"trades": [], "orders": []}
rs7 = I.risk_state(PW, st0, day)
pn7 = I.pnl_state(PW, st0, I._v3(), day)
assert abs(pn7["v3"] - I._v3_part(PW)) < 1e-12, (pn7["v3"], I._v3_part(PW))          # P1-8: поправка на урезание учтена
assert abs(pn7["peak"] - PW.S["ks"]["peak_tot"]) < 1e-12, (pn7["peak"], PW.S["ks"])   # P1-7: пик — из предохранителя, не из старых снимков
dd_sum = (1 + pn7["tot"]) / (1 + pn7["peak"]) - 1
assert abs(dd_sum - rs7["dd_tot"]) < 1e-9, (dd_sum, rs7["dd_tot"])                  # просадка в сводке = просадке в /risk
print("сводка OK: пик и просадка совпадают с предохранителем, v3 с поправкой на урезание")

# 8) аудит P1-3б: одна позиция на бумагу в обе стороны — v3 не берёт бумагу сборной (доля 0), сборная не берёт бумагу v3
I.V3DUP_SINCE = "2000-01-01"
PW.S, PW.out = {"v3_init": True, "v3_base": {"day": day, "eq": 1_000_000}, "inlim": {f"S1:JJJ:{day}": True}}, []
I._ctx(PW)
ANOM = 0.05
st8 = {"orders": [], "trades": [dict(strat="S1", t="JJJ", day=day, entry=100.0)]}       # открытая S1 по JJJ в лимите
I.book = lambda st, reserve_day=None: ([], ANOM + I._v3_load())
v3([dict(t="JJJ", d0=day, side=1, entry=100, stop=97, w=0.17, pnl=0.0, fam="mom", last=100),
    dict(t="KKK", d0=day, side=1, entry=50, stop=48.5, w=0.17, pnl=0.0, fam="mom", last=50)])
I._v3_events(PW, 1, st8)
rec8 = PW.S["v3_fit"].get(f"open:JJJ@{day}")
assert rec8 and rec8["fit"] == 0 and rec8["why"] == "dup", PW.S.get("v3_fit")
assert any("Одна позиция на бумагу" in t and "не брать" in t and "JJJ" in t for t in PW.out), PW.out
assert f"open:KKK@{day}" not in PW.S["v3_fit"]                                          # чужая бумага — без ограничений
assert abs(I._v3_load() - 0.17) < 1e-9, I._v3_load()                                    # в загрузке только KKK
assert "не взята: бумага занята сборной" in I._v3_open_line(PW, I._v3()["open"][0])
assert I._held(st8, day).get("KKK", "").startswith("v3")                                # обратная сторона: сборная видит позицию v3
I.V3DUP_SINCE = "2999-01-01"                                                            # до даты правила — без ограничения
PW.S, PW.out = {"v3_init": True, "inlim": {f"S1:JJJ:{day}": True}}, []
I._ctx(PW)
v3([dict(t="JJJ", d0=day, side=1, entry=100, stop=97, w=0.17, pnl=0.0, fam="mom", last=100)])
I._v3_events(PW, 1, st8)
assert not (PW.S.get("v3_fit") or {}).get(f"open:JJJ@{day}")
I.V3DUP_SINCE = "2026-11-30"
assert I.rules_at("2026-11-29")["v3_dup"] == "allow" and I.rules_at("2026-11-30")["v3_dup"] == "block"
print("v3 одна позиция на бумагу OK: бумага сборной → доля 0 с пометкой; до даты правила — без ограничения; сборная видит v3")

# 9) аудит P6-1б: нет моделей аномалий → одно предупреждение за цикл; модели на месте → молчит
md = tempfile.mkdtemp()
os.environ["ANOM_MODELS"] = md
PW.out = []
I._M.pop("models_warned", None)
assert set(I.models_check(PW, 1)) == set(I.MODEL_FILES)
I.models_check(PW, 1)
assert sum("Модели аномалий не найдены" in t for t in PW.out) == 1, PW.out     # не спам: одно сообщение за цикл
for f in I.MODEL_FILES:
    open(os.path.join(md, f), "w").write("x")
I._M.pop("models_warned", None)
PW.out = []
assert I.models_check(PW, 1) == [] and not PW.out
os.environ.pop("ANOM_MODELS")
print("модели OK: предупреждение без моделей — одно за цикл; с моделями — тишина")
