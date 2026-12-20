"""Read-only local master.mdb audit for Trainer Notes A/B tests."""
import argparse
import hashlib
import json
import sqlite3
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("master", type=Path)
    parser.add_argument("--at", type=int, default=int(time.time()),
                        help="Unix timestamp for date-based candidate counts (diagnostic only)")
    args = parser.parse_args()
    path = args.master.resolve(strict=True)
    file_hash = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1048576), b""):
            file_hash.update(chunk)
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        ids = [r[0] for r in db.execute(
            "SELECT id FROM card_data WHERE id < 9000000 AND id != 100103 ORDER BY id")]
        counts = {}
        for table in ("card_data", "chara_data", "support_card_data", "note_profile"):
            counts[table] = db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("chara_data", "support_card_data"):
            counts[table + "_date_candidates"] = db.execute(
                f"SELECT count(*) FROM {table} WHERE start_date <= ?", (args.at,)).fetchone()[0]
        print(json.dumps({"master_sha256": file_hash.hexdigest(), "as_of": args.at,
                          "counts": counts, "release_card_array": len(ids),
                          "release_hash": hashlib.sha256(",".join(map(str, ids)).encode()).hexdigest()[:16],
                          "note": "Date candidates are not confirmed client visibility filters."}, indent=2))


if __name__ == "__main__":
    main()
