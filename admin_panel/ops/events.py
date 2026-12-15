"""Server-wide event selection controls (per region client_config.json)."""
from __future__ import annotations

import json
import os
import tempfile

from app import config as server_config, master_data as M
from . import op
from .common import OpError


def _cfg():
    try:
        with open(server_config.CONFIG_PATH, encoding="utf-8") as f:
            value = json.load(f)
        return value if isinstance(value, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise OpError(f"Cannot read {server_config.CONFIG_PATH}: {exc}") from exc


def _rows(table, idcol, extra=""):
    if not M.has_table(table):
        return []
    return [dict(row) for row in M.query(f"SELECT * FROM {table} {extra}")]


def _catalog():
    walking_counts = {}
    if M.has_table("campaign_walking_chara"):
        walking_counts = {int(r["campaign_id"]): int(r["n"]) for r in M.query(
            "SELECT campaign_id, COUNT(*) AS n FROM campaign_walking_chara GROUP BY campaign_id")}
    return {
        "legend": [
            {"id": int(r["id"]),
             "label": f"Legend Race #{r['id']} · Boss NPC {r['legend_race_boss_npc_id']}",
             "start": int(r["start_date"] or 0), "end": int(r["end_date"] or 0)}
            for r in _rows("legend_race", "id", "ORDER BY start_date,id")
        ],
        "story": [
            {"id": int(r["story_event_id"]),
             "label": f"Prize Derby / Story Event #{r['story_event_id']} (announce {r['announce_id']})",
             "start": int(r["start_date"] or 0), "end": int(r["end_date"] or 0)}
            for r in _rows("story_event_data", "story_event_id", "ORDER BY start_date,story_event_id")
        ],
        "transfer": [
            {"id": int(r["transfer_event_id"]),
             "label": f"Transfer Event #{r['transfer_event_id']} · logo {r['logo_id']}",
             "start": int(r["start_date"] or 0), "end": int(r["end_date"] or 0)}
            for r in _rows("transfer_event_data", "transfer_event_id", "ORDER BY start_date,transfer_event_id")
        ],
        "limited": [
            {"id": int(r["id"]),
             "label": f"Limited Shop campaign #{r['id']} · {r['item_lineup_value']} slots",
             "start": int(r["start_date"] or 0), "end": int(r["end_date"] or 0)}
            for r in _rows("limited_exchange", "id", "ORDER BY start_date,id")
        ],
        "outing": [
            {"id": int(r["campaign_id"]),
             "label": f"Let's Go! Uma Outing · Campaign #{r['campaign_id']} · {walking_counts.get(int(r['campaign_id']), 0)} characters",
             "start": int(r["start_time"] or 0), "end": int(r["end_time"] or 0)}
            for r in _rows("campaign_walking_data", "id",
                "JOIN campaign_data c ON c.campaign_id=campaign_walking_data.campaign_id ORDER BY c.start_time,campaign_walking_data.campaign_id")
        ],
    }


def _event_snapshot(cfg):
    legend = cfg.get("legend_race_ids")
    if legend is None and cfg.get("legend_race_id") is not None:
        legend = [cfg["legend_race_id"]]
    return {
        "selected": {
            "legend": legend,
            "story": cfg.get("story_event_id"),
            "transfer": cfg.get("transfer_event_id"),
            "limited": cfg.get("limited_exchange_id"),
            "outing": cfg.get("campaign_walking_id"),
        },
        "force": {
            "legend": bool(cfg.get("legend_race_force", False)),
            "story": bool(cfg.get("story_event_force", False)),
            "transfer": bool(cfg.get("transfer_event_force", False)),
            "limited": bool(cfg.get("limited_exchange_force", False)),
            "outing": bool(cfg.get("campaign_walking_force", False)),
        },
    }


@op("events.list")
def list_events(viewer, args):
    cfg = _cfg()
    return {"catalog": _catalog(), **_event_snapshot(cfg)}


@op("events.save")
def save_events(viewer, args):
    path = server_config.CONFIG_PATH
    region_name = getattr(getattr(server_config, "region", None), "PROCESS_REGION", "unknown")
    print(f"[EVENTS] SAVE_REQUEST_RECEIVED region={region_name} path={path}")
    print("[EVENTS] REQUEST " + json.dumps(
        {"selected": args.get("selected"), "force": args.get("force")},
        ensure_ascii=False, sort_keys=True,
    ))

    try:
        catalog = _catalog()
        selected = args.get("selected") or {}
        force = args.get("force") or {}
        clean = {}

        for key, multi in [
            ("legend", True), ("story", False), ("transfer", False), ("limited", False), ("outing", False)
        ]:
            raw = selected.get(key)
            known = {item["id"] for item in catalog[key]}
            if multi:
                if raw is None:
                    clean[key] = None
                    continue
                if not isinstance(raw, list):
                    raise OpError("Legend Race selection must be a list of IDs.")
                try:
                    values = sorted({int(item) for item in raw})
                except (TypeError, ValueError):
                    raise OpError("Legend Race IDs must be integers.") from None
                invalid = set(values) - known
                if invalid:
                    raise OpError("Unknown Legend Race IDs: " +
                                  ", ".join(map(str, sorted(invalid))))
                clean[key] = values
            else:
                if raw in (None, ""):
                    clean[key] = None
                    continue
                try:
                    value = int(raw)
                except (TypeError, ValueError):
                    raise OpError(f"{key} event ID must be an integer.") from None
                if value not in known:
                    raise OpError(f"Unknown {key} event ID: {value}")
                clean[key] = value

        previous_cfg = _cfg()
        previous = _event_snapshot(previous_cfg)
        cfg = dict(previous_cfg)

        if clean["legend"] is None:
            cfg.pop("legend_race_ids", None)
            cfg.pop("legend_race_id", None)
        else:
            cfg["legend_race_ids"] = clean["legend"]
            cfg.pop("legend_race_id", None)

        for key, config_key in [
            ("story", "story_event_id"),
            ("transfer", "transfer_event_id"),
            ("limited", "limited_exchange_id"),
            ("outing", "campaign_walking_id"),
        ]:
            if clean[key] is None:
                cfg.pop(config_key, None)
            else:
                cfg[config_key] = clean[key]

        for key, config_key in [
            ("legend", "legend_race_force"),
            ("story", "story_event_force"),
            ("transfer", "transfer_event_force"),
            ("limited", "limited_exchange_force"),
            ("outing", "campaign_walking_force"),
        ]:
            cfg[config_key] = bool(force.get(key, False)) and clean[key] not in (None, [])

        requested = {
            "selected": clean,
            "force": {key: bool(force.get(key, False)) for key in clean},
        }
        print("[EVENTS] PREVIOUS " + json.dumps(previous, ensure_ascii=False, sort_keys=True))
        print("[EVENTS] VALIDATED " + json.dumps(requested, ensure_ascii=False, sort_keys=True))

        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            prefix="client_config.", suffix=".tmp", dir=os.path.dirname(path)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(cfg, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

        server_config._cache["mtime"] = None
        effective_cfg = server_config.load()
        effective = _event_snapshot(effective_cfg)
        print("[EVENTS] CONFIG_WRITE_OK")
        print("[EVENTS] CONFIG_RELOAD_OK " +
              json.dumps(effective, ensure_ascii=False, sort_keys=True))
        return {"selected": clean, "force": requested["force"],
                "config_path": path, "reloaded": True}
    except Exception as exc:
        print(f"[EVENTS] SAVE_FAILED type={type(exc).__name__} error={exc}")
        raise


