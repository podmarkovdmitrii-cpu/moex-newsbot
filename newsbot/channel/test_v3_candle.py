# -*- coding: utf-8 -*-
"""Аудит, партия 3: порядок событий внутри дневной свечи v3 (regime.js run). Без сети.

Проверяется, что движок не завышает v3 оптимистичным порядком:
1) стоп и цель в одной свече — засчитывается стоп (лонг и шорт);
2) гэп через стоп — выход по цене открытия, не по стопу (лонг и шорт);
3) гэп через цель — выход по открытию (заявка-лимит исполняется по лучшей цене открытия);
4) безубыток/трейлинг пересчитываются по закрытию и действуют со следующего дня — не в той же свече, где была лучшая цена.
Сделка — тестовое семейство «tst»: сигнал в день AT, вход по открытию следующего дня (как у всех семейств v3).
Не является индивидуальной инвестиционной рекомендацией.
"""
import json
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
REG = os.path.join(HERE, "..", "regime.js")

JS = r"""
const RG = require(process.argv[1]); const C = JSON.parse(process.argv[2]);
RG.FAM.tst_l = { side: 1, entry: (s, i, p) => (i === p.at ? 1 : 0), exitSig: () => false };
RG.FAM.tst_s = { side: -1, entry: (s, i, p) => (i === p.at ? 1 : 0), exitSig: () => false };
const out = [];
for (const c of C) {
  const days = c.rows.map(r => r[0]);
  const D = RG.prepare({ days, sec: { TST: c.rows }, imoex: c.rows.map(r => [r[0], 1000, 1000, 1000, 1000, 0]), div: {}, divTaxOnly: 1 });
  const P = { capital: 1e6, riskPct: 0.01, stopPct: 0.03, maxPos: 3, maxPosPct: 0.34, minValue: 1e7, topN: 0, regime: { ma: 50, slope: 5, confirm: 1 },
              modules: [{ fam: c.fam, on: [1, 0, -1], p: { at: c.at }, take: c.take || null, be: c.be || 0, trail: 0, hold: 0 }] };
  const r = RG.run(D, P, { from: 0, to: days.length - 1 });
  out.push(r.trades.map(t => ({ d0: t.d0, d1: t.d1, entry: t.entry, exit: t.exit, reason: t.reason, side: t.side })));
}
console.log(JSON.stringify(out));
"""


def base(n=90):
    import datetime as dt
    d0 = dt.date(2026, 1, 1)
    rows = []
    for k in range(n):
        d = (d0 + dt.timedelta(days=k)).isoformat()
        rows.append([d, 100.0, 100.5, 99.5, 100.0, 1e9])
    return rows


AT = 80          # сигнал в день 80, вход по открытию дня 81 (цена 100), проверочная свеча — день 82


def case(fam, day82, take=None, be=0, day83=None):
    rows = base()
    rows[82] = [rows[82][0]] + day82 + [1e9]
    if day83:
        rows[83] = [rows[83][0]] + day83 + [1e9]
    return dict(fam=fam, at=AT, take=take, be=be, rows=rows)


CASES = [
    case("tst_l", [100.0, 110.0, 96.0, 105.0], take=3),     # 0 лонг: стоп 97 и цель 109 в одной свече
    case("tst_l", [94.0, 95.0, 93.0, 94.5], take=3),        # 1 лонг: гэп вниз через стоп
    case("tst_l", [112.0, 113.0, 111.0, 112.0], take=3),    # 2 лонг: гэп вверх через цель
    case("tst_s", [100.0, 104.0, 90.0, 95.0], take=3),      # 3 шорт: стоп 103 и цель 91 в одной свече
    case("tst_s", [106.0, 107.0, 105.0, 106.0], take=3),    # 4 шорт: гэп вверх через стоп
    case("tst_l", [100.0, 104.0, 98.0, 103.0], be=1,        # 5 лонг, безубыток после +1R: в день 82 лучшая 104, минимум 98 — выхода нет;
         day83=[101.0, 101.5, 99.5, 100.5]),               #   стоп переносится на 100 по закрытию 82 → выход в день 83 по 100
]

res = json.loads(subprocess.run(["node", "-e", JS, REG, json.dumps(CASES)], capture_output=True, text=True, check=True).stdout)
day = lambda k: CASES[0]["rows"][k][0]
first = [r[0] if r else None for r in res]
for k, t in enumerate(first):
    assert t and t["d0"] == day(81) and abs(t["entry"] - 100.0) < 0.3, (k, t)          # открытие 100 ± проскальзывание модели

t = first[0]; assert t["d1"] == day(82) and t["reason"] == "Стоп 3%" and 96.8 < t["exit"] < 97.2, t            # стоп раньше цели
t = first[1]; assert t["d1"] == day(82) and t["reason"] == "Стоп 3%" and 93.5 < t["exit"] <= 94.0, t            # по открытию 94, не по 97
t = first[2]; assert t["d1"] == day(82) and t["reason"] == "Цель" and abs(t["exit"] - 112.0) < 1e-9, t           # по открытию 112
t = first[3]; assert t["d1"] == day(82) and t["reason"] == "Стоп 3%" and 102.8 < t["exit"] < 103.2, t           # шорт: стоп раньше цели
t = first[4]; assert t["d1"] == day(82) and t["reason"] == "Стоп 3%" and 106.0 <= t["exit"] < 106.5, t           # шорт: по открытию 106
t = first[5]; assert t["d1"] == day(83) and t["reason"] == "Безубыток/трейлинг" and 99.5 < t["exit"] <= 100.0, t  # безубыток — со следующего дня
print("v3 порядок свечи OK: стоп раньше цели (лонг/шорт), гэп через стоп — по открытию, гэп через цель — по открытию, безубыток — со следующего дня")
