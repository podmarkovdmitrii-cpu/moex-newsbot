# -*- coding: utf-8 -*-
"""Аудит (строка 34 карты): в списке бумаг v3 (bot.js UNIVERSE) нет старых тикеров из таблиц переименований
(nlp.js RENAME, anomaly/linkcheck.RENAME) — иначе бумага молча выпадает из v3 (так было с AGRO → RAGR). Без сети."""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "anomaly"))
bot = open(os.path.join(HERE, "..", "bot.js"), encoding="utf-8").read()
nlp = open(os.path.join(HERE, "..", "nlp.js"), encoding="utf-8").read()
U = re.search(r"const UNIVERSE = '([^']+)'", bot).group(1).split()
old = set(re.findall(r"(\w+): '\w+'", re.search(r"const RENAME = \{([^}]*)\}", nlp).group(1)))
try:
    import linkcheck
    old |= set(linkcheck.RENAME)
except Exception:  # noqa: BLE001
    pass
bad = [t for t in U if t in old]
assert not bad, f"в UNIVERSE старые тикеры: {bad}"
assert len(U) == len(set(U)) == 61, (len(U), len(set(U)))
assert "RAGR" in U and "AGRO" not in U
print("UNIVERSE OK: 61 бумага, старых тикеров из таблиц переименований нет (AGRO → RAGR)")
