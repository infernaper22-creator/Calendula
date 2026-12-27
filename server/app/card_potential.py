"""JP potential limits derived from the active regional master, not global maxima."""
from __future__ import annotations

import datetime as dt
import logging
import math
import sqlite3
import time

from . import master_data, region


log = logging.getLogger("uma-server")


def released(start, now):
    """Interpret SQLite INTEGER/REAL and textual dates without affinity traps.

    Unknown dates are deliberately not considered released.
    """
    if start is None or start == "":
        return True
    try:
        number = float(start)
        return number <= now if math.isfinite(number) else None
    except (ValueError, TypeError, OverflowError):
        try:
            date = dt.datetime.fromisoformat(str(start).replace("Z", "+00:00"))
            if date.tzinfo is None:
                # The JP master calendar is Japanese local time.
                date = date.replace(tzinfo=dt.timezone(dt.timedelta(hours=9)))
            return date.timestamp() <= now
        except (ValueError, TypeError, OverflowError, OSError):
            return None


def limits(now=None):
    """Return proven card caps from the regional master, or None on failure.

    The captured JP bill schema is group + source/target level + start_date.
    Do the date filter in Python: COALESCE(TEXT,0)<=INTEGER in SQLite
    compares storage classes, not numerical timestamps. A group with an
    unparseable date is unknown, not a basis for a destructive repair.
    """
    if region.CURRENT_REGION.get() != "jp":
        return None
    now = time.time() if now is None else now
    try:
        cards = master_data.query("SELECT id, talent_group_id FROM card_data")
        if master_data.has_table("card_talent_level_upgrade_item"):
            rows = master_data.query(
                "SELECT talent_group_id, upgrade_talent_level AS cap, start_date "
                "FROM card_talent_level_upgrade_item")
        elif master_data.has_table("card_talent_upgrade"):
            # Older master schema: talent_level is the NEW level (2..5).
            rows = master_data.query(
                "SELECT talent_group_id, talent_level AS cap, 0 AS start_date "
                "FROM card_talent_upgrade")
        else:
            log.warning("JP potential: regional master has no supported talent table")
            return None
        groups, unknown = {}, set()
        for row in rows:
            group = int(row["talent_group_id"])
            active = released(row["start_date"], now)
            if active is None:
                unknown.add(group)
            elif active:
                cap = int(row["cap"])
                if cap < 1:
                    unknown.add(group)
                else:
                    groups[group] = max(groups.get(group, 1), cap)
        caps = {int(r["id"]): groups[int(r["talent_group_id"])]
                for r in cards if int(r["talent_group_id"]) in groups
                and int(r["talent_group_id"]) not in unknown}
        if not caps:
            log.warning("JP potential: no proven caps (%d cards, %d bill rows, %d invalid-date groups)",
                        len(cards), len(rows), len(unknown))
        return caps
    except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
        log.warning("JP potential: cannot read regional master: %s", exc)
        return None


def edit_level(current, requested, cap):
    """With unknown cap, retain existing potential or allow the safe Lv1."""
    if cap is None:
        if requested == "max":
            return current
        requested = int(requested)
        if requested == 1 or requested == current:
            return requested
        raise ValueError("JP potential maximum unknown for this card; use keep or Lv1.")
    return max(1, min(cap, cap if requested == "max" else int(requested)))


def repair(full_state, caps=None):
    """Clamp only proven excessive owned-card levels and incompatible hints."""
    if region.CURRENT_REGION.get() != "jp":
        return 0
    caps = limits() if caps is None else caps
    if caps is None:
        return 0
    changed = 0
    for card in full_state.get("card_collection") or []:
        if not isinstance(card, dict):
            continue
        cap = caps.get(card.get("card_id"))
        old = card.get("talent_level")
        if cap is None or type(old) is not int or old <= cap:
            continue
        card["talent_level"] = cap
        # The existing card-upgrade/admin rules cap hint levels by awakening.
        hint_cap = 5 if cap >= 7 else 4 if cap >= 6 else 3
        for hint in card.get("skill_data_array") or []:
            if isinstance(hint, dict) and type(hint.get("level")) is int and hint["level"] > hint_cap:
                hint["level"] = hint_cap
        changed += 1
    return changed


def diagnose(path):
    """Read-only schema/date-type report for the user's actual JP master."""
    from pathlib import Path
    with sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True) as db:
        report = {}
        for table in ("card_data", "card_talent_level_upgrade_item",
                      "card_talent_level_upgrade_money", "card_talent_upgrade"):
            columns = [row[1:3] for row in db.execute(f"PRAGMA table_info({table})")]
            info = {"columns": columns}
            if columns:
                info["rows"] = db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if any(col == "start_date" for col, _ in columns):
                info["start_date_storage"] = dict(db.execute(
                    f"SELECT typeof(start_date), COUNT(*) FROM {table} GROUP BY typeof(start_date)"))
            report[table] = info
        return report


if __name__ == "__main__":
    import argparse
    import json
    parser = argparse.ArgumentParser(description="Read-only JP master talent schema diagnostic")
    parser.add_argument("--master", required=True)
    print(json.dumps(diagnose(parser.parse_args().master), indent=2))
