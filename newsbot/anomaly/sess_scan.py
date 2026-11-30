# -*- coding: utf-8 -*-
"""Аудит, партия 3, пункт «сессии» (только чтение): от какой цены считается ход у S1/F4/F2.

Живой бот: ход = LAST / PREVPRICE − 1 (PREVPRICE — котировки ISS), сигналы 10:00–18:00.
Исследования (exp12.events): ход = часовое закрытие / последнее часовое закрытие вчера − 1; проверки на часах 10–17;
H0/L0 — все часы дня до сигнала (с 2025 — и утренняя сессия 07–09).
Замер:
1) какие часы есть в часовых рядах исследований по годам (утро 07–09, вечер 19–23);
2) сделки и сигналы журнала живого счёта: prev (PREVPRICE) против последнего часового закрытия вчера (как в исследованиях),
   дневного закрытия и официальной цены закрытия (LEGALCLOSEPRICE, история ISS);
3) по 20 ликвидным бумагам за 60 дней: расхождение «последнее часовое закрытие вчера» и LEGALCLOSEPRICE.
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
from common import iss, table  # noqa: E402

DATA = os.environ.get("ANOM_DATA") or os.path.join(HERE, "data")
STATE = os.environ.get("STATE_DIRS", "newsbot-state:channel-state").split(":")


def load(kind, t):
    p = os.path.join(DATA, kind, t + ".json.gz")
    if not os.path.exists(p):
        return []
    with gzip.open(p, "rt") as f:
        return json.load(f)


def hist(t, frm):
    out, start = {}, 0
    while True:
        js = iss(f"history/engines/stock/markets/shares/boards/TQBR/securities/{t}.json", **{"from": frm, "start": start,
                 "history.columns": "TRADEDATE,CLOSE,LEGALCLOSEPRICE,LEGALOPENPRICE,OPEN"})
        part = table(js, "history")
        for r in part:
            out[r["TRADEDATE"]] = r
        if len(part) < 100:
            break
        start += len(part)
    return out


def lasthour(H):
    """день → (последнее часовое закрытие, час последней свечи, последнее закрытие основной сессии ≤ 18 ч)."""
    by = {}
    for r in H:
        d, hr = r[0][:10], int(r[0][11:13])
        x = by.setdefault(d, [None, -1, None])
        if hr >= x[1]:
            x[0], x[1] = float(r[4]), hr
        if hr <= 18:
            x[2] = float(r[4])
    return by


def q(v):
    if not v:
        return "—"
    v = sorted(v)
    return f"медиана {S.median(v):.3%}, 90% {v[int(0.9 * (len(v) - 1))]:.3%}, макс {v[-1]:.3%}, n={len(v)}"


def main():
    # ---------- 1) часы в рядах исследований
    print("== 1) часы в часовых рядах исследований (кэш anomaly-data/h), доля дней с барами")
    files = sorted(glob.glob(os.path.join(DATA, "h", "*.json.gz")))
    print(f"  рядов: {len(files)}")
    cnt = {}
    for f in files[:60]:
        t = os.path.basename(f)[:-8]
        if t == "IMOEX":
            continue
        for r in load("h", t):
            y, d, hr = r[0][:4], r[0][:10], int(r[0][11:13])
            c = cnt.setdefault(y, {"d": set(), "am": set(), "pm": set(), "hr": {}})
            c["d"].add((t, d))
            if hr < 10:
                c["am"].add((t, d))
            if hr >= 19:
                c["pm"].add((t, d))
            c["hr"][hr] = c["hr"].get(hr, 0) + 1
    for y in sorted(cnt):
        c = cnt[y]
        n = max(1, len(c["d"]))
        print(f"  {y}: дней {n}; с утренними барами (<10 ч) {len(c['am']) / n:.0%}; с вечерними (≥19 ч) {len(c['pm']) / n:.0%}; часы {sorted(c['hr'])}")
    # ---------- 2) журнал живого счёта
    print("== 2) живой счёт: prev (PREVPRICE) против цен вчера")
    rows = []
    for base in STATE:
        for f in glob.glob(os.path.join(base, "**", "paper_anom.json"), recursive=True):
            st = json.load(open(f, encoding="utf-8"))
            for x in st.get("trades", []) + st.get("orders", []):
                if x.get("prev") and x.get("day"):
                    rows.append((x["t"], x["day"], float(x["prev"]), x.get("strat", "S1")))
    rows = sorted(set(rows))
    print(f"  записей с prev: {len(rows)}")
    cache_h, cache_hist = {}, {}
    dif = {"lasthour": [], "close": [], "legal": [], "main18": []}
    for t, day, prev, strat in rows:
        if t not in cache_h:
            try:
                from common import candles
                B = candles(f"engines/stock/markets/shares/boards/TQBR/securities/{t}/candles.json", 40, 60)
                cache_h[t] = lasthour([[b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]] for b in B])
            except Exception as e:  # noqa: BLE001
                print("  нет часовых", t, e)
                cache_h[t] = {}
            try:
                cache_hist[t] = hist(t, (dt.date.today() - dt.timedelta(days=45)).isoformat())
            except Exception as e:  # noqa: BLE001
                print("  нет истории", t, e)
                cache_hist[t] = {}
        prevd = max([d for d in cache_hist[t] if d < day] or [None]) if cache_hist[t] else None
        if not prevd:
            continue
        lh = cache_h[t].get(prevd)
        h = cache_hist[t][prevd]
        line = f"  {day} {strat} {t}: prev {prev}"
        if lh:
            dif["lasthour"].append(abs(prev / lh[0] - 1))
            line += f"; последняя часовая вчера {lh[0]} (час {lh[1]})"
            if lh[2]:
                dif["main18"].append(abs(prev / lh[2] - 1))
        if h.get("CLOSE"):
            dif["close"].append(abs(prev / float(h["CLOSE"]) - 1))
            line += f"; CLOSE {h['CLOSE']}"
        if h.get("LEGALCLOSEPRICE"):
            dif["legal"].append(abs(prev / float(h["LEGALCLOSEPRICE"]) - 1))
            line += f"; LEGALCLOSE {h['LEGALCLOSEPRICE']}"
        print(line)
    for k, v in dif.items():
        print(f"  |prev / {k} − 1|: {q(v)}")
    # ---------- 3) 20 ликвидных бумаг за 60 дней
    print("== 3) последняя часовая свеча дня (как prev в исследованиях) против LEGALCLOSEPRICE, 20 бумаг, 60 дней")
    top = "SBER GAZP LKOH T VTBR ROSN NVTK YDEX GMKN SMLT PLZL OZON TATN X5 MAGN AFKS RUAL VKCO ALRS SNGSP".split()
    d1, d2, hrs = [], [], {}
    for t in top:
        try:
            from common import candles
            B = candles(f"engines/stock/markets/shares/boards/TQBR/securities/{t}/candles.json", 90, 60)
            LH = lasthour([[b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]] for b in B])
            Hs = hist(t, (dt.date.today() - dt.timedelta(days=90)).isoformat())
        except Exception as e:  # noqa: BLE001
            print("  нет данных", t, e)
            continue
        for d, (lc, hr, m18) in LH.items():
            h = Hs.get(d)
            if not h or not h.get("LEGALCLOSEPRICE"):
                continue
            hrs[hr] = hrs.get(hr, 0) + 1
            d1.append(abs(lc / float(h["LEGALCLOSEPRICE"]) - 1))
            if m18:
                d2.append(abs(m18 / float(h["LEGALCLOSEPRICE"]) - 1))
    print(f"  час последней свечи дня: {dict(sorted(hrs.items()))}")
    print(f"  |последняя часовая / LEGALCLOSE − 1|: {q(d1)}; доля > 0,5%: {sum(1 for x in d1 if x > 0.005) / max(1, len(d1)):.0%}")
    print(f"  |закрытие часа ≤ 18 / LEGALCLOSE − 1|: {q(d2)}")
    print("===== ИТОГ SESS_SCAN =====")


if __name__ == "__main__":
    main()
