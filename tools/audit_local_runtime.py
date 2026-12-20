"""Count local service log outcomes without retaining request bodies or identities."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re

# Strict categories; no arbitrary endpoints, account identifiers or log content
# are copied to the report. Counts are observations, not proof of correctness.
PATTERNS = {
    "requests": re.compile(r"\bREQUEST [a-zA-Z0-9_/-]+\s*$"),
    "fixture_replays": re.compile(r"\bfixture replay for "),
    "unhandled_noop": re.compile(r"\bno handler/fixture for "),
    "unsupported_refusal": re.compile(r"\bREFUSING unsupported "),
    "registry_failures": re.compile(r"\bregistry: (?:failed to load|dependency missing) "),
    "configuration_failures": re.compile(r"\bclient_config.json unreadable"),
}
RESULT = re.compile(r"\bRESULT [a-zA-Z0-9_/-]+ -> ([0-9]{1,6})\b")


def audit(lines):
    counts = Counter({k: 0 for k in PATTERNS})
    codes = Counter()
    for line in lines:
        for name, pattern in PATTERNS.items():
            if pattern.search(line):
                counts[name] += 1
        match = RESULT.search(line)
        if match:
            codes[match.group(1)] += 1
    return {"observed": dict(counts), "logged_result_codes": dict(codes),
            "scope": "Logged events only; no request correlation, no success-rate estimate, no official fidelity inference."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    args = parser.parse_args()
    with args.log.open(encoding="utf-8", errors="replace") as f:
        print(json.dumps(audit(f), indent=2))


if __name__ == "__main__":
    main()
