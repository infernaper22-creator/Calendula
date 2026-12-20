"""Offline cross-check of the six hook candidates against a client codedump."""
import argparse
import csv
from collections import Counter
import json

HOOKS = {
    ("Gallop.CharacterNoteSelectViewController", "CreateCharaList"): ("0x5081cb0", "0"),
    ("Gallop.CharacterNoteSelectViewController", "CreateScrollContents"): ("0x5081f60", "1"),
    ("Gallop.CharacterNoteSelectViewController/<InitializeEachPlayIn>d__12", "MoveNext"): ("0x50839e0", "0"),
    ("Gallop.MasterDataUtil", "IsAvailableChara"): ("0x45b48f0", "2"),
    ("Gallop.CharacterNoteSelectViewController/<>c", "<CreateCharaList>b__19_0"): ("0x50831c0", "1"),
    ("Gallop.SortFilterSetting", "Load"): ("0x48bd510", "1"),
}
FIELDS = {
    ("Gallop.CharacterNoteSelectViewController", "_availableCharaIdArrayCache"): ("0x30", "0"),
    ("Gallop.CharacterNoteSelectViewController", "_infoList"): ("0x38", "0"),
    ("Gallop.CharacterNoteInfo", "<HaveChara>k__BackingField"): ("0x30", "0"),
    ("Gallop.SortFilterSetting", "Filters"): ("0x28", "0"),
    ("Gallop.SortFilterSetting/SaveTag", "CharacterNoteSelect"): ("0x0", "1"),
}


def audit(methods, fields):
    with open(methods, encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    counts = Counter(r["rva"].lower() for r in rows if r["rva"])
    relevant = {(r["class"], r["method"]): r for r in rows
                if r["image"] == "umamusume.dll" and (r["class"], r["method"]) in HOOKS}
    checks = {}
    for key, (rva, argc) in HOOKS.items():
        row = relevant.get(key)
        checks[".".join(key)] = bool(row and row["rva"].lower() == rva and row["params"] == argc and counts[rva] == 1)
    with open(fields, encoding="utf-8-sig", newline="") as f:
        relevant = {(r["class"], r["field"]): r for r in csv.DictReader(f, delimiter="\t")
                    if r["image"] == "umamusume.dll" and (r["class"], r["field"]) in FIELDS}
    for key, (offset, static) in FIELDS.items():
        row = relevant.get(key)
        checks[".".join(key)] = bool(row and row["offset"].lower() == offset and row["static"] == static)
    return checks


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("methods")
    p.add_argument("fields")
    args = p.parse_args()
    checks = audit(args.methods, args.fields)
    print(json.dumps(checks, indent=2))
    print("TSV metadata only; runtime signatures cannot be inferred from these columns.")
    raise SystemExit(0 if all(checks.values()) else 1)
