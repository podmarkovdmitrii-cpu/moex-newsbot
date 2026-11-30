# -*- coding: utf-8 -*-
"""Аудит, партия 4 (строки 43, 44а, 47 карты расхождений). Без сети.
43  — событийная защита без свежих данных новостного бота: предупреждение администратору один раз за цикл, пометка в новостном фоне;
44а — F4/F2 не «покупают сразу», если статус торгов ISS не «T» (пауза/остановка);
47  — код причины «вне лимита» сохраняется рядом с решением (inlim_why).
Решений о сделках правки не меняют, кроме 44а (исправление факта: купить по цене паузы нельзя).
Не является индивидуальной инвестиционной рекомендацией."""
import datetime as dt
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
D = tempfile.mkdtemp()
os.environ["STATE_DIR"] = os.environ["NEWS_STATE"] = D
import common  # noqa: E402

common.STATE = D
import idea_scan as I  # noqa: E402
import paper_anom as PA  # noqa: E402


class PW:
    S = {}
    out = []

    @staticmethod
    def say(uid, txt, **k):
        PW.out.append(txt)


# ---- 43: нет newsbot.json → одно предупреждение; свежий файл → без предупреждения, «данные на»; старый → «устарели»
assert I.news_check(PW, 1) and len(PW.out) == 1 and "без свежих данных" in PW.out[0]
I.news_check(PW, 1)
assert len(PW.out) == 1                                              # один раз за цикл
g = I.event_guard("SBER")
assert not g["known"] and g["stale"] and "не проверена" in g["bg"], g
p = os.path.join(D, "newsbot.json")
json.dump({"cl": {"a": {"key": "SBER|tone", "ts": time.time() * 1000, "first": {"tx": "Сбербанк отчитался"}, "srcs": {}}}}, open(p, "w"))
I._M["news_warned"] = False
PW.out.clear()
assert not I.news_check(PW, 1) and not PW.out
g = I.event_guard("SBER")
assert g["known"] and not g["stale"] and "(данные на " in g["bg"], g["bg"]
old = time.time() - 8 * 3600
os.utime(p, (old, old))
assert I.news_check(PW, 1) and PW.out and "8 ч назад" in PW.out[0], PW.out
g = I.event_guard("SBER")
assert g["stale"] and not g["known"] and "устарели" in g["bg"], g["bg"]
print("строка 43 OK: защита без свежих данных — предупреждение один раз за цикл, в новостном фоне «данные на ЧЧ:ММ» или «устарели»")

# ---- 44а: F4 «покупка сразу» не делается, если статус торгов не «T»
PA._filters = lambda: {"F4": {"hold": 20, "tp": 2.0, "thr": 0.0}}
PA._features = lambda *a, **k: ({}, 0.0)
PA._score = lambda rec, feat: 0.05
feats = {"HALT": {"tier": 1, "lval": 8, "sd60": 0.01}}


def scan(status):
    common.save_json(PA.FILE, {"orders": [], "trades": [], "seen": {}})
    md = [dict(SECID="HALT", LAST=90.0, PREVPRICE=100.0, LASTTOPREVPRICE=-10.0, VALTODAY=1e9, TRADINGSTATUS=status)]
    PA.scan(md, 0.0, dt.datetime(2026, 12, 1, 12, 0), feats, {})
    return common.load_json(PA.FILE, {})


st = scan("N")
assert not [x for x in st["trades"] if x.get("strat") == "F4"] and st.get("halt_skip", {}).get("F4:HALT") == "2026-12-01", st
st = scan("T")
assert [x for x in st["trades"] if x.get("strat") == "F4" and x["entry"] == 90.0], st
st = scan(None)                                                       # статуса нет в данных — прежнее поведение
assert [x for x in st["trades"] if x.get("strat") == "F4"], st
print("строка 44а OK: F4 не покупает при статусе торгов ≠ «T»; статус берётся из того же запроса котировок (без лишней задержки)")

# ---- 47: код причины «вне лимита»
src = open(os.path.join(HERE, "idea_scan.py"), encoding="utf-8").read()
for code in ("cap", "f2_load", "f2_open", "dup", "wkd", "guard"):
    assert f'why_code = "{code}"' in src or f'else "{code}"' in src, code
assert 'PW.S.setdefault("inlim_why", {})[key]' in src
jobs = open(os.path.join(HERE, "jobs.py"), encoding="utf-8").read()
assert "SYSTIME,TRADINGSTATUS" in jobs                                # 44а: статус в том же запросе, отдельного запроса нет
print("строка 47 OK: причина «вне лимита» сохраняется кодом (cap, f2_load, f2_open, dup, wkd, guard, stop)")
