"""Read-only inventory of valid locations in a locally supplied SQLite catalog."""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def inspect(path: Path, campaign_id: int) -> dict:
    uri = path.resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        locations = {row[0] for row in db.execute("SELECT id FROM campaign_walking_location")}
        mapping = {}
        for chara_id, *ids in db.execute(
            "SELECT chara_id, location_1, location_2, location_3 "
            "FROM campaign_walking_chara WHERE campaign_id=?", (campaign_id,)
        ):
            mapping.setdefault(chara_id, set()).update(x for x in ids if x and x in locations)
        valid = sorted(k for k, ids in mapping.items() if ids)
        return {"campaign_id": campaign_id, "characters_with_locations": len(valid),
                "eligible_character_ids": valid,
                "rows_without_valid_locations": sorted(k for k, ids in mapping.items() if not ids),
                "scope": "Catalog only. Does not verify client assets, ownership or visible menu."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mdb", type=Path, required=True)
    parser.add_argument("--campaign", type=int, required=True)
    args = parser.parse_args()
    try:
        report = inspect(args.mdb, args.campaign)
    except (OSError, sqlite3.Error) as exc:
        parser.exit(2, f"Catalog unreadable: {exc}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
