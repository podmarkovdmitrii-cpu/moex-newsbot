# -*- coding: utf-8 -*-
"""Проверка №48: какую прежнюю стратегию добавить к сборной (S1 + F4 + F2) — все этапы аудита (как №39–47) для кандидатов и их смеси.

Кандидаты (из прежних проверок, которые дали плюс):
  v3     — «Режимная: импульс + откат + шорт пробоя» (strategy.json + regime.js; сейчас на счёте ×0,5 поверх сборной — №35/36);
  v3mom  — только модуль «импульс лидеров» из v3 (92% прибыли v3 по №36; прежний rg_mom);
  Ш5     — шорт аномального падения на 5 дн. при спокойном рынке накануне и низкой волатильности бумаги (№17, №22);
  S1+    — S1 с выходом «тейк +15%, до 10 дн.» вместо «+25% хода, до 5 дн.» (№20, №22) — замена S1, а не добавка.
Не берутся (слабые по прежним проверкам): трендовый сканер №24/25 (+3,4%/год 2020–26, просадка −29%), «трейдер ≤ 15 дней»
(финал 2025–26 −9,4%, вся история +5,3%), прочие режимные связки (не прошли финал).

Этапы — как для действующей стратегии:
  1) полный состав: бумаги, ушедшие с биржи (№43/45), и дни обвалов в расчёте (№42) — данные exp45.load_full;
  2) одна позиция на бумагу (V1, №40) — общая для всех стратегий, включая позиции v3;
  3) общий потолок загрузки 150% (v3 входит в загрузку, как в боте), размер от капитала по закрытым (B1-4);
  4) линейка шума: бутстрэп по годам разницы с текущей конфигурацией (сборная + v3×0,5), без 2022 г. (№41);
  5) по годам — режим или эрозия (№46);
  6) задержка 5/20 мин (№47) для сделок на 5-мин барах; для v3 — проскальзывание ×2/×3;
  7) отпечаток данных (№42).
v3 — дневные свечи того же полного состава; отдельно — v3 только на нынешнем составе (смещение выживших v3).
Шорт: плата за заём 0,05% в день (как в regime.js). Не является индивидуальной инвестиционной рекомендацией.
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
import exp35 as E35  # noqa: E402
import exp45 as E45  # noqa: E402
import exp47 as E47  # noqa: E402
import train as TR  # noqa: E402

log = TR.log
SHORT_DAY = 0.0005
W0 = {"S1": 0.05, "S1+": 0.05, "F4": 0.05, "F2": 0.025, "Ш5": 0.025}
PRIO = {"S1": 0, "S1+": 0, "F4": 1, "Ш5": 2, "F2": 3}
CAP, F2_LOAD, F2_OPEN = 1.5, 1.0, 2


# ---------------------------------------------------------------- сделки кандидатов на 5-мин барах
def cand_trades(E, Dd, bars, cost, gset, crash_keys):
    """Ш5 и S1+ по точному секвенсору бота (E30.seq_full: вход через 5 мин после часа сигнала, лимит S1 — по минимуму бара)."""
    import exp30 as E30
    out = []
    yr = E.d.dt.year.values
    for i in np.where(yr >= 2020)[0]:
        r = E.iloc[i]
        d0 = r.d.strftime("%Y-%m-%d")
        tag = dict(gone=r.t in gset, crash=(r.t, d0) in crash_keys)
        if r.s > 0:
            q = E30.seq_full(r, Dd, bars, 10, True)
            if q is None:
                continue
            e, a, dts, days, d_in = q
            tp = e * 1.15
            hit = np.nonzero(a[:, 1] >= tp)[0]
            if len(hit):
                ret, d_out = tp / e - 1 - cost[i], dts[int(hit[0])]
            else:
                ret, d_out = a[-1, 3] / e - 1 - cost[i], days[-1]
            out.append(dict(strat="S1+", side=1, t=r.t, d=d0, d_in=d_in, d_out=d_out, ret=float(ret), e=float(e), **tag))
        else:
            ma = r.get("mkt_absx1")
            sd = r.get("sd5")
            calm = (ma if ma == ma and ma is not None else 1) < 0.0214 and (sd if sd == sd and sd is not None else 1) < 0.0299
            if not calm:
                continue
            q = E30.seq_full(r, Dd, bars, 5, False)
            if q is None:
                continue
            e, a, dts, days, d_in = q
            ret = 1 - a[-1, 3] / e - cost[i] - SHORT_DAY * 7      # 5 торговых ≈ 7 календарных дней займа
            out.append(dict(strat="Ш5", side=-1, t=r.t, d=d0, d_in=d_in, d_out=days[-1], ret=float(ret), e=float(e), **tag))
    return out


# ---------------------------------------------------------------- v3
def run_v3(Dd, IX, tickers, tag, slip=1, fams=None):
    days = sorted({r[0][:10] for r in IX if pd.Timestamp(r[0][:10]).weekday() < 5})
    sec = {}
    for t in tickers:
        rows = Dd.get(t) or []
        rr = [[r[0][:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0)] for r in rows
              if r[4] and r[1] and pd.Timestamp(r[0][:10]).weekday() < 5]
        if len(rr) >= 60:
            sec[t] = rr
    imo = [[r[0][:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), 0] for r in IX if pd.Timestamp(r[0][:10]).weekday() < 5]
    p_in, p_out = os.path.join(TR.MODELS, f"v3_in_{tag}.json"), os.path.join(TR.MODELS, f"v3_out_{tag}.json")
    json.dump(dict(days=days, sec=sec, imoex=imo), open(p_in, "w"))
    args = ["node", os.path.join(HERE, "v3run.js"), p_in, p_out, "2013-01-01", "1000000", "1", str(slip)] + ([fams] if fams else [])
    subprocess.run(args, check=True)
    V = json.load(open(p_out))
    eq = pd.Series({pd.Timestamp(d): e for d, e, x in V["daily"]}).sort_index()
    ex = pd.Series({pd.Timestamp(d): x for d, e, x in V["daily"]}).sort_index()
    held = {}
    for x in V["list"]:
        t = x[10] if len(x) > 10 else None
        if not t:
            continue
        for d in pd.bdate_range(x[2], x[3]):
            held.setdefault(d.strftime("%Y-%m-%d"), set()).add(t)
    return dict(eq=eq, ex=ex, held=held, list=V["list"], n_sec=len(sec))


def v3_stats(V, name, gset=frozenset()):
    rep = {}
    for a, b in (("2013-01-01", "2026-12-31"), ("2020-01-01", "2026-12-31"), ("2024-01-01", "2026-12-31")):
        s = V["eq"][(V["eq"].index >= a) & (V["eq"].index <= b)]
        if len(s) > 50:
            m = E35.metr(s)
            rep[a[:4]] = m
    L = V["list"]
    g = [x for x in L if len(x) > 10 and x[10] in gset]
    m13, m20 = rep.get("2013"), rep.get("2020")
    log(f"  {name}: бумаг {V['n_sec']}, сделок {len(L)}; 2013–26 {m13['cagr']:+.2%} в год, просадка {m13['dd']:.0%}; "
        f"2020–26 {m20['cagr']:+.2%}, {m20['dd']:.0%}; 2024–26 {rep['2024']['cagr']:+.2%}"
        + (f"; сделок по ушедшим {len(g)}, средняя {np.mean([x[5] for x in g]):+.2%}, вклад {sum(x[7] for x in g):+.1%} капитала" if g else "; сделок по ушедшим 0")
        + "; по годам " + ", ".join(f"{y}: {r:+.1%}" for y, r in m13["years"].items()))
    return dict(per={k: dict(cagr=v["cagr"], dd=v["dd"], years=v["years"]) for k, v in rep.items()}, n=len(L), n_gone=len(g))


# ---------------------------------------------------------------- портфель
def port(trades, CL, days, W=W0, v3=None, k=0.0, cap=CAP):
    """Правила бота: одна позиция на бумагу (включая v3), потолок загрузки cap с учётом v3, F2 ≤ 100% и ≤ 2 открытых,
    размер = доля × (1 + закрытый результат сборной), переоценка по закрытиям; v3 — дневная кривая ×k поверх (как tot_m в боте)."""
    by = {}
    for z in sorted(trades, key=lambda z: (z["d_in"], PRIO[z["strat"]], z["t"])):
        if z["strat"] in W:
            by.setdefault(z["d_in"], []).append(z)
    v_eq = v_ex = None
    if v3 is not None and k:
        idx = pd.to_datetime(days)
        v_eq = v3["eq"].reindex(idx, method="ffill").bfill()
        v_ex = v3["ex"].reindex(idx, method="ffill").fillna(0)
        v_eq = v_eq / v_eq.iloc[0]
    cash, op, eq, taken, skipped, cut, load = 0.0, [], [], 0, 0, 0, []
    for j, d in enumerate(days):
        keep = []
        for z in op:
            if z["d_out"] < d:
                cash += z["size"] * z["ret"]
            else:
                keep.append(z)
        op = keep
        capn = 1 + cash
        vpart = k * (v_eq.iloc[j] - 1) if v_eq is not None else 0.0
        vload = k * v_ex.iloc[j] * v_eq.iloc[j] if v_eq is not None else 0.0
        vheld = v3["held"].get(d, set()) if v_eq is not None else set()
        for z in by.get(d, []):
            if any(o["t"] == z["t"] for o in op) or z["t"] in vheld:
                cut += 1
                continue
            used = (sum(o["size"] for o in op) + vload) / capn
            w = W[z["strat"]]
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
            c = CL.get(z["t"], {}).get(d)
            if c and d >= z["d_in"]:
                mtm += z["size"] * z.get("side", 1) * (c / z["e"] - 1)
        eq.append(1 + cash + mtm + vpart)
        load.append((sum(o["size"] for o in op) + vload) / max(1e-9, capn))
    s = pd.Series(eq, index=pd.to_datetime(days))
    return s, dict(taken=taken, skipped=skipped, cut=cut, load_max=float(max(load)), load_mean=float(np.mean(load)))


def boot(a, b, seed=48):
    ys = sorted(set(a["years"]) & set(b["years"]))
    dif = np.array([b["years"][y] - a["years"][y] for y in ys])
    rng = np.random.default_rng(seed)
    bs = np.array([dif[rng.integers(0, len(dif), len(dif))].mean() for _ in range(5000)])
    no22 = np.array([b["years"][y] - a["years"][y] for y in ys if y != 2022])
    return dict(mean=float(dif.mean()), lo90=float(np.percentile(bs, 5)), hi90=float(np.percentile(bs, 95)),
                better=int((dif > 0.0005).sum()), ny=len(ys), no22=float(no22.mean()) if len(no22) else None)


def show(name, s, st, base=None):
    m = E35.metr(s)
    worst = s.pct_change().dropna().sort_values().head(3)
    line = (f"  {name}: {m['cagr']:+.2%} в год, просадка {m['dd']:.0%}, доходность/просадка {m['calmar']:.2f}, худший год {m['worst']:+.1%}, "
            f"лет в плюсе {m['pos']}/{m['ny']}; сделок {st['taken']}, вне потолка {st['skipped']}, отсечено «одна на бумагу» {st['cut']}, "
            f"загрузка средн. {st['load_mean']:.0%} / макс. {st['load_max']:.0%}; худшие дни " + ", ".join(f"{d.date()} {v:+.1%}" for d, v in worst.items()))
    out = dict(cagr=m["cagr"], dd=m["dd"], calmar=m["calmar"], worst=m["worst"], years=m["years"], **st)
    if base is not None:
        b = boot(base, m)
        out["vs"] = b
        line += (f"\n     против «сборная + v3×0,5»: {b['mean']:+.2%}/год, 90% [{b['lo90']:+.2%}; {b['hi90']:+.2%}], лучше в {b['better']} из {b['ny']} лет, "
                 f"без 2022: {b['no22']:+.2%}/год")
    log(line)
    log("     по годам: " + ", ".join(f"{y}: {r:+.1%}" for y, r in m["years"].items()))
    return out


def by_year(L, name):
    df = pd.DataFrame(L)
    if df.empty:
        log(f"  {name}: сделок нет")
        return {}
    df["y"] = df.d_in.str[:4]
    res = {}
    parts = []
    for y, g in df.groupby("y"):
        res[y] = dict(n=int(len(g)), mean=float(g.ret.mean()), win=float((g.ret > 0).mean()))
        parts.append(f"{y}: {len(g)} сд. {g.ret.mean():+.2%} ({(g.ret > 0).mean():.0%})")
    sv = df[~df.gone & ~df.crash].ret
    gn = df[df.gone].ret
    cr = df[df.crash].ret
    log(f"  {name}: всего {len(df)} сд., {df.ret.mean():+.2%} (медиана {df.ret.median():+.2%}, прибыльных {(df.ret > 0).mean():.0%}, худшая {df.ret.min():+.1%}); "
        f"выжившие {len(sv)} {sv.mean():+.2%}; ушедшие {len(gn)}" + (f" {gn.mean():+.2%}" if len(gn) else "") + f"; бывшие «сбои» {len(cr)}"
        + (f" {cr.mean():+.2%}" if len(cr) else "") + "\n     по годам: " + "; ".join(parts))
    return dict(n=int(len(df)), mean=float(df.ret.mean()), surv=float(sv.mean()) if len(sv) else None,
                gone=float(gn.mean()) if len(gn) else None, n_gone=int(len(gn)), years=res)


def main():
    t0 = time.time()
    os.makedirs(TR.MODELS, exist_ok=True)
    rep = {}
    S = E45.load_full(rep)          # полный состав, обвалы в расчёте, точные правила бота; rep["версия данных"] — отпечаток
    T0, CL, days, E, Dd = S["T"], S["CL"], S["days"], S["E"], S["Dd"]
    for z in T0:
        z.setdefault("side", 1)
    log(f"сделок сборной {len(T0)}; {round(time.time() - t0)} с")
    # ---------- 1. кандидаты на 5-мин барах
    C0 = cand_trades(E, Dd, S["bars"], S["cost"], S["gset"], S["crash_keys"])
    log("===== Сделки кандидатов (2020–2026, полный состав, обвалы в расчёте) =====")
    rep["сделки"] = {k: by_year([z for z in C0 if z["strat"] == k], k) for k in ("Ш5", "S1+")}
    rep["сделки"]["S1"] = by_year([z for z in T0 if z["strat"] == "S1"], "S1 (для сравнения)")
    # ---------- 2. v3 на дневных свечах
    log("===== v3 на дневных свечах =====")
    IX = TR.load_series("d", ["IMOEX"], "2012-01-01", index=("IMOEX",)).get("IMOEX", [])
    cur = set(TR.universe())
    allt = sorted(Dd)
    V = {}
    V["v3 нынешний состав"] = run_v3(Dd, IX, [t for t in allt if t in cur], "cur")
    V["v3 полный состав"] = run_v3(Dd, IX, allt, "full")
    V["v3mom полный состав"] = run_v3(Dd, IX, allt, "mom", fams="mom")
    V["v3 проскальзывание ×2"] = run_v3(Dd, IX, allt, "slip2", slip=2)
    V["v3 проскальзывание ×3"] = run_v3(Dd, IX, allt, "slip3", slip=3)
    rep["v3"] = {k: v3_stats(v, k, S["gset"]) for k, v in V.items()}
    v3, v3m = V["v3 полный состав"], V["v3mom полный состав"]
    # ---------- 3. смеси
    log("===== Смеси: 5-мин 2020–2026, правила бота, общий потолок 150%, одна позиция на бумагу (включая v3) =====")
    T1 = T0 + C0
    base_T = [z for z in T1 if z["strat"] in ("S1", "F2", "F4")]
    plus_T = [z for z in T1 if z["strat"] in ("S1+", "F2", "F4")]
    W5 = dict(W0, **{"Ш5": 0.05})
    MIX = [
        ("сборная (S1+F4+F2)", base_T, W0, None, 0),
        ("сборная + v3×0,5 (сейчас)", base_T, W0, v3, 0.5),
        ("сборная + v3×1", base_T, W0, v3, 1.0),
        ("сборная + v3mom×0,5", base_T, W0, v3m, 0.5),
        ("сборная + v3mom×1", base_T, W0, v3m, 1.0),
        ("сборная + Ш5 2,5%", T1, W0, None, 0),
        ("сборная (S1→S1+)", plus_T, W0, None, 0),
        ("сборная + Ш5 2,5% + v3×0,5", [z for z in T1 if z["strat"] != "S1+"], W0, v3, 0.5),
        ("сборная + Ш5 5% + v3×0,5", [z for z in T1 if z["strat"] != "S1+"], W5, v3, 0.5),
        ("сборная (S1→S1+) + v3×0,5", plus_T, W0, v3, 0.5),
        ("сборная (S1→S1+) + Ш5 2,5% + v3×0,5", [z for z in T1 if z["strat"] != "S1"], W0, v3, 0.5),
        ("сборная + Ш5 2,5% + v3mom×0,5", [z for z in T1 if z["strat"] != "S1+"], W0, v3m, 0.5),
        ("сборная + Ш5 2,5% + v3×1", [z for z in T1 if z["strat"] != "S1+"], W0, v3, 1.0),
        ("только v3×1 (для сравнения)", [], W0, v3, 1.0),
    ]
    res = {}
    s_cur, st_cur = port(base_T, CL, days, W0, v3, 0.5)
    m_cur = E35.metr(s_cur)
    for nm, L, W, vv, k in MIX:
        if "Ш5" not in nm:
            L = [z for z in L if z["strat"] != "Ш5"]
        s, st = port(L, CL, days, W, vv, k)
        res[nm] = show(nm, s, st, None if nm == "сборная + v3×0,5 (сейчас)" else m_cur)
    rep["смеси"] = res
    # ---------- 4. потолок для лучшей смеси с v3×1 (хвостовой риск)
    log("===== Потолок загрузки для смесей с v3×1 =====")
    for capx in (1.5, 2.0):
        for nm, L, k in (("сборная + v3×1", base_T, 1.0), ("сборная + Ш5 2,5% + v3×1", [z for z in T1 if z["strat"] not in ("S1+",)], 1.0)):
            s, st = port(L, CL, days, W0, v3, k, cap=capx)
            res[f"{nm}, потолок {capx:.0%}"] = show(f"{nm}, потолок {capx:.0%}", s, st, m_cur)
    # ---------- 5. задержка (5-мин часть) и проскальзывание v3
    log("===== Задержка котировок (5-мин часть) и проскальзывание v3 =====")
    import exp29 as E29
    import exp30 as E30
    F = E29.Filt(E, S["FE"])
    orig = E30.seq_full
    dl = {}
    for sh in (5, 20):
        E30.seq_full = E47.make_seq(orig, sh, "low")
        try:
            rows = E30.build(E, S["R"], F, Dd, S["bars"], S["cost"])
            Tb = [dict(z, side=1) for z in E47.trades_from(rows, E30.variants(rows))]
            Cb = cand_trades(E, Dd, S["bars"], S["cost"], S["gset"], S["crash_keys"])
        finally:
            E30.seq_full = orig
        sh_ = [z for z in Cb if z["strat"] == "Ш5"]
        log(f"  {sh} мин: Ш5 {len(sh_)} сд. {np.mean([z['ret'] for z in sh_]):+.2%}; S1+ {sum(z['strat'] == 'S1+' for z in Cb)} сд.")
        for nm, L, vv, k in (("сборная + v3×0,5", Tb, v3, 0.5), ("сборная + Ш5 2,5% + v3×0,5", Tb + sh_, v3, 0.5), ("сборная + v3×1", Tb, v3, 1.0)):
            s, st = port(L, CL, days, W0, vv, k)
            dl[f"{nm}, задержка {sh} мин"] = show(f"{nm}, задержка {sh} мин", s, st, m_cur)
    for nm in ("v3 проскальзывание ×2", "v3 проскальзывание ×3"):
        for k in (0.5, 1.0):
            s, st = port(base_T, CL, days, W0, V[nm], k)
            dl[f"сборная + {nm} ×{k}"] = show(f"сборная + {nm.replace('v3 ', 'v3 (')}) ×{k}", s, st, m_cur)
    rep["задержка"] = dl
    json.dump(rep, open(os.path.join(TR.MODELS, "exp48_report.json"), "w"), ensure_ascii=False, indent=1, default=str)
    log("===== ИТОГ ПРОВЕРКИ №48 =====", round(time.time() - t0), "с")


if __name__ == "__main__":
    main()
