#!/usr/bin/env python3
"""Validate the private-master distribution payload for Global 1.36.0.

Run from the repository root:
    python tools/validate_daily_legend_distribution.py --mdb master.mdb
Optionally retain a generated private master:
    python tools/validate_daily_legend_distribution.py --mdb master.mdb --output build/master.mdb
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mdb", type=Path, default=ROOT / "master.mdb")
    ap.add_argument("--output", type=Path, help="optional path for a generated private master copy")
    args = ap.parse_args()
    source = args.mdb.resolve()
    if not source.is_file():
        ap.error(f"master database not found: {source}")

    os.environ["MASTER_MDB_PATH"] = str(source)
    from app import custom_support

    before_hash = sha256(source)
    src = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    try:
        rows = custom_support._daily_legend_race_rows(src)
        native_count = int(src.execute("SELECT COUNT(*) FROM daily_legend_race").fetchone()[0])
        trophy_count = sum(bool(src.execute(
            "SELECT 1 FROM race_trophy WHERE race_instance_id=? LIMIT 1",
            (r["race_instance_id"],)).fetchone()) for r in rows)
    finally:
        src.close()

    if not rows:
        raise SystemExit("FAIL: no additional trophy-backed event Legend Races were found")
    if len(rows) != trophy_count:
        raise SystemExit(f"FAIL: only {trophy_count}/{len(rows)} additions have trophy mappings")

    if args.output:
        output = args.output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
    else:
        tmpdir = Path(tempfile.mkdtemp(prefix="uma_daily_legend_pack_"))
        output = tmpdir / "master.mdb"
    shutil.copy2(source, output)

    db = sqlite3.connect(output)
    try:
        cols = list(rows[0].keys())
        quoted = ",".join('"' + c + '"' for c in cols)
        marks = ",".join("?" for _ in cols)
        for row in rows:
            db.execute(f'INSERT INTO daily_legend_race ({quoted}) VALUES ({marks})',
                       tuple(row[c] for c in cols))
        db.commit()
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        final_count = int(db.execute("SELECT COUNT(*) FROM daily_legend_race").fetchone()[0])
        verified = db.execute(
            "SELECT COUNT(*) FROM daily_legend_race d "
            "JOIN race_trophy t ON t.race_instance_id=d.race_instance_id "
            "WHERE d.id BETWEEN 20000 AND 29999"
        ).fetchone()[0]
        samples = db.execute(
            "SELECT id,race_instance_id,legend_race_boss_npc_id "
            "FROM daily_legend_race WHERE id BETWEEN 20000 AND 29999 ORDER BY id"
        ).fetchall()
    finally:
        db.close()

    if integrity != "ok":
        raise SystemExit(f"FAIL: SQLite integrity_check returned {integrity}")
    if final_count != native_count + len(rows):
        raise SystemExit(f"FAIL: expected {native_count + len(rows)} daily rows, got {final_count}")
    if verified != len(rows):
        raise SystemExit(f"FAIL: expected {len(rows)} trophy-backed additions, got {verified}")
    if sha256(source) != before_hash:
        raise SystemExit("FAIL: source master changed during validation")

    print("OK: source master unchanged")
    print(f"OK: original daily rows: {native_count}")
    print(f"OK: additional event rows: {len(rows)}")
    print(f"OK: total daily rows in generated copy: {final_count}")
    print(f"OK: trophy associations: {verified}/{len(rows)}")
    print(f"OK: SQLite integrity_check: {integrity}")
    print(f"Generated copy: {output}")
    print(f"First addition: {samples[0]}")
    print(f"Last addition: {samples[-1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
