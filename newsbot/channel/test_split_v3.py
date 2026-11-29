# -*- coding: utf-8 -*-
"""Аудит P2-3: v3 (regime.js splitAdjust) делает ту же поправку на сплит/консолидацию, что common.adjust_splits в исследованиях. Без сети."""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common  # noqa: E402

rows = [["2026-01-%02d" % (i + 1), 100 + i, 101 + i, 99 + i, 100 + i, 1e6] for i in range(10)]
rows[5:] = [[d, o / 10, h / 10, l / 10, c / 10, v] for d, o, h, l, c, v in rows[5:]]          # сплит 1:10 с 6-го дня
rows += [["2026-01-20", 50.0, 51.0, 49.0, 50.0, 1e6]]                                          # консолидация 1:5 (с 10,9 до 50)
js = subprocess.run(["node", "-e", "const RG=require(process.argv[1]);console.log(JSON.stringify(RG.splitAdjust(JSON.parse(process.argv[2]))))",
                     os.path.join(HERE, "..", "regime.js"), json.dumps(rows)], capture_output=True, text=True, check=True).stdout
adj = json.loads(js)
B = common.adjust_splits([dict(o=r[1], h=r[2], l=r[3], c=r[4]) for r in rows])
for a, b in zip(adj, B):
    for k, f in ((1, "o"), (2, "h"), (3, "l"), (4, "c")):
        assert abs(a[k] - b[f]) < 1e-9, (a, b)
assert all(r[5] == 1e6 for r in adj)                                   # оборот не меняется
ch = [adj[i][4] / adj[i - 1][4] for i in range(1, len(adj))]
assert max(ch) < 3.5 and min(ch) > 1 / 3.5, ch                         # после поправки скачков нет — ложного стопа −90% не будет
assert abs(adj[-1][4] - 50.0) < 1e-9                                   # последние цены — как на бирже (в них заявки)
print("v3 сплит OK: regime.splitAdjust совпадает с common.adjust_splits (сплит 1:10 и консолидация 1:5), скачков нет")
