"""JP owned-card metadata normalization; never changes card ownership or progress."""

from __future__ import annotations

import copy
import logging
import sqlite3
from datetime import datetime

from . import master_data, region, card_potential

log = logging.getLogger("uma-server")
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
_CARD_KEY = "card_collection"
_CHARA_KEY = "chara_collection"
_CLOTH_KEY = "cloth_list_state"


def new_card(card_id: int, rarity: int, now: str) -> dict:
    """Canonical initial card row, with the same timestamp for state and reply."""
    return {"card_id": card_id, "rarity": rarity, "talent_level": 1,
            "create_time": now, "skill_data_array": []}


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        return value if datetime.strptime(value, _TIME_FORMAT).strftime(_TIME_FORMAT) == value else None
    except ValueError:
        return None


def _positive_id(value):
    return type(value) is int and value > 0


def _catalog(ids):
    """Read only owned IDs, with one query per bounded batch, from active master."""
    out = {}
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        marks = ",".join("?" for _ in batch)
        for row in master_data.query(
            "SELECT c.id, c.chara_id, r.rarity, r.get_dress_id_1, r.get_dress_id_2 "
            "FROM card_data c JOIN card_rarity_data r ON r.card_id=c.id "
            f"WHERE c.id IN ({marks}) ORDER BY c.id, r.rarity", tuple(batch)
        ):
            _, rarity_rows = out.setdefault(row["id"], (row["chara_id"], []))
            rarity_rows.append((row["rarity"], row["get_dress_id_1"], row["get_dress_id_2"]))
    return out


def _outfits(rows, rarity):
    """Card-specific outfits at or below an actual master rarity."""
    if not any(r == rarity for r, _, _ in rows):
        return []
    return list(dict.fromkeys(d for r, first, second in rows
                              if r is not None and r <= rarity
                              for d in (first, second)
                              if type(d) is int and d >= 1000))


def dress_ids(card_id: int, rarity: int) -> list:
    """JP gacha reply uses the same master-backed outfits as persisted state."""
    if region.CURRENT_REGION.get() != "jp":
        return []
    card = _catalog([card_id]).get(card_id)
    return _outfits(card[1], rarity) if card else []


def repair(full_state: dict, card_ids=None, *, now: str | None = None) -> tuple[list, list]:
    """Fill missing JP metadata and append only master-backed entitled outfits.

    Call under the existing account write lock/transaction. The caller owns
    persistence and response shaping. Unknown cards/rarities are left alone.
    Existing dates, colors, outfits, skill levels and all progression survive.
    A missing card date uses a known character date, else the repair time;
    missing character dates use the earliest known owned-card date. These
    fallbacks are not claims about the historical acquisition time.
    """
    if region.CURRENT_REGION.get() != "jp":
        return [], []
    cards = full_state.get(_CARD_KEY)
    charas = full_state.get(_CHARA_KEY, [])
    cloth = full_state.get(_CLOTH_KEY, [])
    if not all(isinstance(value, list) for value in (cards, charas, cloth)):
        return [], []
    selected = set(card_ids) if card_ids is not None else None
    owned = [c for c in cards if isinstance(c, dict) and _positive_id(c.get("card_id"))
             and _positive_id(c.get("rarity"))]
    if not owned:
        return [], []
    # Include sibling variants for the earliest character date on repair.
    try:
        catalog = _catalog(sorted({c["card_id"] for c in owned}))
    except (sqlite3.Error, OSError):
        log.warning("JP card metadata repair skipped: regional master unavailable")
        return [], []
    by_chara = {c.get("chara_id"): c for c in charas if isinstance(c, dict)
                and _positive_id(c.get("chara_id"))}
    cloth_ids = {c.get("cloth_id") for c in cloth if isinstance(c, dict)
                 and _positive_id(c.get("cloth_id"))}
    known_dates = {}
    eligible = []
    for card in owned:
        meta = catalog.get(card["card_id"])
        if not meta or not _positive_id(meta[0]):
            continue
        chara_id, rows = meta
        if not any(r == card["rarity"] for r, _, _ in rows):
            continue
        date = _date(card.get("create_time"))
        if date:
            known_dates[chara_id] = min(known_dates.get(chara_id, date), date)
        if selected is None or card["card_id"] in selected:
            eligible.append((card, chara_id, rows))
    if not eligible:
        return [], []
    now = now or datetime.now().strftime(_TIME_FORMAT)
    added_charas, added_cloth = [], []
    for card, chara_id, rows in eligible:
        chara = by_chara.get(chara_id)
        if card.get("create_time") in (None, ""):
            card["create_time"] = (_date((chara or {}).get("create_time"))
                                   or known_dates.get(chara_id) or now)
        if card.get("skill_data_array") is None:
            card["skill_data_array"] = []
        if chara is None:
            chara = {"chara_id": chara_id, "training_num": 0, "love_point": 0,
                     "fan": 1, "max_grade": 0, "dress_id": 2, "mini_dress_id": 2,
                     "love_point_pool": 0}
            charas.append(chara)
            by_chara[chara_id] = chara
            added_charas.append(chara)
        for key in ("dress_color_id", "mini_dress_color_id"):
            if chara.get(key) is None:
                chara[key] = 0
        if chara.get("create_time") in (None, ""):
            chara["create_time"] = known_dates.get(chara_id) or _date(card.get("create_time")) or now
        for dress in _outfits(rows, card["rarity"]):
            if dress not in cloth_ids:
                item = {"cloth_id": dress}
                cloth.append(item)
                added_cloth.append(item)
                cloth_ids.add(dress)
    if added_charas:
        full_state[_CHARA_KEY] = charas
    if added_cloth:
        full_state[_CLOTH_KEY] = cloth
    return added_charas, added_cloth


def repair_login(full_state: dict, data: dict) -> None:
    """Normalize the existing login snapshot and its persisted backing rows."""
    if region.CURRENT_REGION.get() != "jp":
        return
    repair(full_state)
    card_potential.repair(full_state)
    for wire_key, state_key in (("card_list", _CARD_KEY), ("chara_list", _CHARA_KEY),
                                ("cloth_list", _CLOTH_KEY)):
        if wire_key in data and state_key in full_state:
            data[wire_key] = copy.deepcopy(full_state[state_key])
