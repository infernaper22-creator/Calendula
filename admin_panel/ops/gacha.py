"""Server-wide gacha banner visibility controls."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from app import config as server_config
from app import master_data as M
from app.handlers import gacha as gacha_handler

from . import op
from .common import chara_name, text, OpError, region_name


def _config_file() -> dict:
    try:
        with open(server_config.CONFIG_PATH, encoding="utf-8") as fh:
            value = json.load(fh)
        return value if isinstance(value, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as ex:
        raise OpError(f"Cannot read {server_config.CONFIG_PATH}: {ex}") from ex


def _banner_art_catalog() -> dict:
    """Read the local GameTora import manifest; never performs network access."""
    root = Path(__file__).resolve().parents[1] / "cache" / "gacha_sources"
    if region_name() == "jp":
        root = root / "jp"
    path = root / "banner_art_manifest.json"
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        banners = data.get("banners", {}) if isinstance(data, dict) else {}
        return banners if isinstance(banners, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _banner_catalog() -> list[dict]:
    art_catalog = _banner_art_catalog()
    rows = M.query("""
        SELECT g.id, g.card_type, g.type, g.disp_order,
               g.start_date, g.end_date, g.cost_type, g.cost_single, g.daily_pay_cost,
               COUNT(a.card_id) AS card_count
        FROM gacha_data g
        LEFT JOIN gacha_available a ON a.gacha_id=g.id
        GROUP BY g.id, g.card_type, g.type, g.disp_order, g.start_date, g.end_date,
                 g.cost_type, g.cost_single, g.daily_pay_cost
        ORDER BY g.disp_order DESC, g.id DESC
    """)
    banners = []
    seen = set()
    for r in rows:
        gid = int(r["id"])
        seen.add(gid)
        banners.append(_describe(
            gid, int(r["card_type"] or 0), int(r["card_count"] or 0),
            gacha_type=int(r["type"] or 0),
            start_date=int(r["start_date"] or 0), end_date=int(r["end_date"] or 0),
            cost_type=int(r["cost_type"] or 0), cost_single=int(r["cost_single"] or 0),
            daily_pay_cost=int(r["daily_pay_cost"] or 0),
            art_meta=art_catalog.get(str(gid), {}),
        ))

    # Include custom banners defined only in gacha_banners.json.
    custom_path = gacha_handler._CONFIG_PATH
    try:
        with open(custom_path, encoding="utf-8") as fh:
            custom = json.load(fh).get("banners", [])
    except (OSError, ValueError, AttributeError):
        custom = []
    for b in custom:
        try:
            gid = int(b["gacha_id"])
        except (KeyError, TypeError, ValueError):
            continue
        if gid not in seen:
            banners.append(_describe(
                gid, int(b.get("card_type") or 0), len(b.get("pool") or []),
                pickup_ids=[c.get("card_id") for c in b.get("pool", []) if c.get("is_pickup")],
                cost_type=int(b.get("cost_type") or 0), cost_single=int(b.get("cost_single") or 0),
                daily_pay_cost=int(b.get("daily_pay_cost") or 0),
            ))
    if region_name() == "jp":
        playable = set(gacha_handler.catalogue_banner_ids())
        for banner in banners:
            banner["selectable"] = banner["id"] in playable
    return banners


def _featured_entries(gid: int, card_type: int, pickup_ids, art_meta: dict, banner_start: int = 0) -> list[dict]:
    """Resolve featured cards, keep only the highest rarity, and annotate outfits.

    GameTora's card-to-banner mapping is preferred for standard history banners.
    For other banners, use the server master gacha_available pickup flags.
    """
    table = "support_card_data" if card_type == 2 else "card_data"
    candidates = []
    manifest_cards = art_meta.get("featured_cards")
    if isinstance(manifest_cards, list) and manifest_cards:
        for item in manifest_cards:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "").strip().lower()
            expected_type = "support" if card_type == 2 else "character"
            if item_type and item_type != expected_type:
                continue
            try:
                card_id = int(item.get("id"))
            except (TypeError, ValueError):
                continue
            candidates.append(card_id)
    else:
        candidates.extend(pickup_ids or [])

    # Preserve order while removing duplicate IDs.
    ids = []
    for raw_id in candidates:
        try:
            card_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        if card_id not in ids:
            ids.append(card_id)

    entries = []
    for card_id in ids:
        card = M.query_one(f"SELECT id, chara_id FROM {table} WHERE id=?", (card_id,))
        if not card:
            continue
        # gacha_available.rarity describes the rarity in this particular pool;
        # default_rarity/support_card_data.rarity is only a fallback.
        available = M.query_one(
            "SELECT rarity, odds FROM gacha_available WHERE gacha_id=? AND card_id=? AND card_type=?",
            (gid, card_id, card_type),
        )
        odds = int(available["odds"] or 0) if available else 0
        if available:
            rarity = int(available["rarity"] or 0)
        else:
            rarity_row = M.query_one(
                f"SELECT {'rarity' if card_type == 2 else 'default_rarity'} AS rarity FROM {table} WHERE id=?",
                (card_id,),
            )
            rarity = int(rarity_row["rarity"] or 0) if rarity_row else 0

        chara_id = int(card["chara_id"] or 0)
        name = chara_name(chara_id)
        if not name:
            continue

        is_alt_outfit = False
        if card_type == 1:
            # A character card does not always share its ID with the costume
            # it represents. Prefer the costume released with this banner:
            # dress_data.start_time matches gacha_data.start_date in Global.
            dress = None
            if banner_start:
                dress = M.query_one(
                    "SELECT id, costume_type FROM dress_data "
                    "WHERE chara_id=? AND start_time=? "
                    "ORDER BY disp_order DESC, id DESC LIMIT 1",
                    (chara_id, banner_start),
                )
            # Exact-ID matching remains a fallback for older/custom data
            # where the banner date is unavailable or not aligned.
            if not dress:
                dress = M.query_one(
                    "SELECT id, costume_type FROM dress_data WHERE id=? AND chara_id=?",
                    (card_id, chara_id),
                )
            # Some Global banners (notably #30144) use a character-card ID
            # ending in 02 while its costume is stored under a separate
            # dress_data ID. In that case the card variant is the alternate
            # costume; resolve the latest released non-base costume for that
            # character. Limit this fallback to the 02 variant so an unrelated
            # later costume cannot relabel a base/other card as alternate.
            if not dress and card_id % 100 == 2 and banner_start:
                dress = M.query_one(
                    "SELECT id, costume_type FROM dress_data "
                    "WHERE chara_id=? AND costume_type=0 AND id NOT LIKE '901%' "
                    "AND start_time<=? "
                    "ORDER BY start_time DESC, disp_order DESC, id DESC LIMIT 1",
                    (chara_id, banner_start),
                )
            # In Global master data, the playable/base outfit uses
            # costume_type=1; costume_type=0 represents an alternate outfit.
            if dress:
                is_alt_outfit = int(dress["costume_type"] or 0) != 1

        entries.append({
            "id": card_id,
            "chara_id": chara_id,
            "name": name,
            "rarity": rarity,
            "odds": odds,
            "alt_outfit": is_alt_outfit,
        })

    if not entries:
        return []

    highest_rarity = max(item["rarity"] for item in entries)
    top = [item for item in entries if item["rarity"] == highest_rarity]

    # A character may have more than one featured card/version in the same
    # banner. Show the character once, marking it as alternate only when the
    # highest-rarity featured version(s) are exclusively alternate outfits.
    grouped = {}
    for item in top:
        grouped.setdefault(item["chara_id"], []).append(item)

    result = []
    for chara_id, variants in grouped.items():
        alt_only = all(item["alt_outfit"] for item in variants)
        result.append({
            "chara_id": chara_id,
            "name": variants[0]["name"],
            "alt_outfit": alt_only,
            "card_ids": [item["id"] for item in variants],
            "rarity": highest_rarity,
        })
    return result


def _featured_details(gid: int, card_type: int, pickup_ids, banner_start: int = 0) -> list[dict]:
    """Return every pickup character and its exact share of the draw pool."""
    table = "support_card_data" if card_type == 2 else "card_data"
    total_row = M.query_one(
        "SELECT COALESCE(SUM(odds), 0) AS total FROM gacha_available WHERE gacha_id=?",
        (gid,),
    )
    total_odds = int(total_row["total"] or 0) if total_row else 0
    details = []
    seen = set()
    for raw_id in pickup_ids or []:
        try:
            card_id = int(raw_id)
        except (TypeError, ValueError):
            continue
        if card_id in seen:
            continue
        seen.add(card_id)
        card = M.query_one(f"SELECT id, chara_id FROM {table} WHERE id=?", (card_id,))
        if not card:
            continue
        available = M.query_one(
            "SELECT rarity, odds FROM gacha_available "
            "WHERE gacha_id=? AND card_id=? AND card_type=?",
            (gid, card_id, card_type),
        )
        if not available:
            continue
        chara_id = int(card["chara_id"] or 0)
        name = chara_name(chara_id)
        if not name:
            continue
        alt_outfit = False
        if card_type == 1:
            dress = None
            if banner_start:
                dress = M.query_one(
                    "SELECT id, costume_type FROM dress_data "
                    "WHERE chara_id=? AND start_time=? "
                    "ORDER BY disp_order DESC, id DESC LIMIT 1",
                    (chara_id, banner_start),
                )
            if not dress:
                dress = M.query_one(
                    "SELECT id, costume_type FROM dress_data WHERE id=? AND chara_id=?",
                    (card_id, chara_id),
                )
            if not dress and card_id % 100 == 2 and banner_start:
                dress = M.query_one(
                    "SELECT id, costume_type FROM dress_data "
                    "WHERE chara_id=? AND costume_type=0 AND id NOT LIKE '901%' "
                    "AND start_time<=? "
                    "ORDER BY start_time DESC, disp_order DESC, id DESC LIMIT 1",
                    (chara_id, banner_start),
                )
            alt_outfit = bool(dress and int(dress["costume_type"] or 0) != 1)
        odds = int(available["odds"] or 0)
        details.append({
            "card_id": card_id,
            "chara_id": chara_id,
            "name": name,
            "rarity": int(available["rarity"] or 0),
            "odds": odds,
            "rate": (odds / total_odds * 100.0) if total_odds else 0.0,
            "alt_outfit": alt_outfit,
        })
    return details


def _describe(gid: int, card_type: int, count: int, pickup_id=None, *,
              pickup_ids=None, gacha_type: int = 0, start_date: int = 0,
              end_date: int = 0, cost_type: int = 0, cost_single: int = 0,
              daily_pay_cost: int = 0, art_meta=None) -> dict:
    kind = "Support" if card_type == 2 else "Character"
    gacha_title = text(26, gid).strip()
    pool_id = gid
    if region_name() == "jp" and not count and M.has_column("gacha_data", "gacha_odds_id"):
        ref = M.query_one("SELECT gacha_odds_id FROM gacha_data WHERE id=?", (gid,))
        if ref and ref["gacha_odds_id"]:
            pool_id = ref["gacha_odds_id"]
            row = M.query_one("SELECT COUNT(*) AS n FROM gacha_available WHERE gacha_id=?", (pool_id,))
            count = int(row["n"] or 0) if row else 0

    if pickup_ids is None:
        if pickup_id:
            pickup_ids = [pickup_id]
        else:
            pickup_ids = [r["card_id"] for r in M.query(
                "SELECT card_id FROM gacha_available WHERE gacha_id=? AND is_pickup=1 "
                "ORDER BY rarity DESC, recommend_order DESC, card_id", (pool_id,))]

    art_meta = art_meta if isinstance(art_meta, dict) else {}
    effective_start = int(art_meta.get("start") or start_date or 0)
    featured = _featured_entries(pool_id, card_type, pickup_ids, art_meta, effective_start)
    featured_details = _featured_details(pool_id, card_type, pickup_ids, effective_start)
    featured_names = [item["name"] for item in featured]
    featured_labels = [
        f"{item['name']} (Alt. Outfit)" if item["alt_outfit"] else item["name"]
        for item in featured
    ]

    # Standard spotlight banners use only the highest-rarity featured
    # characters/cards. Guaranteed/ticket banners retain their localized title.
    if gacha_type in (3, 11, 12) and featured_labels:
        prefix = "Card" if card_type == 2 else "Scout"
        name = f"{prefix} - {', '.join(featured_labels)}"
    elif gacha_title:
        name = gacha_title
    elif featured_labels:
        prefix = "Card" if card_type == 2 else "Scout"
        name = f"{prefix} - {', '.join(featured_labels)}"
    else:
        name = ""

    banner_rows = M.query(
        "SELECT banner_id, banner_image_id, type, group_id FROM banner_data "
        "WHERE transition=? ORDER BY priority DESC, id", (gid,))
    main_image_id = next((int(r["banner_image_id"] or r["banner_id"])
                          for r in banner_rows if int(r["type"] or 0) == 1
                          and int(r["banner_image_id"] or r["banner_id"] or 0) > 0), 0)

    return {
        "id": gid,
        "kind": kind,
        "name": name,
        "gacha_title": gacha_title,
        "pickup_id": featured[0]["card_ids"][0] if featured else (int(pickup_ids[0]) if pickup_ids else 0),
        "pickup_ids": [card_id for item in featured for card_id in item["card_ids"]],
        "featured_names": featured_names,
        "featured_labels": featured_labels,
        "featured_details": featured_details,
        "featured_outfits": sorted({"alt" if item["alt_outfit"] else "basic" for item in featured})
                            if card_type == 1 else [],
        "featured_rarity": featured[0]["rarity"] if featured else 0,
        "cards": count,
        "gacha_type": int(gacha_type or 0),
        "cost_type": int(cost_type or 0),
        "cost_single": int(cost_single or 0),
        "daily_pay_cost": int(daily_pay_cost or 0),
        "currency_class": "paid_only" if int(cost_type or 0) == 92 else "free_carats" if int(cost_type or 0) == 90 else "other",
        "currency_label": "Paid carats only" if int(cost_type or 0) == 92 else "Free carats accepted" if int(cost_type or 0) == 90 else "Other / ticket",
        "start_date": int(art_meta.get("start") or start_date or 0),
        "end_date": int(art_meta.get("end") or end_date or 0),
        "banner_image_id": main_image_id or None,
        "banner_image_ids": [int(r["banner_image_id"] or r["banner_id"])
                              for r in banner_rows
                              if int(r["banner_image_id"] or r["banner_id"] or 0) > 0],
    }


@op("gacha.list")
def list_banners(viewer, args):
    cfg = _config_file()
    visible = cfg.get("visible_gacha_ids")
    if visible is not None:
        try:
            visible = sorted({int(x) for x in visible})
        except (TypeError, ValueError):
            raise OpError("visible_gacha_ids in client_config.json must be a list of banner IDs or null.")
    result = {"banners": _banner_catalog(), "visible_ids": visible}
    if region_name() == "jp":
        # Read through the very same configuration loader as Scout.
        result["runtime_visible_ids"] = server_config.get("visible_gacha_ids")
        result["effective_catalogue_ids"] = sorted(gacha_handler._visible_gacha_ids() or ())
    return result


@op("gacha.set_visible")
def set_visible(viewer, args):
    visible = args.get("visible_ids")
    if visible is not None:
        if not isinstance(visible, list):
            raise OpError("visible_ids must be a list or null.")
        try:
            visible = sorted({int(x) for x in visible})
        except (TypeError, ValueError) as ex:
            raise OpError("Every banner ID must be an integer.") from ex
        known = {b["id"] for b in _banner_catalog() if b.get("selectable", True)}
        unknown = sorted(set(visible) - known)
        if unknown:
            raise OpError("Unknown banner IDs: " + ", ".join(map(str, unknown)))

    cfg = _config_file()
    if visible is None:
        cfg.pop("visible_gacha_ids", None)
    else:
        cfg["visible_gacha_ids"] = visible

    if region_name() == "jp" and "resource_version" in cfg and (
            not isinstance(cfg["resource_version"], str) or not cfg["resource_version"].strip()):
        raise OpError("JP client_config.json has invalid resource_version; Scout would ignore this configuration.")
    path = server_config.CONFIG_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix="client_config.", suffix=".tmp", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, path)
    finally:
        try:
            if os.path.exists(temp_path):
                os.unlink(temp_path)
        except OSError:
            pass

    # Make the hot-reload deterministic even on filesystems with coarse mtime.
    server_config._cache["mtime"] = None
    loaded = server_config.load()
    if region_name() == "jp" and loaded.get("visible_gacha_ids") != visible:
        raise OpError("JP visibility was written but runtime configuration did not reload; inspect server log.")
    return {"visible_ids": visible, "count": None if visible is None else len(visible)}
