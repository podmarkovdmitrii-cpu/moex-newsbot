# -*- coding: utf-8 -*-
"""Проверка №50 (разбор №49): на чём держится v3 и сколько стоит её исполнение.

(1) Импульс по годам внутри полной v3 (2013–2026): сделок, средняя, вклад в прибыль года и всей v3; концентрация — доля прибыли
    от 5 / 10 лучших сделок; «режим или несколько удачных сделок».
(2) v3 без отката (импульс + шорт пробоя) против полной; откат в отдельной «книге» (свой капитал ×0,5, не делит места с импульсом);
    при проскальзывании ×1 / ×1,5 / ×2; в смеси со сборной (v3 ×0,5 и ×1).
(3) Устойчивость к пути: v3 при проскальзывании ×0,8 / ×0,9 / ×1,1 / ×1,2 и со стартом в разные месяцы 2019 г. (окно оценки — с 2020-07-01).
(4) Жёсткий потолок 150%: в какие дни урезается v3 при ×1 (по годам, 2022 или спокойные), что v3 делала в эти дни и 20 дней после.
(5) Историческая оценка проскальзывания v3 по ALGOPACK (2020–2026), три способа входа/выхода по открытию: A — аукцион открытия
    (цена открытия), B — сразу после открытия по рынку (половина спреда первого 5-мин бара), C — в первые 15 минут (половина спреда +
    движение средней цены первых трёх баров от цены открытия против сделки); сравнение с моделью v3 (0,05/0,1/0,2% по обороту), по модулям.
    Ориентир — первая сделка дня ALGOPACK; дни, где цена открытия дневного ряда расходится с ней > 2%, отбрасываются (ошибка данных, №50).
    EXP50_ONLY=slip — только этот пункт (№50б).
Данные и сделки сборной — как в №48/49 (exp45.load_full). Не является индивидуальной инвестиционной рекомендацией.
"""
import concurrent.futures as cf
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
import exp48 as E48  # noqa: E402
import exp49 as E49  # noqa: E402
import train as TR  # noqa: E402

log = TR.log
NAMES = {"mom": "импульс", "pull": "откат", "sbrk": "шорт пробоя"}
AT_OPEN = lambda reason: not any(k in (reason or "") for k in ("Стоп", "трейлинг", "Трейлинг", "Цель", "Конец периода"))


def v3_input(Dd, IX):
    days = sorted({r[0][:10] for r in IX if pd.Timestamp(r[0][:10]).weekday() < 5})
    sec = {}
    for t in sorted(Dd):
        rr = [[r[0][:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0)] for r in Dd[t]
              if r[4] and r[1] and pd.Timestamp(r[0][:10]).weekday() < 5]
        if len(rr) >= 60:
            sec[t] = rr
    imo = [[r[0][:10], float(r[1]), float(r[2]), float(r[3]), float(r[4]), 0] for r in IX if pd.Timestamp(r[0][:10]).weekday() < 5]
    p_in = os.path.join(TR.MODELS, "v3_in_50.json")
    json.dump(dict(days=days, sec=sec, imoex=imo), open(p_in, "w"))
    return p_in, sec


def v3(p_in, tag, slip=1.0, fams=None, start="2013-01-01"):
    p_out = os.path.join(TR.MODELS, f"v3_out_50_{tag}.json")
    args = ["node", os.path.join(HERE, "v3run.js"), p_in, p_out, start, "1000000", "1", str(slip)] + ([fams] if fams else [])
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL)
    V = json.load(open(p_out))
    eq = pd.Series({pd.Timestamp(d): e for d, e, x in V["daily"]}).sort_index()
    ex = pd.Series({pd.Timestamp(d): x for d, e, x in V["daily"]}).sort_index()
    held = {}
    for x in V["list"]:
        for d in pd.bdate_range(x[2], x[3]):
            held.setdefault(d.strftime("%Y-%m-%d"), set()).add(x[10])
    return dict(eq=eq, ex=ex, held=held, list=V["list"])


def cagr(eq, a, b="2099-12-31"):
    s = eq[(eq.index >= a) & (eq.index <= b)]
    if len(s) < 50:
        return np.nan, np.nan
    m = E35.metr(s)
    return m["cagr"], m["dd"]


def combine(A, B, w):
    """Две независимые книги на одном счёте: доходности книги B × w поверх A (своя доля капитала)."""
    idx = A["eq"].index.union(B["eq"].index)
    ra = A["eq"].reindex(idx).ffill().pct_change().fillna(0)
    rb = B["eq"].reindex(idx).ffill().pct_change().fillna(0)
    eq = (1 + ra + w * rb).cumprod() * 1e6
    ex = A["ex"].reindex(idx).ffill().fillna(0) + w * B["ex"].reindex(idx).ffill().fillna(0)
    held = {d: A["held"].get(d, set()) | B["held"].get(d, set()) for d in set(A["held"]) | set(B["held"])}
    return dict(eq=eq, ex=ex, held=held, list=A["list"] + B["list"])


# ---------------------------------------------------------------- (1) импульс по годам
def by_years(V, name):
    L = pd.DataFrame(V["list"], columns=["fam", "side", "d0", "d1", "days", "ret", "r", "pnl", "reason", "open", "t"])
    L["y"] = L.d1.str[:4]
    tot = L.groupby("y").pnl.sum()
    rows = []
    for y, g in L.groupby("y"):
        parts = []
        for f in ("mom", "pull", "sbrk"):
            h = g[g.fam == f]
            parts.append(f"{NAMES[f]} {len(h)} сд. {h.ret.mean() if len(h) else 0:+.1%} ({h.pnl.sum():+.1%})")
        rows.append(f"{y}: v3 {tot[y]:+.1%} кап. — " + ", ".join(parts))
    log(f"  {name} по годам (вклад — в долях начального капитала модели):\n     " + "\n     ".join(rows))
    out = {}
    for a, b in (("2013", "2026"), ("2013", "2019"), ("2020", "2026")):
        g = L[(L.y >= a) & (L.y <= b)]
        m = g[g.fam == "mom"]
        tp = g.pnl.sum()
        top = g.sort_values("pnl", ascending=False)
        s5, s10 = top.pnl.head(5).sum(), top.pnl.head(10).sum()
        pos_y = sum(1 for y, h in m.groupby("y") if h.pnl.sum() > 0)
        ny = m.y.nunique()
        log(f"  {a}–{b}: прибыль v3 {tp:+.0%} кап.; импульс {len(m)} сд., вклад {m.pnl.sum() / tp if tp else np.nan:.0%}, в плюсе {pos_y} из {ny} лет; "
            f"5 лучших сделок v3 — {s5 / tp if tp else np.nan:.0%} прибыли, 10 лучших — {s10 / tp if tp else np.nan:.0%}; "
            f"лучшие: " + ", ".join(f"{r.t} {NAMES.get(r.fam, r.fam)} {r.d0}→{r.d1} {r.ret:+.0%}" for r in top.head(5).itertuples()))
        out[f"{a}-{b}"] = dict(pnl=float(tp), mom_share=float(m.pnl.sum() / tp) if tp else None, mom_pos_years=pos_y, years=int(ny),
                               top5=float(s5 / tp) if tp else None, top10=float(s10 / tp) if tp else None)
    return out


# ---------------------------------------------------------------- (5) проскальзывание по ALGOPACK
def auction_check(got, Dd):
    """№50в: какой аукцион даёт цену открытия дневного ряда (утренняя сессия с 2023 или основная в 10:00) и сколько оборота в первой 5-минутке."""
    opens = {t: {r[0][:10]: float(r[1]) for r in rows} for t, rows in Dd.items()}
    rows = []
    for (t, d), g in got.items():
        o = opens.get(t, {}).get(d)
        if not o:
            continue
        rows.append(dict(y=d[:4], t0=g["t0"], m1=abs(g["o5"] / o - 1), m10=abs(g["o10"] / o - 1) if g["o10"] == g["o10"] else np.nan,
                         same=g["t0"] >= "10:00", val1=g["val1"], val10=g["val10"]))
    df = pd.DataFrame(rows)
    if df.empty:
        log("  аукцион: нет данных")
        return
    for y, h in df.groupby("y"):
        t0s = h.t0.value_counts().head(3)
        early = h[~h.same]
        line = (f"  {y}: дней {len(h)}; время первого 5-мин бара: " + ", ".join(f"{k} ({v})" for k, v in t0s.items()))
        if len(early):
            line += (f"; дни с утренней сессией {len(early)}: цена открытия дня совпадает (≤0,1%) с первой сделкой утра в {np.mean(early.m1 <= 0.001):.0%}, "
                     f"с первой сделкой в 10:00 — в {np.mean(early.m10 <= 0.001):.0%}")
        else:
            line += f"; совпадение с первой сделкой (≤0,1%) в {np.mean(h.m1 <= 0.001):.0%}"
        line += f"; оборот первого 5-мин бара: медиана {h.val1.median() / 1e6:.1f} млн ₽, 10-й процентиль {h.val1.quantile(0.1) / 1e6:.2f} млн ₽"
        if len(early):
            line += f"; бара 10:00 — медиана {early.val10.median() / 1e6:.1f} млн ₽"
        log(line)
    for cap in (1e5, 1e6, 3e6):
        q = 0.17 * cap / df.val1
        log(f"  заявка v3 при капитале {cap / 1e6:g} млн ₽ (≈17%, {0.17 * cap / 1e3:.0f} тыс ₽): доля в обороте первого 5-мин бара — медиана {q.median():.1%}, 90-й процентиль {q.quantile(0.9):.1%}, > 10% оборота в {np.mean(q > 0.1):.0%} дней")


def slip_estimate(V, Dd, token):
    import exp14 as E14
    L = [x for x in V["list"] if x[2] >= "2020-01-01"]
    turn = {}
    for t, rows in Dd.items():
        turn[t] = pd.Series({pd.Timestamp(r[0][:10]): float(r[5] or 0) for r in rows}).sort_index().rolling(60, min_periods=20).mean()
    need = []
    for x in L:
        fam, side, d0, d1, t, reason = x[0], x[1], x[2], x[3], x[10], x[8]
        need.append((t, d0, side, fam, "вход"))
        if AT_OPEN(reason) and not x[9]:
            need.append((t, d1, -side, fam, "выход"))
    keys = sorted({(t, d) for t, d, *_ in need})
    log(f"  сделок v3 2020–26 {len(L)}, сторон по открытию {len(need)}, бумаго-дней {len(keys)}")
    t_end = time.time() + float(os.environ.get("EXP50_BUDGET", "2400"))

    def one(k):
        t, d = k
        if time.time() > t_end:
            return k, None
        try:
            tr = E14.fetch_range("tradestats", t, d, d, token)
            ob = E14.fetch_range("obstats", t, d, d, token)
        except Exception as ex:      # noqa: BLE001
            return k, None
        if tr.empty:
            return k, None
        n = lambda df, c: pd.to_numeric(df[c], errors="coerce") if c in df.columns else pd.Series(np.nan, index=df.index)
        tr = tr.assign(tt=tr.tradetime.astype(str).str[:5]).sort_values("tt")
        b = tr.head(3)
        h, l_, c, v = n(b, "pr_high"), n(b, "pr_low"), n(b, "pr_close"), n(b, "val")
        typ = (h + l_ + c) / 3
        vw = float((typ * v).sum() / v.sum()) if v.sum() > 0 else float(typ.mean())
        sp = sp1 = np.nan
        if not ob.empty and "spread_bbo" in ob.columns:
            ob = ob.assign(tt=ob.tradetime.astype(str).str[:5]).sort_values("tt")
            spv = pd.to_numeric(ob.spread_bbo, errors="coerce")
            sp, sp1 = float(spv.head(3).mean()), float(spv.iloc[0])
        m10 = tr[tr.tt >= "10:00"].head(1)
        return k, dict(vw=vw, sp=sp, sp1=sp1, t0=str(b.tt.iloc[0]), o5=float(n(b, "pr_open").iloc[0]),
                       val1=float(n(b, "val").iloc[0]), o10=float(n(m10, "pr_open").iloc[0]) if len(m10) else np.nan,
                       t10=str(m10.tt.iloc[0]) if len(m10) else "", val10=float(n(m10, "val").iloc[0]) if len(m10) else np.nan)
    got = {}
    with cf.ThreadPoolExecutor(int(os.environ.get("EXP_A5_WORKERS", "8"))) as ex:
        for k, r in ex.map(one, keys):
            if r:
                got[k] = r
    log(f"  получено бумаго-дней ALGOPACK: {len(got)} из {len(keys)}")
    if os.environ.get("EXP50_AUCTION") == "1":
        auction_check(got, Dd)
    opens = {t: {r[0][:10]: float(r[1]) for r in rows} for t, rows in Dd.items()}
    rows, bad_open, bad_sp = [], 0, 0
    for t, d, side, fam, kind in need:
        g = got.get((t, d))
        o = opens.get(t, {}).get(d)
        if not g or not o or not g["o5"] > 0:
            continue
        if not (g["sp"] == g["sp"]) or not (0 <= g["sp"] <= 2000) or not (g["sp1"] == g["sp1"]) or not (0 <= g["sp1"] <= 2000):
            bad_sp += 1
            continue
        mis = abs(g["o5"] / o - 1)
        if mis > 0.02:                # цена открытия дневного ряда ≠ первой сделке дня (сплит/единицы/склейка) — ошибка данных
            bad_open += 1
            continue
        av = turn[t].asof(pd.Timestamp(d)) if t in turn and len(turn[t]) else np.nan
        model = 0.0005 if av >= 1e9 else 0.001 if av >= 2e8 else 0.002
        drift = side * (g["vw"] / g["o5"] - 1)       # от цены открытия (первой сделки дня = аукцион) до средней цены первых 15 мин
        rows.append(dict(t=t, d=d, fam=fam, kind=kind, model=model, mis=mis,
                         A=side * (g["o5"] / o - 1),              # аукцион открытия: исполнение по цене открытия
                         B=g["sp1"] / 1e4 / 2,                    # сразу после открытия по рынку: половина спреда первого бара
                         half=g["sp"] / 1e4 / 2, drift=drift,
                         C=g["sp"] / 1e4 / 2 + drift))            # в первые 15 минут: половина спреда + движение цены
    df = pd.DataFrame(rows)
    log(f"  отброшено: несовпадение цены открытия > 2% — {bad_open}, нет/сбой спреда — {bad_sp}; в расчёте сторон {len(df)}")
    if df.empty:
        log("  нет данных для оценки проскальзывания")
        return {}
    out_ = int((df.drift.abs() > 0.05).sum())
    log(f"  выбросы |движение за 15 мин| > 5%: {out_} — исключены из средних «C» (в медианах остаются)")

    def st(x):
        x = x.dropna()
        lo, hi = x.quantile(0.05), x.quantile(0.95)
        return x.median(), x[(x >= lo) & (x <= hi)].mean(), x.quantile(0.9)
    res = {}
    for nm, g in [("все", df)] + [(NAMES[f], df[df.fam == f]) for f in ("mom", "pull", "sbrk")] + [("входы", df[df.kind == "вход"]), ("выходы", df[df.kind == "выход"])]:
        if g.empty:
            continue
        gc = g[g.drift.abs() <= 0.05]
        m = g.model.mean()
        r = {"n": int(len(g)), "model": float(m)}
        parts = []
        for key, lab, x in (("A", "аукцион открытия", g.A), ("B", "сразу по рынку (½ спреда)", g.B), ("half", "½ спреда, 15 мин", g.half),
                            ("drift", "движение цены 15 мин", gc.drift), ("C", "в первые 15 мин (½ спреда + движение)", gc.C)):
            med, tm, p90 = st(x)
            r[key] = dict(med=float(med), tmean=float(tm), p90=float(p90), mult_med=float(med / m), mult_t=float(tm / m))
            parts.append(f"{lab}: медиана {med:+.3%}, средняя без 5% хвостов {tm:+.3%}, p90 {p90:+.3%} → ×{med / m:.1f} / ×{tm / m:.1f}")
        log(f"  {nm} (сторон {len(g)}, модель {m:.3%} на сторону):\n     " + "\n     ".join(parts))
        res[nm] = r
    by_y = {y: (float(g.B.median() / g.model.mean()), float(g[g.drift.abs() <= 0.05].C.median() / g.model.mean())) for y, g in df.groupby(df.d.str[:4])}
    log("  по годам, множитель (сразу по рынку / в первые 15 мин, медианы): " + ", ".join(f"{y}: ×{a:.1f} / ×{b:.1f}" for y, (a, b) in by_y.items()))
    res["по годам"] = by_y
    return res


def main():
    t0 = time.time()
    os.makedirs(TR.MODELS, exist_ok=True)
    rep = {}
    S = E45.load_full(rep)
    T0, CL, days, Dd = S["T"], S["CL"], S["days"], S["Dd"]
    for z in T0:
        z.setdefault("side", 1)
    IX = TR.load_series("d", ["IMOEX"], "2012-01-01", index=("IMOEX",)).get("IMOEX", [])
    p_in, sec = v3_input(Dd, IX)
    log(f"бумаг для v3 {len(sec)}; {round(time.time() - t0)} с")
    if os.environ.get("EXP50_ONLY") == "slip":     # №50б: только пересчёт проскальзывания
        V1 = v3(p_in, "full1", slip=1)
        log("===== (5б) Историческая оценка проскальзывания v3 (ALGOPACK), три способа входа =====")
        rep["проскальзывание"] = slip_estimate(V1, Dd, (os.environ.get("ALGOPACK_TOKEN") or "").strip())
        json.dump(rep, open(os.path.join(TR.MODELS, "exp50_report.json"), "w"), ensure_ascii=False, indent=1, default=str)
        log("===== ИТОГ ПРОВЕРКИ №50б =====", round(time.time() - t0), "с")
        return
    V = {sk: v3(p_in, f"full{sk}", slip=sk) for sk in (1, 1.5, 2)}
    # (1)
    log("===== (1) Импульс по годам внутри полной v3 =====")
    rep["импульс"] = {f"проск. ×{sk}": by_years(V[sk], f"v3, проскальзывание ×{sk}") for sk in (1, 1.5)}
    # (2)
    log("===== (2) v3 без отката; откат в отдельной книге =====")
    res2 = {}
    for sk in (1, 1.5, 2):
        ms = v3(p_in, f"ms{sk}", slip=sk, fams="mom,sbrk")
        pl = v3(p_in, f"pl{sk}", slip=sk, fams="pull")
        VV = {"полная v3": V[sk], "без отката (импульс + шорт)": ms, "без отката + откат отдельной книгой ×0,5": combine(ms, pl, 0.5), "только откат": pl}
        for nm, X in VV.items():
            c13, d13 = cagr(X["eq"], "2013-01-01")
            c20, d20 = cagr(X["eq"], "2020-01-01")
            c24, _ = cagr(X["eq"], "2024-01-01")
            line = f"  проск. ×{sk} | {nm}: 2013–26 {c13:+.1%} (просадка {d13:.0%}); 2020–26 {c20:+.1%} ({d20:.0%}); 2024–26 {c24:+.1%}"
            row = dict(c13=c13, d13=d13, c20=c20, d20=d20, c24=c24)
            if nm != "только откат":
                for k in (0.5, 1.0):
                    s, st = E49.port(T0, CL, days, X, k)
                    m = E35.metr(s)
                    row[f"смесь×{k}"] = dict(cagr=m["cagr"], dd=m["dd"], years=m["years"])
                    line += f"; сборная + ×{k}: {m['cagr']:+.1%} ({m['dd']:.0%})"
            log(line)
            res2[f"×{sk} {nm}"] = row
        if sk == 1:
            base = E35.metr(E49.port(T0, CL, days, V[1], 0.5)[0])
            for nm in ("без отката (импульс + шорт)", "без отката + откат отдельной книгой ×0,5"):
                for k in (0.5, 1.0):
                    m = E35.metr(E49.port(T0, CL, days, VV[nm], k)[0])
                    b = E48.boot(base, m)
                    log(f"     сборная + {nm} ×{k} против «сборная + полная v3 ×0,5»: {b['mean']:+.2%}/год, 90% [{b['lo90']:+.2%}; {b['hi90']:+.2%}], "
                        f"лучше в {b['better']} из {b['ny']} лет, без 2022 {b['no22']:+.2%}")
                    res2[f"×1 {nm} ×{k} vs"] = b
    rep["без отката"] = res2
    # (3)
    log("===== (3) Устойчивость к пути =====")
    res3 = {}
    for sk in (0.8, 0.9, 1.0, 1.1, 1.2):
        X = V[1] if sk == 1.0 else v3(p_in, f"j{sk}", slip=sk)
        c20, d20 = cagr(X["eq"], "2020-07-01")
        c13, _ = cagr(X["eq"], "2013-01-01")
        res3[f"проск. ×{sk}"] = dict(c20=c20, d20=d20, c13=c13, n=len(X["list"]))
        log(f"  проскальзывание ×{sk}: с 2020-07 {c20:+.1%} (просадка {d20:.0%}); 2013–26 {c13:+.1%}; сделок {len(X['list'])}")
    st_res = []
    for mth in range(1, 13):
        st = f"2019-{mth:02d}-01"
        X = v3(p_in, f"st{mth}", start=st)
        c20, d20 = cagr(X["eq"], "2020-07-01")
        st_res.append(c20)
        res3[f"старт {st}"] = dict(c20=c20, d20=d20)
        log(f"  старт {st}: с 2020-07 {c20:+.1%} (просадка {d20:.0%})")
    a = np.array([x for x in st_res if x == x])
    log(f"  разброс по дате старта: медиана {np.median(a):+.1%}, мин. {a.min():+.1%}, макс. {a.max():+.1%}")
    rep["путь"] = res3
    # (4)
    log("===== (4) Жёсткий потолок: когда урезается v3 (×1, модельное проскальзывание) =====")
    s, st = E49.port(T0, CL, days, V[1], 1.0, hard=True)
    td = st.get("trim_days") or []
    eqv = V[1]["eq"]
    by_y = pd.Series([d[:4] for d, f in td]).value_counts().sort_index() if td else pd.Series(dtype=int)
    r_on = [float(eqv.pct_change().get(pd.Timestamp(d), np.nan)) for d, f in td]
    fw = []
    for d, f in td:
        i = eqv.index.searchsorted(pd.Timestamp(d))
        if i + 20 < len(eqv):
            fw.append(float(eqv.iloc[i + 20] / eqv.iloc[i] - 1))
    log(f"  урезано дней {len(td)} из {len(days)}; по годам: " + ", ".join(f"{y}: {n}" for y, n in by_y.items())
        + (f"; средняя доля v3, что влезала {np.mean([f for d, f in td]):.0%}; v3 в эти дни {np.nanmean(r_on):+.2%}/день, за 20 дней после {np.mean(fw):+.1%}" if td else "")
        + ("; дни: " + ", ".join(d for d, f in td[:30]) if td else ""))
    rep["урезание"] = dict(n=len(td), years={k: int(v) for k, v in by_y.items()}, days=td[:200])
    # (5)
    log("===== (5) Историческая оценка проскальзывания v3 (ALGOPACK) =====")
    tok = (os.environ.get("ALGOPACK_TOKEN") or "").strip()
    rep["проскальзывание"] = slip_estimate(V[1], Dd, tok) if tok else {}
    json.dump(rep, open(os.path.join(TR.MODELS, "exp50_report.json"), "w"), ensure_ascii=False, indent=1, default=str)
    log("===== ИТОГ ПРОВЕРКИ №50 =====", round(time.time() - t0), "с")


if __name__ == "__main__":
    main()
