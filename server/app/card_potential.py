"""JP potential limits derived from the active regional master, not global maxima."""
from __future__ import annotations

import sqlite3
import time

from . import master_data, region


def limits(now=None):
    """Return card ID -> maximum released potential; None when unavailable.

    A talent group can have multiple variants. The master bills are keyed by
    group and target level; a future-dated row is not yet a valid tier.
    """
    if region.CURRENT_REGION.get() != "jp":
        return None
    try:
        rows = master_data.query(
            "SELECT c.id, MAX(u.upgrade_talent_level) AS cap "
            "FROM card_data c JOIN card_talent_level_upgrade_item u "
            "ON u.talent_group_id=c.talent_group_id AND COALESCE(u.start_date,0)<=? "
            "GROUP BY c.id", (int(time.time() if now is None else now),))
        return {r["id"]: max(1, int(r["cap"])) for r in rows}
    except (sqlite3.Error, OSError):
        # No guessing and no destructive migration if the master is missing.
        return None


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
