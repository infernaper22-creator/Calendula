#!/usr/bin/env python3
"""Rebuild the Hachimi private master pack against the current local master.mdb.

This script only reads local SQLite files and writes the server's private pack.
It never calls the official game API or a community version endpoint.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--region", choices=("global",), default="global")
    parser.add_argument("--mdb", type=Path, required=True)
    args = parser.parse_args()
    source = args.mdb.expanduser().resolve()
    if not source.is_file():
        print(f"[PRIVATE MASTER] ERROR: master.mdb not found: {source}")
        return 2

    os.environ["UMA_REGION"] = args.region
    os.environ["MASTER_MDB_PATH"] = str(source)

    from app import custom_support as C
    from app import master_data as M

    base_hash = C.digest_file(source)
    print(f"[PRIVATE MASTER] Source: {source}")
    print(f"[PRIVATE MASTER] Base SHA-256: {base_hash}")
    result = C.rebase_if_needed()

    if result.get("updated"):
        print(f"[PRIVATE MASTER] Pack updated: {result.get('digest', '')[:16]}")
        print(f"[PRIVATE MASTER] Additional daily Legend Races: {result.get('daily_legend_races', 0)}")
        print(f"[PRIVATE MASTER] Event date overrides: {result.get('event_windows', 0)}")
    else:
        print(f"[PRIVATE MASTER] No rebuild required: {result.get('reason', 'base unchanged')}")

    manifest = C.manifest()
    if not manifest:
        if result.get("deactivated") or result.get("skipped"):
            print("[PRIVATE MASTER] No compatible private pack is active; stock master remains usable.")
            return 0
        print("[PRIVATE MASTER] ERROR: no active manifest after rebase")
        return 2
    if manifest.get("base_sha256") != base_hash:
        print("[PRIVATE MASTER] ERROR: active pack still targets a different base master")
        return 2

    pack_path = C.root() / "packs" / manifest["digest"] / "master.mdb"
    if not pack_path.is_file():
        print(f"[PRIVATE MASTER] WARNING: published master missing: {pack_path}")
        print("[PRIVATE MASTER] Skipping previous publication.")
        print("[PRIVATE MASTER] Continuing without published master.")
        return 0
    db = sqlite3.connect(pack_path.as_uri() + "?mode=ro", uri=True)
    try:
        integrity = db.execute("PRAGMA quick_check").fetchone()[0]
        if integrity != "ok":
            print(f"[PRIVATE MASTER] ERROR: generated master quick_check={integrity}")
            return 2
        actual = int(db.execute(
            "SELECT COUNT(*) FROM daily_legend_race WHERE id BETWEEN 20000 AND 29999"
        ).fetchone()[0])
        expected = len(manifest.get("daily_legend_races") or [])
        if actual != expected:
            print(f"[PRIVATE MASTER] ERROR: manifest lists {expected} additional races, MDB contains {actual}")
            return 2
        trophies = int(db.execute(
            "SELECT COUNT(*) FROM daily_legend_race d JOIN race_trophy t "
            "ON t.race_instance_id=d.race_instance_id "
            "WHERE d.id BETWEEN 20000 AND 29999"
        ).fetchone()[0])
        if trophies != expected:
            print(f"[PRIVATE MASTER] ERROR: only {trophies}/{expected} injected races have trophy mappings")
            return 2
        for event in manifest.get("events") or []:
            family = event.get("family")
            if family == "training_challenge":
                table, key, end_col = "training_challenge_master", "id", "end_result_date"
            elif family == "story_event":
                table, key, end_col = "story_event_data", "story_event_id", "end_date"
            else:
                print(f"[PRIVATE MASTER] ERROR: unsupported protocol-1 event family: {family!r}")
                return 2
            found = db.execute(
                f'SELECT 1 FROM "{table}" WHERE "{key}"=? AND start_date=? AND "{end_col}"=?',
                (event.get("event_id"), event.get("start_date"), event.get("end_date"))
            ).fetchone()
            if not found:
                print(f"[PRIVATE MASTER] ERROR: Hachimi event probe failed for {family} #{event.get('event_id')}")
                return 2
        for override in manifest.get("event_window_overrides") or []:
            kind = override.get("kind")
            if kind == "story":
                table, key, start_col, end_col = "story_event_data", "story_event_id", "start_date", "end_date"
            elif kind == "transfer":
                table, key, start_col, end_col = "transfer_event_data", "transfer_event_id", "start_date", "end_date"
            elif kind == "limited":
                table, key, start_col, end_col = "limited_exchange", "id", "start_date", "end_date"
            elif kind in ("outing", "campaign"):
                table, key, start_col, end_col = "campaign_data", "campaign_id", "start_time", "end_time"
            else:
                print(f"[PRIVATE MASTER] ERROR: unsupported event window kind {kind!r}")
                return 2
            row = db.execute(f'SELECT "{start_col}","{end_col}" FROM "{table}" WHERE "{key}"=?',
                             (override.get("id"),)).fetchone()
            if not row or int(row[0]) >= int(row[1]):
                print(f"[PRIVATE MASTER] ERROR: event window validation failed for {kind} #{override.get('id')}")
                return 2
        print(f"[PRIVATE MASTER] SQLite quick_check: {integrity}")
        print(f"[PRIVATE MASTER] Verified injected daily Legend Races: {actual}/{expected}; trophy mappings: {trophies}/{expected}")
        print(f"[PRIVATE MASTER] Verified Hachimi protocol-1 event probes: {len(manifest.get('events') or [])}")
    finally:
        db.close()

    # Confirm the source database is still the exact Steam copy.
    if C.digest_file(M.MASTER_MDB_PATH) != base_hash:
        print("[PRIVATE MASTER] ERROR: source master changed during pack generation")
        return 2
    print("[PRIVATE MASTER] OK: base master untouched; private pack ready for Hachimi Redirect.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
