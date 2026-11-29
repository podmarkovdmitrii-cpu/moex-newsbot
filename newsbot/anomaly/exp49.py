# -*- coding: utf-8 -*-
"""Проверка №49 (разбор №48): прибавка от v3×1 — при жёстком общем потолке 150%, после платы за заём, при ×0,75 и при росте проскальзывания.

№48 считал v3 так, как работает бот: загрузка v3 входит в общий потолок 150% и блокирует новые сигналы сборной, но сами позиции v3
потолком не ограничиваются (bot.js ведёт v3 отдельно) — поэтому пик общей загрузки 242% (при v3×0,5 — 156%). Здесь:
  загрузка в потолке — как в боте: веса открытых сделок сборной + доля v3 (вес позиций v3 × k), а не стоимость позиций v3 к капиталу сборной
  (в №48 v3 входила в загрузку стоимостью к капиталу сборной — с ростом v3 это завышало загрузку, пик 242%); заём — по фактическому плечу
  (стоимость всех позиций к полному капиталу с v3 и переоценкой);
  потолок «мягкий» (как бот) и «жёсткий» — позиции v3 урезаются, чтобы общая загрузка не превышала 150% (приближение: дневной
  результат v3 × доля, которая влезает; приоритет у уже открытых позиций сборной);
  плата за заём — на загрузку сверх 100% капитала, ключевая ставка ЦБ + 3 п.п. (и + 6 п.п.), по календарным дням;
  доля v3 — ×0,5 / ×0,75 / ×1; проскальзывание v3 — ×1 / ×1,5 / ×2;
  сравнение каждой доли с ×0,5 в ТЕХ ЖЕ условиях (бутстрэп по годам, без 2022);
  диагностика загрузки самой v3 (дни > 100% / > 150%, пики) и вклад модулей v3 при росте проскальзывания.
Данные и сделки сборной — как в №48 (exp45.load_full: полный состав, обвалы, правила бота). Не является индивидуальной инвестиционной рекомендацией.
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "channel"))
import exp35 as E35  # noqa: E402
import exp45 as E45  # noqa: E402
import exp48 as E48  # noqa: E402
import train as TR  # noqa: E402

log = TR.log
W0, PRIO, F2_LOAD, F2_OPEN = E48.W0, E48.PRIO, E48.F2_LOAD, E48.F2_OPEN
NAMES = {"mom": "импульс", "pull": "откат", "sbrk": "шорт пробоя"}


def port(trades, CL, days, v3, k, cap=1.5, hard=False, rate=None, spread=0.0):
    """Как exp48.port, плюс жёсткий потолок для v3 и плата за заём на загрузку сверх 100%."""
    by = {}
    for z in sorted(trades, key=lambda z: (z["d_in"], PRIO[z["strat"]], z["t"])):
        by.setdefault(z["d_in"], []).append(z)
    idx = pd.to_datetime(days)
    v_eq = v3["eq"].reindex(idx, method="ffill").bfill()
    v_eq = (v_eq / v_eq.iloc[0]).values
    v_ex = v3["ex"].reindex(idx, method="ffill").fillna(0).values
    rt = rate.reindex(idx, method="ffill").bfill().values / 100 if rate is not None else np.zeros(len(days))
    cash, vpart, fee, op, eq, load, gross, f_prev = 0.0, 0.0, 0.0, [], [], [], [], 1.0
    taken = skipped = cut = 0
    trim = []
    for j, d in enumerate(days):
        keep = []
        for z in op:
            if z["d_out"] < d:
                cash += z["size"] * z["ret"]
            else:
                keep.append(z)
        op = keep
        if j:
            vpart += k * (v_eq[j] - v_eq[j - 1]) * f_prev
            if rate is not None:
                cd = (idx[j] - idx[j - 1]).days
                over = max(0.0, gross[-1] - eq[-1]) if eq[-1] > 0 else gross[-1]
                c = over * (rt[j] + spread) * cd / 365
                fee += c
        capn = 1 + cash
        a_sz = sum(o["size"] for o in op)
        v_frac = k * v_ex[j]                     # как в боте (_v3_load): доля v3 = вес открытых позиций v3 × k
        f = 1.0
        if hard and v_frac > 0:
            f = max(0.0, min(1.0, (cap - a_sz / capn) / v_frac))
        trim.append(f)
        vfrac = v_frac * f
        vload = vfrac * capn                     # в долях капитала сборной (правило потолка бота)
        vabs = k * v_ex[j] * v_eq[j] * f         # стоимость позиций v3 в ₽ (для займа)
        vheld = v3["held"].get(d, set())
        for z in by.get(d, []):
            if any(o["t"] == z["t"] for o in op) or z["t"] in vheld:
                cut += 1
                continue
            used = (sum(o["size"] for o in op) + vload) / capn
            w = W0[z["strat"]]
            if used + w > cap + 1e-9:
                skipped += 1
                continue
            if z["strat"] == "F2" and (used + w > F2_LOAD + 1e-9 or sum(1 for o in op if o["strat"] == "F2") >= F2_OPEN):
                skipped += 1
                continue
            e = z.get("e") or CL.get(z["t"], {}).get(d)
            if not e:
                skipped += 1
                continue
            op.append(dict(z, size=w * capn, e=e))
            taken += 1
        mtm = 0.0
        for z in op:
            c_ = CL.get(z["t"], {}).get(d)
            if c_ and d >= z["d_in"]:
                mtm += z["size"] * z.get("side", 1) * (c_ / z["e"] - 1)
        f_prev = f
        eq.append(1 + cash + mtm + vpart - fee)
        load.append((sum(o["size"] for o in op) + vload) / max(1e-9, capn))
        gross.append(sum(o["size"] for o in op) + vabs)
    s = pd.Series(eq, index=idx)
    L = np.array(load)
    G = np.array(gross) / np.maximum(1e-9, s.values)     # загрузка к полному капиталу (с v3 и переоценкой) — для займа
    ny = (idx[-1] - idx[0]).days / 365.25
    return s, dict(taken=taken, skipped=skipped, cut=cut, load_mean=float(L.mean()), load_max=float(L.max()),
                   d100=float((L > 1.0).mean()), d150=float((L > 1.5 + 1e-6).mean()), fee_y=float(fee / ny), e_mean=float(G.mean()), e_max=float(G.max()), e100=float((G > 1.0).mean()),
                   trimmed=float(np.mean(np.array(trim) < 0.999)),
                   trim_days=[(days[j], float(f)) for j, f in enumerate(trim) if f < 0.999])


def v3_diag(V, name):
    ex = V["ex"][V["ex"].index >= "2020-01-01"]
    eq = V["eq"]
    r = eq.pct_change()
    top = ex.sort_values(ascending=False).head(5)
    log(f"  {name}: загрузка v3 2020–26 средн. {ex.mean():.0%}, медиана {ex.median():.0%}, дней > 100% {np.mean(ex > 1):.0%}, > 150% {np.mean(ex > 1.5):.1%}; "
        f"пики: " + ", ".join(f"{d.date()} {v:.0%} (день {r.get(d, np.nan):+.1%})" for d, v in top.items()))
    fam = {}
    for x in V["list"]:
        if x[2] < "2020-01-01":
            continue
        f = fam.setdefault(x[0], [0, 0.0, 0.0])
        f[0] += 1
        f[1] += x[5]
        f[2] += x[7]
    log("     модули 2020–26: " + "; ".join(f"{NAMES.get(k, k)} {v[0]} сд., средняя {v[1] / max(1, v[0]):+.2%}, вклад {v[2]:+.1%} капитала" for k, v in fam.items()))
    return dict(mean=float(ex.mean()), d100=float(np.mean(ex > 1)), d150=float(np.mean(ex > 1.5)),
                fam={k: dict(n=v[0], mean=v[1] / max(1, v[0]), pnl=v[2]) for k, v in fam.items()})


def main():
    t0 = time.time()
    os.makedirs(TR.MODELS, exist_ok=True)
    rep = {}
    S = E45.load_full(rep)
    T0, CL, days, Dd = S["T"], S["CL"], S["days"], S["Dd"]
    for z in T0:
        z.setdefault("side", 1)
    log(f"сделок сборной {len(T0)}; {round(time.time() - t0)} с")
    import exp37 as E37
    try:
        kr, src = E37.key_rate([])
    except Exception as ex:      # noqa: BLE001
        kr, src = pd.Series(dtype=float), f"ошибка {ex}"
    if src != "cbr.ru" or kr.empty:
        kr = pd.Series({pd.Timestamp("2013-01-01"): 16.0})
        log(f"ключевая ставка недоступна ({src}) — берём 16% на весь период (консервативно)")
    rep["ставка"] = src
    IX = TR.load_series("d", ["IMOEX"], "2012-01-01", index=("IMOEX",)).get("IMOEX", [])
    allt = sorted(Dd)
    log("===== v3: загрузка и модули при разном проскальзывании =====")
    V = {}
    for sk in (1, 1.5, 2):
        V[sk] = E48.run_v3(Dd, IX, allt, f"s{sk}", slip=sk)
        rep[f"v3 проск. ×{sk}"] = dict(diag=v3_diag(V[sk], f"v3 проскальзывание ×{sk}"), **E48.v3_stats(V[sk], f"v3 проскальзывание ×{sk}", S["gset"]))
    log("===== Смеси: доля v3 × потолок × заём × проскальзывание (сравнение с ×0,5 в тех же условиях) =====")
    res = {}
    for sk in (1, 1.5, 2):
        for hard in (False, True):
            for bor, spread in (("без займа", None), ("заём: ключевая + 3 п.п.", 0.03), ("заём: ключевая + 6 п.п.", 0.06)):
                sc = f"проск. ×{sk}, потолок {'жёсткий' if hard else 'как бот'}, {bor}"
                base = None
                for k in (0.5, 0.75, 1.0):
                    s, st = port(T0, CL, days, V[sk], k, hard=hard, rate=kr if spread is not None else None, spread=spread or 0.0)
                    m = E35.metr(s)
                    row = dict(cagr=m["cagr"], dd=m["dd"], calmar=m["calmar"], worst=m["worst"], years=m["years"], **st)
                    line = (f"  {sc} | v3×{k}: {m['cagr']:+.2%} в год, просадка {m['dd']:.0%}, д/п {m['calmar']:.2f}; загрузка средн. {st['load_mean']:.0%}, "
                            f"макс. {st['load_max']:.0%}, дней > 100% {st['d100']:.0%}, > 150% {st['d150']:.0%}; к полному капиталу средн. {st['e_mean']:.0%}, макс. {st['e_max']:.0%}, с займом {st['e100']:.0%} дней; v3 урезана {st['trimmed']:.0%} дней; "
                            f"заём {st['fee_y']:.2%} капитала в год; сделок сборной {st['taken']} (вне потолка {st['skipped']})")
                    if base is None:
                        base = m
                    else:
                        b = E48.boot(base, m)
                        row["vs05"] = b
                        line += f"\n       к ×0,5: {b['mean']:+.2%}/год, 90% [{b['lo90']:+.2%}; {b['hi90']:+.2%}], лучше в {b['better']} из {b['ny']} лет, без 2022 {b['no22']:+.2%}"
                    log(line)
                    res[f"{sc} | v3×{k}"] = row
    rep["смеси"] = res
    json.dump(rep, open(os.path.join(TR.MODELS, "exp49_report.json"), "w"), ensure_ascii=False, indent=1, default=str)
    log("===== ИТОГ ПРОВЕРКИ №49 =====", round(time.time() - t0), "с")


if __name__ == "__main__":
    main()
