# -*- coding: utf-8 -*-
"""Аудит P2-3/P2-4 (только чтение, ничего не меняет в боте и не перебирает настройки).

P2-3: были ли сплиты/консолидации у 61 бумаги v3 (список UNIVERSE из bot.js) — по справочнику сплитов ISS
(statistics/engines/stock/splits) — и остались ли в дневных рядах исследований (кэш anomaly-data/d) непоправленные скачки
(открытие/закрытие предыдущего дня вне [1/3,5; 3,5], как в common.adjust_splits; и мягче — вне [1/1,8; 1,8]).
P2-4: ликвидность — медиана дневного оборота за последние 250 торговых дней по всем бумагам кэша, место бумаг v3 и
какие бумаги вне списка входят в верхние 25/61. Это замер-кандидат, не решение о списке.
Не является индивидуальной инвестиционной рекомендацией.
"""
import gzip
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "channel"))
from common import iss, table  # noqa: E402

DATA = os.environ.get("ANOM_DATA") or os.path.join(HERE, "data")


def universe_v3():
    src = open(os.path.join(HERE, "..", "bot.js"), encoding="utf-8").read()
    return re.search(r"const UNIVERSE = '([^']+)'", src).group(1).split()


def splits():
    out, start = [], 0
    while True:
        js = iss("statistics/engines/stock/splits.json", start=start)
        part = table(js, "splits")
        out += part
        if len(part) < 100:
            break
        start += len(part)
    return out


def load_d(t):
    p = os.path.join(DATA, "d", t + ".json.gz")
    if not os.path.exists(p):
        return None
    with gzip.open(p, "rt") as f:
        return json.load(f)


def jumps(rows, lo, hi):
    res = []
    for i in range(1, len(rows)):
        pc, o = float(rows[i - 1][4] or 0), float(rows[i][1] or 0)
        if pc > 0 and o > 0:
            r = o / pc
            if r > hi or r < lo:
                res.append((rows[i][0][:10], round(r, 4)))
    return res


def main():
    U = universe_v3()
    print(f"бумаг v3: {len(U)}")
    # ---------------- P2-3: справочник сплитов
    try:
        S = splits()
    except Exception as e:  # noqa: BLE001
        print("справочник сплитов ISS недоступен:", e)
        S = []
    print(f"сплитов в справочнике ISS: {len(S)}")
    us = set(U)
    mine = sorted((s for s in S if s.get("secid") in us and str(s.get("tradedate", "")) >= "2008-01-01"), key=lambda s: s["tradedate"])
    print("== P2-3: сплиты/консолидации бумаг v3 с 2008 года (справочник ISS)")
    for s in mine:
        print(f"  {s['tradedate']} {s['secid']}: было {s.get('before')} → стало {s.get('after')}")
    print(f"  всего: {len(mine)}; из них с 2025-01-01: {sum(1 for s in mine if s['tradedate'] >= '2025-01-01')}; "
          f"с 2026-11-24 (форвард): {sum(1 for s in mine if s['tradedate'] >= '2026-11-24')}")
    # ---------------- P2-3: остались ли скачки в рядах исследований
    print("== P2-3: непоправленные скачки в дневных рядах исследований (кэш anomaly-data/d)")
    miss, hard_n, soft_n = [], 0, 0
    for t in U:
        R = load_d(t)
        if R is None:
            miss.append(t)
            continue
        hard = jumps(R, 1 / 3.5, 3.5)
        soft = [j for j in jumps(R, 1 / 1.8, 1.8) if j not in hard]
        hard_n += len(hard)
        soft_n += len(soft)
        sp = [s["tradedate"] for s in mine if s["secid"] == t]
        if hard or soft or sp:
            print(f"  {t}: с {R[0][0][:10]}; сплиты ISS {sp}; скачки >3,5×: {hard}; скачки 1,8–3,5×: {soft[:6]}")
    print(f"  скачков >3,5×: {hard_n}; 1,8–3,5×: {soft_n}; нет ряда в кэше: {miss}")
    # ---------------- P2-4: ликвидность
    print("== P2-4: медиана дневного оборота за 250 дней (замер, кандидат; список бумаг не меняется)")
    liq = {}
    ddir = os.path.join(DATA, "d")
    for fn in os.listdir(ddir) if os.path.isdir(ddir) else []:
        t = fn.split(".")[0]
        if t == "IMOEX":
            continue
        R = load_d(t) or []
        R = [r for r in R if r[0][:10] >= "2025-11-01"]
        if len(R) < 120:
            continue
        v = sorted(float(r[5] or 0) for r in R[-250:])
        liq[t] = v[len(v) // 2]
    rank = sorted(liq, key=lambda t: -liq[t])
    pos = {t: i + 1 for i, t in enumerate(rank)}
    print(f"  бумаг с рядом за год: {len(rank)}")
    for n in (25, 61):
        out = [t for t in rank[:n] if t not in us]
        print(f"  верхние {n} по обороту вне списка v3 ({len(out)}): " + ", ".join(f"{t} #{pos[t]} {liq[t] / 1e6:.0f} млн" for t in out))
    low = sorted((t for t in U), key=lambda t: pos.get(t, 10 ** 6))
    print("  бумаги v3 по месту: " + ", ".join(f"{t} #{pos.get(t, '—')}" for t in low))
    print("  бумаги v3 без ряда за год (не торгуются / ушли): " + ", ".join(t for t in U if t not in pos))
    print("===== ИТОГ SPLIT_SCAN =====")


if __name__ == "__main__":
    main()
