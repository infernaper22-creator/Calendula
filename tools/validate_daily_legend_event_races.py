"""Validate the expanded Daily Legend Race catalogue against master.mdb.

Run from the server directory:
    python tools/validate_daily_legend_event_races.py
"""
from __future__ import annotations

from app import master_data
from app.handlers import daily_races


def main() -> int:
    rows = daily_races._all_daily_legend_rows()
    native = [r for r in rows if int(r["id"]) < daily_races._DAILY_LEGEND_EVENT_ID_BASE]
    added = [r for r in rows if int(r["id"]) >= daily_races._DAILY_LEGEND_EVENT_ID_BASE]
    errors: list[str] = []
    seen_instances: set[int] = set()
    seen_trophies: set[int] = set()

    for row in rows:
        race_id = int(row["id"])
        instance_id = int(row["race_instance_id"])
        if instance_id in seen_instances:
            errors.append(f"duplicate race_instance_id={instance_id} (daily id={race_id})")
        seen_instances.add(instance_id)

        trophy_rows = master_data.query(
            "SELECT trophy_id, event_type FROM race_trophy "
            "WHERE race_instance_id=? ORDER BY id", (instance_id,))
        if not trophy_rows:
            errors.append(f"daily id={race_id}: no race_trophy for race_instance_id={instance_id}")
        else:
            trophy_id = int(trophy_rows[0]["trophy_id"])
            if trophy_id in seen_trophies:
                errors.append(f"duplicate trophy_id={trophy_id} (daily id={race_id})")
            seen_trophies.add(trophy_id)
            if int(trophy_rows[0]["event_type"] or 0) != 1:
                errors.append(f"daily id={race_id}: trophy {trophy_id} is not an event trophy")

        boss_id = int(row["legend_race_boss_npc_id"])
        if master_data.query_one(
                "SELECT id FROM legend_race_boss_npc WHERE id=?", (boss_id,)) is None:
            errors.append(f"daily id={race_id}: missing boss NPC {boss_id}")
        try:
            if not daily_races.index_boss_data(boss_id):
                errors.append(f"daily id={race_id}: empty boss_data for NPC {boss_id}")
            if not daily_races._legend_opponents(row, 8675309):
                errors.append(f"daily id={race_id}: no opponent field")
        except Exception as exc:  # report every bad row, not just the first
            errors.append(f"daily id={race_id}: projection failed: {exc}")

    palmer = [r for r in rows if int(r["legend_race_boss_npc_id"]) == 131]
    if len(palmer) != 1:
        errors.append(f"expected exactly one Palmer entry (boss NPC 131), found {len(palmer)}")

    print(f"Daily Legend Race catalogue: {len(rows)} total "
          f"({len(native)} native + {len(added)} event additions)")
    print(f"Unique race instances: {len(seen_instances)}; unique assigned trophies: {len(seen_trophies)}")
    print(f"Palmer entry: {palmer[0]['id']} / race_instance_id {palmer[0]['race_instance_id']}" if palmer else "Palmer entry: MISSING")
    if errors:
        print("VALIDATION FAILED:")
        for error in errors:
            print(f" - {error}")
        return 1
    print("VALIDATION OK: every listed event race has a boss, opponents, and its own event trophy.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
