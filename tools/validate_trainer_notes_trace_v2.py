"""Offline validation of new hook metadata, not of native IL2CPP signatures."""
import argparse
import csv
from collections import Counter
import json

HOOKS = {
    ("Gallop.CharacterNoteSelectViewController", "InitializeEachPlayIn"): ("0x5081400", "0"),
    ("Gallop.WorkCharaData", "GetList"): ("0x4612740", "0"),
    ("Gallop.WorkSupportCardData", "GetCharaIdList"): ("0x4702300", "0"),
    ("Gallop.WorkSupportCardData", "GetSupportCardListByCharaId"): ("0x47026c0", "1"),
    ("Gallop.WorkCardData", "GetCardList"): ("0x4600190", "0"),
    ("Gallop.WorkCardData", "GetCardIdList"): ("0x46006d0", "1"),
    ("Gallop.WorkCardData", "HasCardByCharaId"): ("0x46005f0", "1"),
}
RELEASE = ("Gallop.WorkCardData", "get_ReleaseCardIdList")

def audit(methods, fields):
    with open(methods, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    counts = Counter(r["rva"].lower() for r in rows if r["rva"])
    checks = {}
    for (cls, method), (rva, argc) in HOOKS.items():
        matches = [r for r in rows if r["image"] == "umamusume.dll" and
                   r["class"] == cls and r["method"] == method and r["params"] == argc]
        checks[f"{cls}.{method}"] = len(matches) == 1 and matches[0]["rva"].lower() == rva and counts[rva] == 1
    release = [r for r in rows if r["image"] == "umamusume.dll" and
               (r["class"], r["method"]) == RELEASE and r["params"] == "0"]
    shared = counts[release[0]["rva"].lower()] if len(release) == 1 else 0
    checks["release getter shared RVA (must not hook)"] = shared > 1
    with open(fields, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    field = [r for r in rows if r["image"] == "umamusume.dll" and r["class"] == RELEASE[0] and
             r["field"] == "<ReleaseCardIdList>k__BackingField" and r["static"] == "0"]
    checks["release backing field present"] = len(field) == 1
    return checks, shared

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("methods")
    p.add_argument("fields")
    a = p.parse_args()
    checks, shared = audit(a.methods, a.fields)
    print(json.dumps({"checks": checks, "release_getter_rva_occurrences": shared}, indent=2))
    print("Runtime parameter/return types must still be validated; TSV contains no ABI signatures.")
    raise SystemExit(0 if all(checks.values()) else 1)
