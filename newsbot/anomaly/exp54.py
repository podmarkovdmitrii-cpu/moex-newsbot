# -*- coding: utf-8 -*-
"""Проверка №54 (30.11.2026): новые стратегии и размер позиций к текущему счёту (сборная + v3×0,5, жёсткий потолок 150%).
Пороги записаны до результата (alt48-candidates.md, «№54»). Живой бот не меняется.

VT — таргетирование волатильности счёта (8 конфигураций); D — дивидендный разгон (4); P — пары обычка/префы (4);
M — моментум секторов (4); C — №51, вход/выход v3 по цене 10:00 вместо 07:00 на 2025–2026 (замер ALGOPACK).
Оценка: доходность, просадка, по годам; бутстрэп прироста по годам; DSR прироста при накопленном N = 121 (и 200);
PBO (CSCV) по 20 конфигурациям + текущей. Печатает месячные кривые (EXP54 …) для графиков.
Не является индивидуальной инвестиционной рекомендацией.
"""
import json
import math
import os
import re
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
import exp49 as E49  # noqa: E402
import exp52 as E52  # noqa: E402
import train as TR  # noqa: E402

log = TR.log
N_PREV = 100
LIQ = 50e6


def series_of(Dd):
    """t → DataFrame(c, v) по будним дням, индекс — Timestamp."""
    out = {}
    for t, rows in Dd.items():
        rr = [(pd.Timestamp(r[0][:10]), float(r[4]), float(r[5] or 0)) for r in rows if r[4] and pd.Timestamp(r[0][:10]).weekday() < 5]
        if len(rr) < 80:
            continue
        df = pd.DataFrame(rr, columns=["d", "c", "v"]).drop_duplicates("d", keep="last").set_index("d").sort_index()
        out[t] = df
    return out


def divs():
    D = json.load(open(os.path.join(HERE, "..", "divhist.json"), encoding="utf-8"))
    return {t: [(pd.Timestamp(d), float(v)) for d, v in L if v] for t, L in D.items()}


def total_ret(S, DV):
    """Дневная полная доходность (цена + дивиденд в день отсечки)."""
    R = {}
    for t, df in S.items():
        c = df.c
        add = pd.Series(0.0, index=c.index)
        for d, v in DV.get(t, []):
            i = c.index.searchsorted(d)
            if 0 < i < len(c) and v / c.iloc[i - 1] < 0.25:
                add.iloc[i] += v
        R[t] = ((c + add) / c.shift(1) - 1).fillna(0.0)
    return R


def liquid(S):
    return {t: df.v.rolling(60, min_periods=20).median().shift(1) for t, df in S.items()}


# ------------------------------------------------------------------ D: дивидендный разгон
def strat_div(S, DV, LQ, K, y0, idx, w=0.10, cap=0.50, cost=0.001):
    ev = []
    for t, L in DV.items():
        if t not in S:
            continue
        c = S[t].c
        for d, v in L:
            i = c.index.searchsorted(d)
            if i - 1 - K < 1 or i >= len(c):
                continue
            last, ent = i - 1, i - 1 - K
            yld = v / c.iloc[last]
            lq = LQ[t].iloc[ent] if t in LQ else 0
            if yld >= y0 and lq >= LIQ and yld < 0.25:
                ev.append((c.index[ent], c.index[last], t, yld))
    pnl = pd.Series(0.0, index=idx)
    act = {}
    rets = []
    for d0, d1, t, yld in ev:
        c = S[t].c.loc[d0:d1]
        r = c.pct_change().fillna(0.0)
        r.iloc[0] -= cost
        r.iloc[-1] -= cost
        rets.append(dict(t=t, d0=d0, ret=float((1 + r).prod() - 1), yld=yld))
        for d, x in r.items():
            act.setdefault(d, []).append(x)
    for d, xs in act.items():
        if d in pnl.index:
            n = len(xs)
            ww = min(w, cap / n)
            pnl[d] += ww * sum(xs)
    return pnl, rets


# ------------------------------------------------------------------ P: пары обычка / префы
PAIRS = [("SBER", "SBERP"), ("TATN", "TATNP"), ("SNGS", "SNGSP"), ("RTKM", "RTKMP"), ("BANE", "BANEP"), ("MTLR", "MTLRP"),
         ("LSNG", "LSNGP"), ("KRKN", "KRKNP"), ("NKNC", "NKNCP"), ("MGTS", "MGTSP"), ("KZOS", "KZOSP"), ("TGKB", "TGKBP")]


def strat_pairs(R, LQ, z0, H, idx, w=0.05, cost=0.001, borrow=0.0005):
    pnl = pd.Series(0.0, index=idx)
    trades, used = [], []
    for a, b in PAIRS:
        if a not in R or b not in R:
            continue
        df = pd.concat([R[a], R[b]], axis=1, keys=["a", "b"]).dropna()
        if len(df) < 200:
            continue
        used.append(f"{a}/{b}")
        s = np.log((1 + df.a).cumprod() / (1 + df.b).cumprod())
        m, sd = s.rolling(60).mean(), s.rolling(60).std()
        z = ((s - m) / sd)
        la, lb = LQ[a].reindex(df.index), LQ[b].reindex(df.index)
        pos, held, side = 0, 0, 0
        ix = df.index
        for j in range(61, len(ix) - 1):
            d = ix[j]
            if pos:
                # дневной результат позиции на день j (вход по закрытию j0)
                r = side * (df.a.iloc[j] - df.b.iloc[j]) * w - w * borrow
                if d in pnl.index:
                    pnl[d] += r
                held += 1
                if abs(z.iloc[j]) < 0.5 or held >= H:
                    if d in pnl.index:
                        pnl[d] -= 2 * w * cost
                    trades.append(dict(p=f"{a}/{b}", d0=d0, d1=d, side=side, ret=acc + r))
                    pos, side = 0, 0
                else:
                    acc += r
                continue
            zz = z.iloc[j]
            if zz == zz and abs(zz) > z0 and la.iloc[j] >= LIQ / 5 and lb.iloc[j] >= LIQ / 5:
                side = -1 if zz > 0 else 1          # a дорогая (z > 0) → шорт a, лонг b
                pos, held, d0, acc = 1, 0, d, 0.0
                if d in pnl.index:
                    pnl[d] -= 2 * w * cost
    return pnl, trades, used


# ------------------------------------------------------------------ M: моментум секторов
def sec_of():
    src = open(os.path.join(HERE, "..", "nlp.js"), encoding="utf-8").read()
    return json.loads(re.search(r"const SEC_OF = (\{.*?\});", src).group(1))


def strat_sector(R, LQ, L, k, idx, w=0.25, cost=0.002):
    SEC = sec_of()
    tick = [t for t in R if SEC.get(t)]
    TRI = pd.DataFrame({t: (1 + R[t]).cumprod() for t in tick}).sort_index()
    RR = pd.DataFrame({t: R[t] for t in tick}).sort_index()
    LQD = pd.DataFrame({t: LQ[t] for t in tick}).reindex(TRI.index)
    ends = TRI.groupby(TRI.index.to_period("M")).apply(lambda g: g.index[-1]).tolist()
    pnl = pd.Series(0.0, index=idx)
    prev, picks = None, []
    for i, me in enumerate(ends[:-1]):
        j = TRI.index.get_loc(me)
        if j < L + 5:
            continue
        mom = TRI.iloc[j] / TRI.iloc[j - L] - 1
        ok = LQD.iloc[j] >= LIQ
        sec = {}
        for t in tick:
            if ok.get(t) and mom.get(t) == mom.get(t):
                sec.setdefault(SEC[t], []).append(t)
        sr = {s: float(np.mean([mom[t] for t in ts])) for s, ts in sec.items() if len(ts) >= 2}
        if len(sr) < k + 1:
            continue
        top = sorted(sr, key=lambda s: -sr[s])[:k]
        mem = [t for s in top for t in sec[s]]
        nxt = ends[i + 1]
        per = RR.loc[(RR.index > me) & (RR.index <= nxt), mem].mean(axis=1)
        tc = cost if set(top) != set(prev or []) else cost / 4
        if len(per):
            per.iloc[0] -= tc
        for d, x in per.items():
            if d in pnl.index:
                pnl[d] += w * x
        picks.append((str(me.date()), top))
        prev = top
    return pnl, picks


# ------------------------------------------------------------------ VT: таргетирование волатильности
def vt(eq, L, target, cap, rate=0.18):
    r = eq.pct_change().fillna(0.0)
    sig = r.rolling(L, min_periods=L).std().shift(1) * math.sqrt(252)
    tgt = target if isinstance(target, float) else sig.expanding(min_periods=120).median()
    s = (tgt / sig).clip(upper=cap).fillna(1.0)
    rr = s * r - (s - 1).clip(lower=0) * rate / 252
    return (1 + rr).cumprod() * eq.iloc[0], s


# ------------------------------------------------------------------ C: №51 — v3 по цене 10:00
def v3_at_10(V, Dd, token):
    import exp14 as E14
    import exp50 as E50
    if not token:
        log("  №51: нет ALGOPACK_TOKEN — замер невозможен")
        return {}
    L = [x for x in V["list"] if x[2] >= "2025-01-01"]
    need = []
    for x in L:
        side, d0, d1, t, reason = x[1], x[2], x[3], x[10], x[8]
        need.append((t, d0, side, x, "вход"))
        if E50.AT_OPEN(reason) and not x[9]:
            need.append((t, d1, -side, x, "выход"))
    got = {}
    for t, d in sorted({(a, b) for a, b, *_ in need}):
        try:
            tr = E14.fetch_range("tradestats", t, d, d, token)
        except Exception:   # noqa: BLE001
            continue
        if tr.empty:
            continue
        tr = tr.assign(tt=tr.tradetime.astype(str).str[:5]).sort_values("tt")
        o5 = pd.to_numeric(tr.pr_open, errors="coerce").iloc[0]
        m10 = tr[tr.tt >= "10:00"].head(1)
        if len(m10) and o5 > 0:
            got[(t, d)] = (float(o5), float(pd.to_numeric(m10.pr_open, errors="coerce").iloc[0]), str(tr.tt.iloc[0]))
    rows, dpnl = [], {}
    for t, d, side, x, kind in need:
        g = got.get((t, d))
        if not g or not g[1] > 0:
            continue
        o5, o10, t0 = g
        if t0 >= "09:50":          # первый бар уже около 10:00 — сдвига нет (утренней сессии не было)
            continue
        shift = side * (o10 / o5 - 1)           # > 0 — ждать до 10:00 дороже
        rows.append(dict(t=t, d=d, kind=kind, fam=x[0], shift=shift))
        wcap = abs(x[7] / x[5]) if x[5] else 0.0  # доля капитала модели в сделке
        dpnl[x[3][:4]] = dpnl.get(x[3][:4], 0.0) - wcap * shift
    df = pd.DataFrame(rows)
    if df.empty:
        log("  №51: нет данных")
        return {}
    res = dict(n=int(len(df)), med=float(df["shift"].median()), mean=float(df["shift"].mean()),
               by_kind={k: float(g["shift"].median()) for k, g in df.groupby("kind")},
               by_fam={k: float(g["shift"].median()) for k, g in df.groupby("fam")}, v3_year_pp=dpnl)
    log(f"  №51: сторон {len(df)}; движение от первой сделки утра до 10:00 против сделки — медиана {res['med']:+.3%}, средняя {res['mean']:+.3%}; "
        f"по видам {res['by_kind']}; по модулям {res['by_fam']}; изменение результата модели v3 по годам (доли капитала модели): "
        + ", ".join(f"{y}: {v:+.2%}" for y, v in dpnl.items()))
    return res


def monthly(s):
    s = s[s.index >= "2020-01-01"]
    m = s.groupby(s.index.to_period("M")).last()
    return {str(k): round((float(v) - 1) * 100, 1) for k, v in m.items()}


def main():
    t0 = time.time()
    os.makedirs(TR.MODELS, exist_ok=True)
    rep = {}
    S0 = E45.load_full(rep)
    T0, CL, days, Dd = S0["T"], S0["CL"], S0["days"], S0["Dd"]
    for z in T0:
        z.setdefault("side", 1)
    IX = TR.load_series("d", ["IMOEX"], "2012-01-01", index=("IMOEX",)).get("IMOEX", [])
    V = E48.run_v3(Dd, IX, sorted(Dd), "x54")
    BASE, _ = E49.port([z for z in T0 if z["strat"] in ("S1", "F4", "F2")], CL, days, V, 0.5, cap=1.5, hard=True)
    BASE = BASE[BASE.index >= "2020-01-01"]
    idx = BASE.index
    mb = E35.metr(BASE)
    log(f"текущий счёт: {mb['cagr']:+.2%} в год, просадка {mb['dd']:.0%}; {round(time.time() - t0)} с")
    S = series_of(Dd)
    DV = divs()
    R = total_ret(S, DV)
    LQ = liquid(S)
    idx_all = pd.bdate_range("2013-01-01", idx[-1])
    cand, info = {}, {}
    # ---------- VT
    for L in (20, 60):
        for tg in (0.15, "med"):
            for cap in (1.0, 1.25):
                nm = f"VT L{L} {'15%' if tg == 0.15 else 'медиана'} cap{cap}"
                eq, s = vt(BASE, L, tg, cap)
                cand[nm] = eq
                info[nm] = dict(kind="VT", s_mean=float(s.mean()), s_min=float(s.min()))
    # ---------- D, P, M (добавка поверх счёта)
    for K in (10, 20):
        for y0 in (0.05, 0.08):
            nm = f"D K{K} y{int(y0 * 100)}%"
            p, rets = strat_div(S, DV, LQ, K, y0, idx_all)
            cand[nm] = BASE + p.reindex(idx).fillna(0).cumsum()
            sa = 1 + p.cumsum()
            info[nm] = dict(kind="D", n=len(rets), mean=float(np.mean([x["ret"] for x in rets])) if rets else None,
                            win=float(np.mean([x["ret"] > 0 for x in rets])) if rets else None, alone=E35.metr(sa[sa.index >= "2013-01-01"]),
                            alone20=E35.metr(sa[sa.index >= "2020-01-01"]))
    for z0 in (1.5, 2.0):
        for H in (10, 20):
            nm = f"P z{z0} H{H}"
            p, tr, used = strat_pairs(R, LQ, z0, H, idx_all)
            cand[nm] = BASE + p.reindex(idx).fillna(0).cumsum()
            sa = 1 + p.cumsum()
            info[nm] = dict(kind="P", n=len(tr), pairs=used, mean=float(np.mean([x["ret"] for x in tr])) if tr else None,
                            alone=E35.metr(sa[sa.index >= "2013-01-01"]), alone20=E35.metr(sa[sa.index >= "2020-01-01"]))
    for Lm in (63, 126):
        for k in (1, 2):
            nm = f"M L{Lm} k{k}"
            p, picks = strat_sector(R, LQ, Lm, k, idx_all)
            cand[nm] = BASE + p.reindex(idx).fillna(0).cumsum()
            sa = 1 + p.cumsum()
            info[nm] = dict(kind="M", n=len(picks), last=picks[-3:], alone=E35.metr(sa[sa.index >= "2013-01-01"]),
                            alone20=E35.metr(sa[sa.index >= "2020-01-01"]))
    log(f"кандидатов {len(cand)}; {round(time.time() - t0)} с")
    # ---------- оценка
    names = list(cand)
    rb = BASE.pct_change().fillna(0.0).values
    M = np.column_stack([cand[n].pct_change().fillna(0.0).values for n in names] + [rb])
    D = M[:, :-1] - rb[:, None]
    sr = lambda x: x.mean() / x.std() if x.std() > 0 else 0.0
    var_full = float(np.var([sr(M[:, j]) for j in range(M.shape[1])]))
    var_inc = float(np.var([sr(D[:, j]) for j in range(D.shape[1]) if D[:, j].std() > 0]))
    N1, N2 = N_PREV + len(names) + 1, 200
    d_base = {N: E52.dsr(rb, var_full, N)[0] for N in (N1, N2)}
    log(f"===== №54: текущий счёт {mb['cagr']:+.2%}/год, просадка {mb['dd']:.0%}, Calmar {mb['calmar']:.2f}; DSR N={N1} {d_base[N1]:.2f}, N={N2} {d_base[N2]:.2f}")
    log("     по годам: " + ", ".join(f"{y}: {v:+.1%}" for y, v in mb["years"].items()))
    res = {}
    for j, nm in enumerate(names):
        m = E35.metr(cand[nm])
        b = E48.boot(mb, m)
        dinc = {N: E52.dsr(D[:, j], var_inc, N)[0] if D[:, j].std() > 0 else float("nan") for N in (N1, N2)}
        dfull = {N: E52.dsr(M[:, j], var_full, N)[0] for N in (N1, N2)}
        it = info[nm]
        al = it.get("alone20")
        line = (f"  {nm}: {m['cagr']:+.2%}/год, просадка {m['dd']:.0%}, Calmar {m['calmar']:.2f}; прирост {b['mean']:+.2%}/год, 90% [{b['lo90']:+.2%}; {b['hi90']:+.2%}], "
                f"лучше в {b['better']}/{b['ny']} лет; DSR прироста N={N1} {dinc[N1]:.2f} (N={N2} {dinc[N2]:.2f}); DSR счёта {dfull[N1]:.2f}")
        if al:
            a13 = it["alone"]
            line += (f"\n     сама стратегия 2020–26: {al['cagr']:+.2%}/год, просадка {al['dd']:.0%}, лет в плюсе {al['pos']}/{al['ny']}; 2013–26: {a13['cagr']:+.2%}, "
                     f"лет в плюсе {a13['pos']}/{a13['ny']}; сделок/событий {it.get('n')}" + (f", средняя {it['mean']:+.2%}" if it.get("mean") is not None else "")
                     + (f", прибыльных {it['win']:.0%}" if it.get("win") is not None else "") + (f"; пары {', '.join(it['pairs'])}" if it.get("pairs") else ""))
        if it["kind"] == "VT":
            line += f"\n     множитель позиций: средний {it['s_mean']:.2f}, минимальный {it['s_min']:.2f}"
        line += "\n     по годам: " + ", ".join(f"{y}: {v:+.1%}" for y, v in m["years"].items())
        log(line)
        # пороги
        if it["kind"] == "VT":
            ok = (m["dd"] - mb["dd"] >= 0.03 and m["calmar"] > mb["calmar"] and mb["cagr"] - m["cagr"] <= 0.01 and dfull[N1] >= d_base[N1] - 0.05)
        else:
            ok = (dinc[N1] >= 0.95 and b["mean"] > 0 and b["lo90"] > 0 and b["better"] >= 5 and m["dd"] >= mb["dd"] - 0.02 and al and al["pos"] >= 4)
        res[nm] = dict(cagr=m["cagr"], dd=m["dd"], calmar=m["calmar"], inc=b, dsr_inc=dinc, dsr=dfull, ok=bool(ok), years=m["years"])
    o = E52.cscv(M, names + ["текущий"], 16, cur=len(names))
    log(f"===== PBO по {len(names)} конфигурациям + текущей: {o['pbo']:.2f}; SR лучшей в выборке {o['sr_is']:.2f} → вне выборки {o['sr_oos']:.2f}; "
        f"текущая вне выборки — медианный процентиль {o.get('cur_oos_pct_median', float('nan')):.0%}; чаще всего «лучшая»: {o['top_picks']}")
    passed = [n for n in names if res[n]["ok"]]
    log("===== ПРОШЛИ ПОРОГИ: " + (", ".join(passed) if passed else "никто"))
    # ---------- №51
    c51 = v3_at_10(V, Dd, (os.environ.get("ALGOPACK_TOKEN") or "").strip())
    # ---------- кривые для графиков: текущий + лучший по Calmar в каждом семействе
    best = {}
    for kind in ("VT", "D", "P", "M"):
        ks = [n for n in names if info[n]["kind"] == kind]
        best[kind] = max(ks, key=lambda n: res[n]["calmar"])
    log("EXP54 base " + json.dumps(monthly(BASE), separators=(",", ":")))
    for kind, n in best.items():
        log(f"EXP54 {kind} " + json.dumps(dict(name=n, m=monthly(cand[n])), ensure_ascii=False, separators=(",", ":")))
    out = dict(base=dict(cagr=mb["cagr"], dd=mb["dd"], calmar=mb["calmar"], dsr=d_base), res=res, pbo=o, passed=passed, c51=c51, best=best,
               info={n: {k: v for k, v in info[n].items() if k not in ("alone", "alone20")} for n in names})
    json.dump(out, open(os.path.join(TR.MODELS, "exp54.json"), "w"), ensure_ascii=False, indent=1, default=str)
    log("===== ИТОГ №54 =====", round(time.time() - t0), "с")


if __name__ == "__main__":
    main()
