# -*- coding: utf-8 -*-
"""Проверка №52: переподгонка ВЫБОРА конфигурации — PBO (CSCV) и Deflated Sharpe по семейству уже проверенных вариантов (№48–50).

Не новая идея и не новый бэктест: те же данные и правила (exp45.load_full — полный состав, обвалы; exp49.port — правила бота,
потолок мягкий/жёсткий), одна сетка конфигураций, по которой мы на деле выбирали:
  сборная {S1+F4+F2; + Ш5 2,5%; S1→S1+} × v3 {нет; полная; импульс; без отката} × доля {×0,5; ×0,75; ×1} × потолок {150 мягк.; 150 жёстк.; 200 мягк.}
  узкое семейство: сборная + полная v3 × {0; 0,25; 0,5; 0,75; 1} × {мягкий; жёсткий}.
CSCV (Bailey, Borwein, López de Prado, Zhu): 16 блоков подряд, все C(16,8) разбиений; PBO = доля разбиений, где лучшая в выборке
конфигурация ниже медианы вне выборки. DSR (Bailey, López de Prado 2014): дневной Sharpe с поправкой на асимметрию/эксцесс и число попыток N.
Стрижка Sharpe по Бонферрони (Harvey, Liu 2015). Пороги — в claude/alt48-candidates.md (зафиксированы до запуска).
Не является индивидуальной инвестиционной рекомендацией.
"""
import itertools
import json
import math
import os
import sys
import time
from statistics import NormalDist

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "channel"))
import exp45 as E45  # noqa: E402
import exp48 as E48  # noqa: E402
import exp49 as E49  # noqa: E402
import train as TR  # noqa: E402

log = TR.log
ND = NormalDist()
EG = 0.5772156649


def zero_v3(days):
    idx = pd.to_datetime(days)
    return dict(eq=pd.Series(1.0, index=idx), ex=pd.Series(0.0, index=idx), held={}, list=[], n_sec=0)


def moments(r):
    r = np.asarray(r, float)
    m, s = r.mean(), r.std(ddof=1)
    z = (r - m) / s
    return m / s, float((z ** 3).mean()), float((z ** 4).mean())       # дневной SR, асимметрия, эксцесс (не избыточный)


def psr(sr, sk, ku, n, sr0=0.0):
    den = math.sqrt(max(1e-12, 1 - sk * sr + (ku - 1) / 4 * sr * sr))
    return ND.cdf((sr - sr0) * math.sqrt(n - 1) / den)


def dsr(r, var_sr, N):
    sr, sk, ku = moments(r)
    if N <= 1:
        sr0 = 0.0
    else:
        sr0 = math.sqrt(var_sr) * ((1 - EG) * ND.inv_cdf(1 - 1 / N) + EG * ND.inv_cdf(1 - 1 / (N * math.e)))
    return psr(sr, sk, ku, len(r), sr0), sr0


def haircut(r, N):
    """Стрижка годового Sharpe по Бонферрони: p одиночного теста × N → t → SR."""
    sr, _, _ = moments(r)
    yrs = len(r) / 252
    sra = sr * math.sqrt(252)
    t = sra * math.sqrt(yrs)
    p = 2 * (1 - ND.cdf(abs(t)))
    pa = min(1.0, p * N)
    ta = ND.inv_cdf(1 - pa / 2) if pa < 1 else 0.0
    sr_adj = ta / math.sqrt(yrs)
    return sra, sr_adj, (1 - sr_adj / sra) if sra > 0 else float("nan")


def cscv(M, names, S=16, cur=None):
    """M: T×N дневных доходностей. PBO, деградация, судьба лучшей и текущей конфигурации."""
    T, N = M.shape
    L = T // S
    M = M[: L * S]
    B = M.reshape(S, L, N)
    bs, bq = B.sum(1), (B ** 2).sum(1)
    lam, oos_best, is_best, cur_rank, pick = [], [], [], [], {}
    for c in itertools.combinations(range(S), S // 2):
        a = np.zeros(S, bool)
        a[list(c)] = True
        n = L * (S // 2)

        def sr(mask):
            s, q = bs[mask].sum(0), bq[mask].sum(0)
            m = s / n
            v = np.maximum(1e-18, q / n - m * m)
            return m / np.sqrt(v)
        si, so = sr(a), sr(~a)
        b = int(np.argmax(si))
        rk = (so < so[b]).sum() + 1                        # ранг лучшей вне выборки (1 = худшая)
        w = rk / (N + 1)
        lam.append(math.log(w / (1 - w)))
        is_best.append(si[b])
        oos_best.append(so[b])
        pick[names[b]] = pick.get(names[b], 0) + 1
        if cur is not None:
            cur_rank.append(((so < so[cur]).sum() + 1) / N)
    lam = np.array(lam)
    ib, ob = np.array(is_best), np.array(oos_best)
    slope = float(np.polyfit(ib, ob, 1)[0]) if len(ib) > 2 else float("nan")
    out = dict(pbo=float((lam <= 0).mean()), n_split=len(lam), slope=slope, p_oos_neg=float((ob < 0).mean()),
               sr_is=float(ib.mean() * math.sqrt(252)), sr_oos=float(ob.mean() * math.sqrt(252)),
               top_picks=sorted(pick.items(), key=lambda x: -x[1])[:5])
    if cur_rank:
        out["cur_oos_pct_median"] = float(np.median(cur_rank))
    return out


def main():
    t0 = time.time()
    os.makedirs(TR.MODELS, exist_ok=True)
    rep = {}
    S = E45.load_full(rep)
    T0, CL, days, E, Dd = S["T"], S["CL"], S["days"], S["E"], S["Dd"]
    for z in T0:
        z.setdefault("side", 1)
    C0 = E48.cand_trades(E, Dd, S["bars"], S["cost"], S["gset"], S["crash_keys"])
    T1 = T0 + C0
    SETS = {
        "сборная": [z for z in T1 if z["strat"] in ("S1", "F4", "F2")],
        "сборная+Ш5": [z for z in T1 if z["strat"] in ("S1", "F4", "F2", "Ш5")],
        "S1→S1+": [z for z in T1 if z["strat"] in ("S1+", "F4", "F2")],
    }
    log(f"сделок: сборная {len(SETS['сборная'])}, Ш5 {sum(z['strat'] == 'Ш5' for z in C0)}, S1+ {sum(z['strat'] == 'S1+' for z in C0)}; {round(time.time() - t0)} с")
    IX = TR.load_series("d", ["IMOEX"], "2012-01-01", index=("IMOEX",)).get("IMOEX", [])
    allt = sorted(Dd)
    V = {"полная": E48.run_v3(Dd, IX, allt, "f52"),
         "импульс": E48.run_v3(Dd, IX, allt, "m52", fams="mom"),
         "без отката": E48.run_v3(Dd, IX, allt, "np52", fams="mom,sbrk")}
    V0 = zero_v3(days)
    CAPS = {"150 мягк.": (1.5, False), "150 жёстк.": (1.5, True), "200 мягк.": (2.0, False)}
    R, NAMES = {}, []

    def run(name, L, v3, k, cap, hard):
        s, _ = E49.port(L, CL, days, v3, k, cap=cap, hard=hard)
        R[name] = s.pct_change().fillna(0.0)
        NAMES.append(name)
    for sn, L in SETS.items():
        run(f"{sn} | без v3", L, V0, 0.0, 1.5, False)
        for vn, v3 in V.items():
            for k in (0.5, 0.75, 1.0):
                for cn, (cap, hard) in CAPS.items():
                    run(f"{sn} | v3 {vn} ×{k} | {cn}", L, v3, k, cap, hard)
    narrow = []
    for k in (0.0, 0.25, 0.5, 0.75, 1.0):
        for cn in ("150 мягк.", "150 жёстк."):
            nm = f"сборная | v3 полная ×{k} | {cn}"
            if nm not in R:
                cap, hard = CAPS[cn]
                run(nm, SETS["сборная"], V["полная"] if k else V0, k, cap, hard)
            narrow.append(nm)
    wide = [n for n in NAMES if "×0.25" not in n and "×0.0" not in n]
    log(f"конфигураций: широкая сетка {len(wide)}, узкая {len(narrow)}; {round(time.time() - t0)} с")
    Mdf = pd.DataFrame(R).loc[lambda d: d.index >= "2020-01-03"]
    CUR = "сборная | v3 полная ×0.5 | 150 жёстк."
    X1 = "сборная | v3 полная ×1.0 | 150 жёстк."
    # ---------- Sharpe всех конфигураций
    srs = {n: moments(Mdf[n].values)[0] for n in Mdf}
    var_w = float(np.var([srs[n] for n in wide], ddof=1))
    var_n = float(np.var([srs[n] for n in narrow], ddof=1))
    log("===== Годовой Sharpe 2020–26, 10 лучших и текущая =====")
    for n, v in sorted(srs.items(), key=lambda x: -x[1])[:10]:
        log(f"  {v * math.sqrt(252):.2f}  {n}")
    log(f"  текущая: {srs[CUR] * math.sqrt(252):.2f}; место {sorted(srs.values(), reverse=True).index(srs[CUR]) + 1} из {len(srs)}; "
        f"дисперсия дневного SR по широкой сетке {var_w:.2e} (годовой разброс σ {math.sqrt(var_w * 252):.2f})")
    rep["sharpe"] = {n: v * math.sqrt(252) for n, v in srs.items()}
    # ---------- CSCV
    log("===== CSCV / PBO (16 блоков, 12 870 разбиений) =====")
    for fam, cols in (("широкая", wide), ("узкая (сколько v3)", narrow)):
        M = Mdf[cols].values
        o = cscv(M, cols, 16, cur=cols.index(CUR) if CUR in cols else None)
        rep[f"cscv {fam}"] = o
        log(f"  {fam}: N={len(cols)}, PBO {o['pbo']:.2f}; SR лучшей в выборке {o['sr_is']:.2f} → вне выборки {o['sr_oos']:.2f}; "
            f"наклон OOS~IS {o['slope']:+.2f}; лучшая вне выборки < 0 в {o['p_oos_neg']:.0%} разбиений"
            + (f"; текущая вне выборки — медианный процентиль {o['cur_oos_pct_median']:.0%}" if "cur_oos_pct_median" in o else "")
            + "; чаще всего лучшая: " + "; ".join(f"{a} ({b / o['n_split']:.0%})" for a, b in o["top_picks"]))
    # ---------- DSR и стрижка
    log("===== Deflated Sharpe (дисперсия SR — по широкой сетке) и стрижка по Бонферрони =====")
    out = {}
    for nm in (CUR, X1, "сборная | без v3"):
        r = Mdf[nm].values
        sr, sk, ku = moments(r)
        row = dict(sr_y=sr * math.sqrt(252), skew=sk, kurt=ku, psr0=psr(sr, sk, ku, len(r)))
        parts = []
        for N in (len(wide), 50, 100, 200, 300):
            d, s0 = dsr(r, var_w, N)
            sra, sradj, hc = haircut(r, N)
            row[f"N{N}"] = dict(dsr=d, sr0_y=s0 * math.sqrt(252), sr_bonf=sradj, haircut=hc)
            parts.append(f"N={N}: DSR {d:.2f} (порог SR {s0 * math.sqrt(252):.2f}), Бонферрони SR {sradj:.2f} (стрижка {hc:.0%})")
        out[nm] = row
        log(f"  {nm}: SR {row['sr_y']:.2f}, асимм. {sk:+.2f}, эксцесс {ku:.1f}, PSR(>0) {row['psr0']:.2f}\n     " + "\n     ".join(parts))
    # прибавка ×1 к ×0,5
    for a, b, lab in ((X1, CUR, "×1 − ×0,5 (жёсткий 150)"),
                      ("сборная | v3 полная ×0.75 | 150 жёстк.", CUR, "×0,75 − ×0,5 (жёсткий 150)")):
        d_ = (Mdf[a] - Mdf[b]).values
        diffs = [moments((Mdf[x] - Mdf[CUR]).values)[0] for x in narrow if x != CUR and (Mdf[x] - Mdf[CUR]).std() > 1e-12]   # №52б: без нулевых разниц (×0,5 мягк. = жёстк.)
        vd = float(np.var(diffs, ddof=1))
        sr, sk, ku = moments(d_)
        parts = [f"PSR(>0) {psr(sr, sk, ku, len(d_)):.2f}"]
        row = dict(sr_y=sr * math.sqrt(252), psr0=psr(sr, sk, ku, len(d_)))
        for N in (5, 10, 20, 50):
            dd, s0 = dsr(d_, vd, N)
            row[f"N{N}"] = dd
            parts.append(f"N={N}: DSR {dd:.2f}")
        out[lab] = row
        log(f"  прибавка {lab}: годовой SR разницы {sr * math.sqrt(252):.2f}, асимм. {sk:+.2f}, эксцесс {ku:.1f}; " + "; ".join(parts))
    # v3 одна 2013–26 (справочно)
    vr = V["полная"]["eq"].pct_change().dropna()
    vr = vr[vr.index >= "2013-02-01"].values
    vv = float(np.var([moments(v["eq"].pct_change().dropna().values)[0] for v in V.values()], ddof=1))
    sr, sk, ku = moments(vr)
    parts = [f"N={N}: DSR {dsr(vr, max(vv, var_w), N)[0]:.2f}, Бонферрони SR {haircut(vr, N)[1]:.2f}" for N in (10, 50, 100, 200)]
    out["v3 одна 2013–26"] = dict(sr_y=sr * math.sqrt(252), skew=sk, kurt=ku)
    log(f"  v3 одна 2013–26: SR {sr * math.sqrt(252):.2f}, асимм. {sk:+.2f}, эксцесс {ku:.1f}, PSR(>0) {psr(sr, sk, ku, len(vr)):.2f}; " + "; ".join(parts))
    rep["dsr"] = out
    # ---------- №52б: контроль метода — те же ряды с вычтенным средним (сигнала нет, волатильность и хвосты те же)
    log("===== №52б: контроль метода — ряды с вычтенным средним =====")
    M0 = Mdf - Mdf.mean()
    # для PBO вычитание среднего по всей истории даёт PBO → 1 механически (лучшая в выборке обязана быть хуже вне выборки),
    # поэтому контроль PBO — случайный знак дня, общий для всех конфигураций (дрейф убран, связи между конфигурациями сохранены)
    sg = np.random.default_rng(52).choice([-1.0, 1.0], size=len(Mdf))
    MS = Mdf.mul(sg, axis=0)
    nul = {}
    for fam, cols in (("широкая", wide), ("узкая (сколько v3)", narrow)):
        o = cscv(MS[cols].values, cols, 16, cur=cols.index(CUR) if CUR in cols else None)
        nul[f"cscv {fam}"] = o
        log(f"  {fam} (случайный знак дня): PBO {o['pbo']:.2f}; SR лучшей в выборке {o['sr_is']:.2f} → вне выборки {o['sr_oos']:.2f}")
    # №52в: один случайный знак — одна реализация (PBO широкой 0,35, узкой 0,13); распределение PBO по K независимым знакам
    K = int(os.environ.get("EXP52_K", "100"))
    for fam, cols in (("широкая", wide), ("узкая (сколько v3)", narrow)):
        real = rep[f"cscv {fam}"]["pbo"]
        Xv = Mdf[cols].values
        pb = []
        for k in range(K):
            sk_ = np.random.default_rng(5200 + k).choice([-1.0, 1.0], size=len(Xv))
            pb.append(cscv(Xv * sk_[:, None], cols, 16)["pbo"])
        pb = np.array(pb)
        q = np.percentile(pb, [5, 25, 50, 75, 95])
        nul[f"pbo_dist {fam}"] = dict(mean=float(pb.mean()), q=[float(x) for x in q], real=real, real_pct=float((pb <= real).mean()))
        log(f"  №52в {fam}: PBO по {K} случайным знакам — среднее {pb.mean():.2f}, 5/25/50/75/95%: " + " / ".join(f"{x:.2f}" for x in q)
            + f"; настоящий PBO {real:.2f} — ниже него {(pb <= real).mean():.0%} нулевых реализаций")
    r0 = M0[CUR].values + 1e-12
    for N in (84, 100, 200):
        nul[f"dsr N{N}"] = dsr(r0, var_w, N)[0]
    nul["psr0"] = psr(*moments(r0), len(r0))
    log(f"  текущая с вычтенным средним: PSR(>0) {nul['psr0']:.2f}; DSR при N=84 / 100 / 200 (дисперсия — по настоящей сетке): "
        f"{nul['dsr N84']:.2f} / {nul['dsr N100']:.2f} / {nul['dsr N200']:.2f}")
    rep["null52b"] = nul
    json.dump(rep, open(os.path.join(TR.MODELS, "exp52_report.json"), "w"), ensure_ascii=False, indent=1, default=str)
    log("===== ИТОГ ПРОВЕРКИ №52 =====", round(time.time() - t0), "с")


if __name__ == "__main__":
    main()
