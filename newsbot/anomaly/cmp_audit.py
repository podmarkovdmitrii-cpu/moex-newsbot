# -*- coding: utf-8 -*-
"""Сравнение (не проверка, без перебора): кривая портфеля «до аудита» и «сейчас», 5-мин 2020–2026, сборная + v3×0,5.

«До аудита» — как в №35 (Б), состояние на 24.11.2026: данные E29.load_all (нынешний состав бумаг, дни обвалов отброшены фильтром сбоев),
сделки №30 «как сейчас», портфель exp35.port (вторая позиция по бумаге разрешена), v3 — прогон №35 (состав E9.load) ×0,5 поверх
сборной, без общего потолка для v3.
«Сейчас» — после №39–52в: полный состав (ушедшие с биржи), обвалы в расчёте (exp45.load_full), одна позиция на бумагу,
v3 на полном составе ×0,5, жёсткий общий потолок 150% (exp49.port). Плата за заём не вычитается (≈0,2% в год, №49).
Печатает месячные значения обеих кривых и итоги по годам. Не является индивидуальной инвестиционной рекомендацией.
"""
import json
import os
import subprocess
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "channel"))
import core_daily as CD  # noqa: E402
import exp35 as E35  # noqa: E402
import exp45 as E45  # noqa: E402
import exp48 as E48  # noqa: E402
import exp49 as E49  # noqa: E402
import train as TR  # noqa: E402

log = TR.log


def v3_old():
    import exp9 as E9
    X, Dd, IX, Hh, IXH, ev, Wn = E9.load()
    days = sorted({r[0][:10] for r in IX if pd.Timestamp(r[0][:10]).weekday() < 5})
    sec = {}
    for t, rows in Dd.items():
        rr = [[r[0][:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0)] for r in rows
              if r[4] and pd.Timestamp(r[0][:10]).weekday() < 5]
        if len(rr) >= 60:
            sec[t] = rr
    imo = [[r[0][:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), 0] for r in IX if pd.Timestamp(r[0][:10]).weekday() < 5]
    p_in, p_out = os.path.join(TR.MODELS, "v3_in_cmp.json"), os.path.join(TR.MODELS, "v3_out_cmp.json")
    json.dump(dict(days=days, sec=sec, imoex=imo), open(p_in, "w"))
    subprocess.run(["node", os.path.join(HERE, "v3run.js"), p_in, p_out, "2013-01-01", "1000000"], check=True)
    V = json.load(open(p_out))
    return pd.Series({pd.Timestamp(d): e for d, e, x in V["daily"]}).sort_index(), Dd


def overlay(sb, v3eq, k=0.5):
    """Как бот: результат v3 × k поверх сборной (аддитивно в долях капитала), v3 с начала периода сборной."""
    v = v3eq.reindex(sb.index, method="ffill").bfill()
    return sb + k * (v / v.iloc[0] - 1)


def show(name, s):
    m = E35.metr(s)
    log(f"  {name}: {m['cagr']:+.2%} в год, просадка {m['dd']:.0%}; по годам " + ", ".join(f"{y}: {r:+.1%}" for y, r in m["years"].items()))
    return m


def main():
    t0 = time.time()
    os.makedirs(TR.MODELS, exist_ok=True)
    # ---------- «до аудита» (№35 Б)
    import exp29 as E29
    import exp30 as E30
    VB, Dd0 = v3_old()
    E, R, FE, Dd2, bars, cost = E29.load_all()
    F = E29.Filt(E, FE)
    rows = E30.build(E, R, F, Dd2, bars, cost)
    cur = E30.variants(rows)[("нет", "как сейчас", "свой")]
    trB = [dict(strat=x["strat"], t=x["t"], d_in=x["d_in"], d_out=v[2], ret=float(v[0]), e=x["e"]) for v, x in zip(cur, rows) if v is not None]
    CL0 = {}
    for t in Dd0:
        D = CD.series(Dd0[t])
        CL0[t] = {d.strftime("%Y-%m-%d"): float(c) for d, c in zip(D.d, D.c)}
    days0 = sorted({d.strftime("%Y-%m-%d") for d in VB.index if d >= pd.Timestamp("2020-01-01")} | {z["d_in"] for z in trB if z["d_in"] >= "2020-01-01"})
    A5, _, tk, sk = E35.port(trB, CL0, days0)
    OLD = overlay(A5, VB)
    log(f"«до аудита»: сделок сборной {tk}, вне потолка {sk}; {round(time.time() - t0)} с")
    # ---------- «сейчас»
    rep = {}
    S = E45.load_full(rep)
    T0, CL, days, Dd = S["T"], S["CL"], S["days"], S["Dd"]
    for z in T0:
        z.setdefault("side", 1)
    IX = TR.load_series("d", ["IMOEX"], "2012-01-01", index=("IMOEX",)).get("IMOEX", [])
    V = E48.run_v3(Dd, IX, sorted(Dd), "cmp")
    NEW, st = E49.port([z for z in T0 if z["strat"] in ("S1", "F4", "F2")], CL, days, V, 0.5, cap=1.5, hard=True)
    log("===== Сравнение «до аудита» и «сейчас» (сборная + v3×0,5, 2020–2026) =====")
    mo = show("до аудита", OLD)
    mn = show("сейчас", NEW)
    so = show("до аудита: только сборная", A5)
    idx = pd.to_datetime(days)
    V0 = dict(eq=pd.Series(1.0, index=idx), ex=pd.Series(0.0, index=idx), held={}, list=[])
    sn_, _ = E49.port([z for z in T0 if z["strat"] in ("S1", "F4", "F2")], CL, days, V0, 0.0, cap=1.5, hard=True)
    sn = show("сейчас: только сборная", sn_)
    # месячные значения (последний день месяца), в процентах от начального капитала
    def monthly(s):
        s = s[s.index >= "2020-01-01"]
        m = s.groupby(s.index.to_period("M")).last()
        return {str(k): round((float(v) - 1) * 100, 1) for k, v in m.items()}
    out = dict(old=monthly(OLD), new=monthly(NEW), old_sb=monthly(A5), new_sb=monthly(sn_),
               old_m=dict(cagr=mo["cagr"], dd=mo["dd"]), new_m=dict(cagr=mn["cagr"], dd=mn["dd"]),
               old_sb_m=dict(cagr=so["cagr"], dd=so["dd"]), new_sb_m=dict(cagr=sn["cagr"], dd=sn["dd"]))
    json.dump(out, open(os.path.join(TR.MODELS, "cmp_audit.json"), "w"), ensure_ascii=False, indent=1)
    for k in ("old", "new", "old_sb", "new_sb"):
        log(f"CMP {k} " + json.dumps(out[k], separators=(",", ":")))
    log("===== ИТОГ СРАВНЕНИЯ =====", round(time.time() - t0), "с")


if __name__ == "__main__":
    main()
