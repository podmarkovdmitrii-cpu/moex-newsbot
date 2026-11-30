# -*- coding: utf-8 -*-
"""Аудит, партия 3 (только чтение): сопоставимость сделок живого счёта с исследованиями.

1) Строка 39 карты: подтвердился бы каждый живой сигнал S1/F4/F2 на закрытии часа, как в исследованиях (exp12.events:
   ход к вчерашнему закрытию минус ход IMOEX на закрытии часа c, c = 10…17, порог max(4/6/8% по эшелону, 3σ за 60 дней)).
   Порог 3σ оценивается по дневным закрытиям ISS за 60 дней (в журнале sd60 не хранится) — приближение.
2) Срок удержания: живой счёт считает срок по будням календаря (_wd_after), исследования — по торговым дням бумаги
   (exp18.trading_days: дневные свечи, будни). Сколько окон 5/10/20 дней 2020–2026 захватывает будний день без торгов
   (праздник) и на сколько торговых дней короче держит живой счёт; то же для сделок журнала.
Не является индивидуальной инвестиционной рекомендацией.
"""
import datetime as dt
import glob
import gzip
import json
import os
import statistics as S
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "channel"))
from common import candles  # noqa: E402

DATA = os.environ.get("ANOM_DATA") or os.path.join(HERE, "data")
STATE = os.environ.get("STATE_DIRS", "newsbot-state:channel-state").split(":")
THR = {1: 0.04, 2: 0.06, 3: 0.08}


def hourly(t, index=False):
    p = f"engines/stock/markets/{'index' if index else 'shares'}/{'' if index else 'boards/TQBR/'}securities/{t}/candles.json"
    B = candles(p, 45, 60)
    out = {}
    for b in B:
        out.setdefault(b["t"][:10], {})[int(b["t"][11:13])] = float(b["c"])
    return out


def daily(t):
    p = f"engines/stock/markets/shares/boards/TQBR/securities/{t}/candles.json"
    return [(b["t"][:10], float(b["c"])) for b in candles(p, 160, 24)]


def wd_after(d, n):
    while n > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def main():
    recs = []
    for base in STATE:
        for f in glob.glob(os.path.join(base, "**", "paper_anom.json"), recursive=True):
            st = json.load(open(f, encoding="utf-8"))
            for x in st.get("trades", []) + st.get("orders", []):
                if x.get("sig_at") and x.get("prev") and x.get("exc") is not None:
                    recs.append(x)
    seen, R = set(), []
    for x in recs:
        k = (x.get("strat", "S1"), x["t"], x["day"])
        if k not in seen:
            seen.add(k)
            R.append(x)
    print(f"== 1) сигналы журнала: {len(R)}")
    ix = hourly("IMOEX", index=True)
    cache = {}
    conf, unconf = [], []
    for x in sorted(R, key=lambda z: z["sig_at"]):
        t, day = x["t"], x["day"]
        if t not in cache:
            try:
                cache[t] = (hourly(t), daily(t))
            except Exception as e:  # noqa: BLE001
                print("  нет данных", t, e)
                cache[t] = ({}, [])
        H, D = cache[t]
        wkd = dt.date.fromisoformat(day).weekday() >= 5
        prevd = max([d for d in H if d < day] or [None])
        ixp = ix.get(max([d for d in ix if d < day] or ["0"]), {})
        ixprev = ixp[max(ixp)] if ixp else None
        closes = [c for d, c in D if d < day][-61:]
        rets = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
        sd60 = S.pstdev(rets) if len(rets) >= 20 else 0.0
        thr = max(THR.get(int(x.get("tier") or 3), 0.08), 3 * sd60)
        s = 1 if x["exc"] > 0 else -1
        h0 = int(x["sig_at"][11:13])
        first = None
        if not wkd and prevd and ixprev:
            prev = float(x["prev"])
            for c in range(10, 18):
                if c < h0 or c not in H.get(day, {}) or c not in ix.get(day, {}):
                    continue
                cx = (H[day][c] / prev - 1) - (ix[day][c] / ixprev - 1)
                if s * cx >= thr:
                    first = c
                    break
        ret = x.get("ret")
        tag = "выходной — исследования не видят" if wkd else (f"подтверждён на закрытии часа {first}" if first is not None else "НЕ подтверждён до 18:00")
        print(f"  {day} {x.get('strat', 'S1')} {t}: сигнал {x['sig_at'][11:16]}, к индексу {x['exc']:+.1%}, порог ≈{thr:.1%} (3σ {3 * sd60:.1%}); {tag}"
              + (f"; результат {ret:+.2%}" if isinstance(ret, (int, float)) else "") + (f"; {x.get('status')}" if x.get("status") else ""))
        (conf if first is not None else unconf).append(ret if isinstance(ret, (int, float)) else None)
    n = len(conf) + len(unconf)
    print(f"  подтверждены на закрытии часа: {len(conf)} из {n}; не подтверждены (включая выходные): {len(unconf)}")
    for name, v in (("подтверждённые", conf), ("неподтверждённые", unconf)):
        v = [z for z in v if z is not None]
        if v:
            print(f"  закрытые {name}: {len(v)}, средняя {S.mean(v):+.2%}")
    # ---------- 2) срок удержания: будни календаря против торговых дней
    print("== 2) срок удержания: будни календаря (живой счёт) против торговых дней (исследования)")
    p = os.path.join(DATA, "d", "IMOEX.json.gz")
    tdays = []
    if os.path.exists(p):
        with gzip.open(p, "rt") as f:
            tdays = sorted({r[0][:10] for r in json.load(f) if r[0][:10] >= "2020-01-01" and dt.date.fromisoformat(r[0][:10]).weekday() < 5})
    else:
        tdays = sorted({d for d, _ in daily("SBER")})
    ts = set(tdays)
    hol = []
    d = dt.date.fromisoformat(tdays[0])
    while d.isoformat() <= tdays[-1]:
        if d.weekday() < 5 and d.isoformat() not in ts:
            hol.append(d.isoformat())
        d += dt.timedelta(days=1)
    print(f"  торговых будней {len(tdays)} ({tdays[0]} — {tdays[-1]}); будних дней без торгов: {len(hol)}; по годам: "
          + ", ".join(f"{y}: {sum(1 for h in hol if h[:4] == y)}" for y in sorted({h[:4] for h in hol})))
    idx = {d: i for i, d in enumerate(tdays)}
    for n in (5, 10, 20):
        short = []
        for i, d0 in enumerate(tdays[:-n - 10]):
            last = wd_after(dt.date.fromisoformat(d0), n).isoformat()
            k = sum(1 for d in tdays[i + 1: i + n + 10] if d <= last)      # торговых дней, которые реально прошли до «дня срока»
            short.append(n - k)
        aff = [z for z in short if z > 0]
        print(f"  срок {n} дн.: окон {len(short)}, короче хотя бы на 1 торговый день — {len(aff) / len(short):.0%}; "
              f"в среднем по затронутым −{S.mean(aff) if aff else 0:.1f} дн., максимум −{max(short)} дн.")
    print("  сделки журнала (закрытые по сроку):")
    for x in recs:
        if x.get("reason") in ("срок",) or (x.get("exit") and x.get("last_day") and x.get("reason") != "тейк"):
            d0 = x["day"]
            k = sum(1 for d in tdays if d0 < d <= x["last_day"])
            hold = {"S1": 5, "F2": 10, "F4": 20}.get(x.get("strat", "S1"), 0)
            print(f"   {x.get('strat', 'S1')} {x['t']} {d0} → {x['last_day']}: торговых дней {k} из {hold}")
    print("===== ИТОГ SIG_SCAN =====")


if __name__ == "__main__":
    main()
