"""Opt-in JP inventory metadata diagnostic, not a portrait fix.

Inspect selected card records before JP schema completion and in the final
response. Never log credentials, request headers, account IDs or full saves.
No state or client files are modified.
"""
from __future__ import annotations

import json
import logging
import os
import re

from .. import config, master_data, region

log = logging.getLogger("uma-server")
_ENV = "UMA_JP_CARD_DIAGNOSTICS"
_LIMIT = 12
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\Z")
_VERSION = re.compile(r"[0-9]{1,16}(?::[A-Za-z0-9_-]{1,64})?\Z")
_ENDPOINTS = {"load/index", "card/get_release_card_array"}
_CARD_FIELDS = ("card_id", "rarity", "talent_level", "create_time")
_CHARA_FIELDS = ("chara_id", "dress_id", "mini_dress_id", "dress_color_id",
                 "mini_dress_color_id", "create_time")


def _int(value):
    return value if type(value) is int and 0 <= value < 2**31 else None


def _safe(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _rows(value):
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _fields(row, keys):
    return {key: (_safe(row[key], _DATE) if key == "create_time" else _int(row[key]))
            for key in keys if key in row}


def _selected(spec, cards):
    if spec == "recent":
        # A convenience sample for unknown IDs; explicit IDs are best for
        # comparing the same owned and locked cards across both stages.
        ordered = sorted(cards, key=lambda row: _safe(row.get("create_time"), _DATE) or "")
        return list(dict.fromkeys(_int(r.get("card_id")) for r in ordered[:2] + ordered[-8:]
                                  if _int(r.get("card_id"))))[:_LIMIT]
    parts = spec.split(",")
    if len(parts) > _LIMIT or any(not re.fullmatch(r"[0-9]{1,9}", p.strip()) for p in parts):
        return []
    return list(dict.fromkeys(int(p.strip()) for p in parts if int(p.strip()) > 0))


def _catalogue(card_id):
    card = master_data.query_one(
        "SELECT id, chara_id, default_rarity FROM card_data WHERE id=?", (card_id,))
    if card is None:
        return None, []
    rarity = master_data.query(
        "SELECT rarity, get_dress_id_1, get_dress_id_2 FROM card_rarity_data "
        "WHERE card_id=? ORDER BY rarity", (card_id,))
    return {k: _int(card[k]) for k in ("id", "chara_id", "default_rarity")}, [
        {k: _int(row[k]) for k in ("rarity", "get_dress_id_1", "get_dress_id_2")}
        for row in rarity
    ]


def summarize(response, spec, endpoint):
    """Selected rows from the response plus read-only active-master evidence."""
    header = response.get("data_headers")
    if not isinstance(header, dict) or header.get("result_code") != 1:
        return {"result_code": _int(header.get("result_code")) if isinstance(header, dict) else None}
    data = response.get("data")
    if not isinstance(data, dict):
        return {"result_code": 1, "data_available": False}
    cards = _rows(data.get("card_list"))
    charas = _rows(data.get("chara_list"))
    dresses = _rows(data.get("card_dress_array"))
    cloths = _rows(data.get("cloth_list"))
    owned_cloth = {_int(r.get("cloth_id")) for r in cloths}
    release = data.get("release_card_array")
    released = set(x for x in release if _int(x) is not None) if isinstance(release, list) else None
    ids = _selected(spec, cards)
    result = {"result_code": 1, "selected_card_ids": ids,
              "counts": {key: len(data[key]) if isinstance(data.get(key), list) else None
                         for key in ("card_list", "chara_list", "cloth_list",
                                     "card_dress_array", "release_card_array")},
              "cards": []}
    if endpoint == "load/index":
        result["res_version"] = _safe(data.get("res_version"), _VERSION)
        result["configured_version"] = _safe(config.get("resource_version"), _VERSION)
    for cid in ids:
        record = {"card_id": cid, "released": cid in released if released is not None else None}
        result["cards"].append(record)
        if endpoint != "load/index":
            continue
        matching = [r for r in cards if _int(r.get("card_id")) == cid]
        record["owned_rows"] = [{**_fields(r, _CARD_FIELDS),
                                 "skill_count": len(r["skill_data_array"])
                                 if isinstance(r.get("skill_data_array"), list) else None}
                                for r in matching]
        record["card_dress_rows"] = [_fields(r, ("card_id", "cloth_id"))
                                     for r in dresses if _int(r.get("card_id")) == cid]
        try:
            meta, rarity = _catalogue(cid)
        except Exception:
            record["master_available"] = False
            continue
        record["master_available"] = True
        record["master_card"] = meta
        record["master_rarities"] = rarity
        if meta is None:
            continue
        chara_id = meta["chara_id"]
        record["chara_rows"] = [_fields(r, _CHARA_FIELDS) for r in charas
                                if chara_id is not None and _int(r.get("chara_id")) == chara_id]
        if matching and isinstance(data.get("cloth_list"), list):
            stars = _int(matching[0].get("rarity"))
            if stars is not None:
                # The shared gacha path treats dress IDs >= 1000 in the
                # rarity rows as card-specific grants. This is diagnostic
                # evidence only, not a decision to grant missing items.
                expected = {r[k] for r in rarity if r["rarity"] is not None and r["rarity"] <= stars
                            for k in ("get_dress_id_1", "get_dress_id_2")
                            if r[k] is not None and r[k] >= 1000}
                record["rarity_dress_ids_not_in_cloth_list"] = sorted(expected - owned_cloth)
    return result


def observe(stage, endpoint, response):
    if region.CURRENT_REGION.get() != "jp" or endpoint not in _ENDPOINTS:
        return
    spec = os.environ.get(_ENV, "").strip()
    if not spec:
        return
    if spec != "recent" and not _selected(spec, []):
        return
    try:
        log.info("[JP CARD META] stage=%s endpoint=%s %s", stage, endpoint,
                 json.dumps(summarize(response, spec, endpoint), separators=(",", ":")))
    except Exception:
        log.warning("[JP CARD META] diagnostic unavailable")
