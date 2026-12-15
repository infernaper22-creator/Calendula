#!/usr/bin/env python3
"""Static validation for the Transfer eligibility patch."""
from pathlib import Path
import ast

path = Path(__file__).resolve().parents[1] / "server/app/handlers/transfer.py"
source = path.read_text(encoding="utf-8")
ast.parse(source)
checks = {
    "detail filters roster": "eligible_roster = [chara for chara in roster if _is_eligible(row, chara)]" in source,
    "exec validates submitted Umas": "if not _is_eligible(row, c)" in source,
    "unknown conditions fail closed": "return False" in source[source.index("def _condition_met"):source.index("def _eligibility_conditions")],
    "all configured conditions required": "return all(_condition_met(chara, ctype, value1) for ctype, value1 in conditions)" in source,
}
for label, passed in checks.items():
    print(("PASS" if passed else "FAIL") + ": " + label)
if not all(checks.values()):
    raise SystemExit(1)
print("Transfer eligibility patch: OK")
