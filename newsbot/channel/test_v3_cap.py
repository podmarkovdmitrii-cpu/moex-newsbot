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
