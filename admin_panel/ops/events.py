"""Server-wide event selection controls (per region client_config.json)."""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timedelta, timezone

from app import config as server_config, master_data as M, special_events as S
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
    return [dict(row) for row in M.get_connection().execute(f"SELECT * FROM {table} {extra}")]


def _special_catalog():
    conn = M.get_connection()
    anniv_titles, login_titles = {}, {}
    if M.has_table("text_data"):
        for r in conn.execute('SELECT category,"index",text FROM text_data WHERE category IN (40,70)'):
            (anniv_titles if r["category"] == 40 else login_titles)[int(r["index"])] = str(r["text"] or "")
    anniversaries = []
    for r in S.anniversary_rows(conn):
        count = conn.execute("SELECT COUNT(*) FROM item_exchange WHERE item_exchange_top_id=?", (r["id"],)).fetchone()[0]
        anniversaries.append({"id": r["id"], "label": anniv_titles.get(r["id"]) or f"Anniversary Shop #{r['id']}",
                              "start": r["start_date"], "end": r["end_date"], "description": f"{count} productos"})
    login = []
    for ident, rows in S.login_groups(S.login_rows(conn)).items():
        starts = [S.parse_date(r["start_date"]) for r in rows]
        ends = [S.parse_date(r["end_date"]) for r in rows]
        if any(v is None for v in starts + ends):
            continue
        login.append({"id": ident, "label": login_titles.get(ident) or f"Login Bonus #{ident}",
                      "start": min(starts), "end": max(ends), "type": rows[0]["type"],
                      "days": sum(int(r.get("count_num") or 0) for r in rows),
                      "steps": len(rows)})
    login.sort(key=lambda r: (r["start"], r["id"]), reverse=True)
    return {"anniversary": anniversaries, "login": login}


def _special_settings(raw, previous_cfg, catalog):
    """Validate all controls before touching disk. An old UI can omit them."""
    old = S.policy(previous_cfg)
    if raw is None:
        return old
    if not isinstance(raw, dict):
        raise OpError("Invalid special events settings.")
    p = dict(old)
    from app.patch import _servertime
    for key, family in (("anniversary_id", "anniversary"), ("login_id", "login")):
        v = raw.get(key, old[key])
        if v in ("", None):
            v = None
        else:
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise OpError(f"Invalid {family} event ID.") from None
            if v not in {r["id"] for r in catalog[family]}:
                raise OpError(f"Unknown {family} event ID: {v}")
        anchor = family + "_start"
        if v is None:
            p[anchor] = None
        elif v != old[key] or old[anchor] is None:
            p[anchor] = int(_servertime())
        p[key] = v
    disabled = raw.get("login_disabled_types", old["login_disabled_types"])
    if not isinstance(disabled, list):
        raise OpError("Login disabled types must be a list.")
    try:
        disabled = {int(x) for x in disabled}
    except (TypeError, ValueError):
        raise OpError("Login bonus types must be integers.") from None
    if not disabled <= set(S.LOGIN_TYPES):
        raise OpError("Unknown Login Bonus type.")
    p["login_disabled_types"] = sorted(disabled)
    disabled_shop = raw.get("anniversary_disabled", old["anniversary_disabled"])
    if not isinstance(disabled_shop, bool):
        raise OpError("Anniversary disabled must be a boolean.")
    p["anniversary_disabled"] = disabled_shop
    return p


def _catalog():
    walking_counts = {}
    story_titles = {}
    if M.has_table("text_data"):
        # Category 189 is the verified Story Event title catalogue, keyed by story_event_id.
        story_titles = {int(r["index"]): str(r["text"]).strip()
                        for r in M.query('SELECT "index", text FROM text_data WHERE category=189')
                        if r["text"] and str(r["text"]).strip()}
    if M.has_table("campaign_walking_chara"):
        walking_counts = {int(r["campaign_id"]): int(r["n"]) for r in M.query(
            "SELECT campaign_id, COUNT(*) AS n FROM campaign_walking_chara GROUP BY campaign_id")}
    campaign_titles = {}
    campaign_descriptions = {}
    if M.has_table("text_data"):
        campaign_titles = {int(r["index"]): str(r["text"] or "").strip()
                           for r in M.query('SELECT "index", text FROM text_data WHERE category=187')}
        campaign_descriptions = {int(r["index"]): str(r["text"] or "").strip()
                                 for r in M.query('SELECT "index", text FROM text_data WHERE category=188')}
    # The five controls below deliberately represent the latest matching
    # historical campaign window for each effect. Some effects (Bond Points)
    # are split into multiple campaign_data rows and are enabled together.
    campaign_rows = _rows("campaign_data", "campaign_id",
        "ORDER BY start_time DESC,campaign_id DESC")
    candidates = []
    for r in campaign_rows:
        cid = int(r["campaign_id"])
        title = campaign_titles.get(cid, "")
        description = campaign_descriptions.get(cid, "")
        candidates.append({
            "id": cid, "label": title, "description": description,
            "start": int(r["start_time"] or 0), "end": int(r["end_time"] or 0),
            "effect_type": int(r["effect_type_1"] or 0),
            "effect_value": int(r["effect_value_1"] or 0),
            "target_type": int(r["target_type"] or 0),
            "target_id": int(r["target_id"] or 0),
        })

    # Resolve each family to a single global row where possible; otherwise
    # one latest row per scenario. Never overlap global and specific rows.
    def global_rows(rows):
        result = []
        for target in sorted({r["target_type"] for r in rows}):
            subset = [r for r in rows if r["target_type"] == target]
            global_row = next((r for r in subset if r["target_id"] == 0), None)
            if global_row:
                result.append(global_row)
            else:
                result.extend(next(r for r in subset if r["target_id"] == scenario)
                              for scenario in sorted({r["target_id"] for r in subset}))
        return [r["id"] for r in result]

    specs = [
        (1, 1, (1,), None, "Increased Career Rewards", "increased_rewards.png", "Calendar only; eligible reward types unverified"),
        (2, 2, (2,), None, "Bonus Daily Race Tickets", "increased_daily_tickets.png", ""),
        (3, 3, (1,), (1000,1002), "Golshi Mode", None, "Partial: rival stats from master; mode progress/rewards unverified"),
        (1003, 3, (1,), (1001,1003), "Showtime Mode", None, "Partial: rival stats from master; mode progress/rewards unverified"),
        (4, 4, (1,), None, "TP Cost Halved", "halved_tp.png", ""),
        (5, 5, (1,), None, "Increased Borrows", None, "Client cap only; guest rental not implemented"),
        (7, 7, (1,), None, "Hot Spring Raffle Luck", None, "Estimated configurable ticket probability"),
        (9, 9, (1,), None, "Race Reward Star Pieces", None, "Daily race rewards; result popup unverified"),
        (11,11,(1,7),None,"Increased Bond Points","increased_bond.png",""),
        (12,12,(1,),None,"Increased Free Retries",None,""),
        (13,13,(1,),None,"Guest Legacy Halved Borrow Cost","borrows_off.png","Calendar only; guest rental not implemented"),
    ]
    misc = []
    race_options = []
    for key, effect, targets, values, label, art, status in specs:
        rows = [r for r in candidates if r["effect_type"] == effect and r["target_type"] in targets
                and (values is None or r["effect_value"] in values)]
        if not rows:
            continue
        card = {"id":key,"label":label,"image":art,"status":status,
                "description":"All compatible scenarios" if effect not in (2,9,11) else "",
                "legacy_ids":[r["id"] for r in rows],"campaign_ids":global_rows(rows)}
        if effect == 3:
            card["exclusive_group"] = "difficulty"
        if effect == 1:
            card["options"] = [{"id":v//100,"campaign_ids":global_rows([r for r in rows if r["effect_value"]==v]),
                                "legacy_ids":[r["id"] for r in rows if r["effect_value"]==v]}
                               for v in (200,300) if any(r["effect_value"]==v for r in rows)]
            card["campaign_ids"] = card["options"][0]["campaign_ids"] if card["options"] else []
        if effect == 9:
            # Race program is the stable selector ID. Historical rows for
            # the same race are aliases, never simultaneously activated.
            if M.has_table("campaign_single_race_add_data") and M.has_table("single_mode_program"):
                mapping = {}
                for r in M.query('SELECT a.race_additional_id,a.race_program_id,t.text FROM campaign_single_race_add_data a '
                                 'JOIN single_mode_program p ON p.id=a.race_program_id '
                                 'LEFT JOIN text_data t ON t.category=28 AND t."index"=p.race_instance_id'):
                    mapping.setdefault(r["race_additional_id"],[]).append(r)
                by_program = {}
                for r in rows:
                    for m in mapping.get(r["effect_value"],[]):
                        pid=int(m["race_program_id"])
                        opt=by_program.setdefault(pid,{"id":pid,"label":m["text"] or f"Race #{pid}",
                                                      "campaign_ids":[r["id"]],"legacy_ids":[]})
                        if r["id"] not in opt["legacy_ids"]:
                            opt["legacy_ids"].append(r["id"])
                race_options=sorted(by_program.values(),key=lambda x:(x["label"].casefold(),x["id"]))
            card["campaign_ids"]=[]
            card["options"]=race_options
            card["historical_count"]=len(rows)
        misc.append(card)
    return {
        **_special_catalog(),
        "story": [
            {"id": int(r["story_event_id"]),
             "label": story_titles.get(int(r["story_event_id"])) or f"Story Event #{r['story_event_id']}",
             "start": int(r["start_date"] or 0), "end": int(r["end_date"] or 0), "image": "storyevent"}
            for r in _rows("story_event_data", "story_event_id", "ORDER BY start_date,story_event_id")
        ],
        "transfer": [
            {"id": int(r["transfer_event_id"]),
             "label": f"Transfer Event #{r['transfer_event_id']}",
             "start": int(r["start_date"] or 0), "end": int(r["end_date"] or 0), "image": "transfer"}
            for r in _rows("transfer_event_data", "transfer_event_id", "ORDER BY start_date,transfer_event_id")
        ],
        "limited": [
            {"id": int(r["id"]),
             "label": f"Limited Shop campaign #{r['id']} · {r['item_lineup_value']} slots",
             "start": int(r["start_date"] or 0), "end": int(r["end_date"] or 0), "image": "limitedshop"}
            for r in _rows("limited_exchange", "id", "ORDER BY start_date,id")
        ],
        "outing": [
            {"id": int(r["campaign_id"]),
             "label": f"Let's Go! Uma Outing · Campaign #{r['campaign_id']} · {walking_counts.get(int(r['campaign_id']), 0)} characters",
             "start": int(r["start_time"] or 0), "end": int(r["end_time"] or 0), "image": "outing"}
            for r in _rows("campaign_walking_data", "id",
                "JOIN campaign_data c ON c.campaign_id=campaign_walking_data.campaign_id ORDER BY c.start_time,campaign_walking_data.campaign_id")
        ],
        "misc": misc,
    }


def _int_set(values):
    out=set()
    if not isinstance(values,(list,tuple,set)):
        return out
    for v in values:
        try: out.add(int(v))
        except (ValueError,TypeError): continue
    return out


def _misc_from_ids(cards, ids):
    selected=[]
    options={"reward_multiplier":2,"race_ids":[]}
    for card in cards:
        if not ids.intersection(card["legacy_ids"]):
            continue
        selected.append(card["id"])
        if card["id"]==1:
            matches=[o["id"] for o in card.get("options",[]) if ids.intersection(o["legacy_ids"])]
            if matches: options["reward_multiplier"]=max(matches)
        if card["id"]==9:
            options["race_ids"]=[o["id"] for o in card.get("options",[]) if ids.intersection(o["legacy_ids"])]
    # Historic configurations may contain both; prefer Golshi deterministically.
    if 3 in selected and 1003 in selected:
        selected.remove(1003)
    return sorted(selected),options


def _resolve_misc(cards, raw, supplied):
    known={c["id"]:c for c in cards}
    try: keys={int(x) for x in raw}
    except (TypeError,ValueError): raise OpError("Miscellaneous event keys must be integers.") from None
    legacy={k-100000 for k in keys if k>=100000}
    allowed_legacy={i for c in cards for i in c["legacy_ids"]}
    if legacy-allowed_legacy or (keys-{100000+i for i in legacy})-set(known):
        raise OpError("Unknown miscellaneous event key.")
    migrated, defaults=_misc_from_ids(cards,legacy)
    selected=sorted((keys & set(known)) | set(migrated))
    if 3 in selected and 1003 in selected:
        raise OpError("Select only one Golshi/Showtime mode.")
    if supplied is not None and not isinstance(supplied,dict):
        raise OpError("Miscellaneous options must be an object.")
    options={**defaults,**(supplied or {})}
    try:
        multiplier=int(options["reward_multiplier"])
        race_ids=sorted({int(x) for x in options["race_ids"]})
    except (TypeError,ValueError):
        raise OpError("Invalid reward multiplier or race selection.") from None
    if not isinstance(options["race_ids"],list):
        raise OpError("Race selection must be a list.")
    reward_opts={o["id"]:o for o in known.get(1,{}).get("options",[])}
    race_opts={o["id"]:o for o in known.get(9,{}).get("options",[])}
    if 1 in selected and multiplier not in reward_opts:
        raise OpError("Reward multiplier unavailable in this master.")
    if set(race_ids)-set(race_opts):
        raise OpError("Unknown Star Piece race.")
    if 9 in selected and not race_ids:
        raise OpError("Select at least one Star Piece race.")
    ids=set()
    for key in selected:
        if key==1: ids.update(reward_opts[multiplier]["campaign_ids"])
        elif key==9:
            for race in race_ids: ids.update(race_opts[race]["campaign_ids"])
        else: ids.update(known[key]["campaign_ids"])
    return selected,{"reward_multiplier":multiplier,"race_ids":race_ids},sorted(ids)


def _event_snapshot(cfg, catalog=None):
    catalog = catalog or _catalog()
    stored_campaign_ids = _int_set(cfg.get("misc_campaign_ids", []))
    selected_misc, options = _misc_from_ids(catalog["misc"], stored_campaign_ids)
    saved_options = cfg.get("misc_campaign_options")
    if isinstance(saved_options, dict):
        if 1 not in selected_misc:
            options["reward_multiplier"] = saved_options.get("reward_multiplier", options["reward_multiplier"])
        if 9 not in selected_misc:
            options["race_ids"] = saved_options.get("race_ids", options["race_ids"])
    # A regional master update can remove a historical row or race.
    # Sanitize persisted preferences against the current catalogue.
    reward_values={o["id"] for c in catalog["misc"] if c["id"]==1 for o in c.get("options",[])}
    race_values={o["id"] for c in catalog["misc"] if c["id"]==9 for o in c.get("options",[])}
    try: multiplier=int(options["reward_multiplier"])
    except (TypeError,ValueError): multiplier=2
    options["reward_multiplier"]=multiplier if multiplier in reward_values else min(reward_values or {2})
    options["race_ids"]=sorted(_int_set(options["race_ids"]) & race_values)
    if 9 in selected_misc and not options["race_ids"]:
        selected_misc.remove(9)
    manual = bool(cfg.get("misc_campaign_manual", bool(stored_campaign_ids and cfg.get("misc_campaign_force"))))
    return {
        "overwrite_all": bool(cfg.get("event_overwrite_all", False)),
        "misc_manual": manual,
        "misc_options": options,
        "special": S.policy(cfg),
        "selected": {
            "story": cfg.get("story_event_id"),
            "transfer": cfg.get("transfer_event_id"),
            "limited": cfg.get("limited_exchange_id"),
            "outing": cfg.get("campaign_walking_id"),
            "misc": selected_misc,
        },
        "force": {
            "story": bool(cfg.get("story_event_force", False)),
            "transfer": bool(cfg.get("transfer_event_force", False)),
            "limited": bool(cfg.get("limited_exchange_force", False)),
            "outing": bool(cfg.get("campaign_walking_force", False)),
            "misc": bool(cfg.get("misc_campaign_force", False)),
        },
    }


@op("events.list")
def list_events(viewer, args):
    cfg = _cfg()
    catalog = _catalog()
    return {"catalog": catalog, **_event_snapshot(cfg, catalog)}


@op("events.save")
def save_events(viewer, args):
    path = server_config.CONFIG_PATH
    try:
        catalog = _catalog()
        selected = args.get("selected") or {}
        force = args.get("force") or {}
        clean = {}

        for key in ("story", "transfer", "limited", "outing"):
            raw = selected.get(key)
            known = {item["id"] for item in catalog[key]}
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

        raw_misc = selected.get("misc", []) or []
        if not isinstance(raw_misc, list):
            raise OpError("Miscellaneous campaign selection must be a list of IDs.")
        clean["misc"], misc_options, misc_campaign_ids = _resolve_misc(
            catalog["misc"], raw_misc, args.get("misc_options"))
        misc_manual = bool(args.get("misc_manual", bool(clean["misc"])))
        # Explicit grouped selections are always manual and forced.
        if clean["misc"]:
            misc_manual = True

        previous_cfg = _cfg()
        previous_config_bytes = None
        try:
            with open(path, "rb") as original:
                previous_config_bytes = original.read()
        except FileNotFoundError:
            pass
        cfg = dict(previous_cfg)
        cfg["special_events"] = _special_settings(args.get("special"), previous_cfg, catalog)
        cfg["event_overwrite_all"] = bool(args.get("overwrite_all", previous_cfg.get("event_overwrite_all", False)))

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
            ("story", "story_event_force"),
            ("transfer", "transfer_event_force"),
            ("limited", "limited_exchange_force"),
            ("outing", "campaign_walking_force"),
        ]:
            cfg[config_key] = bool(force.get(key, False)) and clean[key] not in (None, [])
        if misc_campaign_ids:
            cfg["misc_campaign_ids"] = misc_campaign_ids
        else:
            cfg.pop("misc_campaign_ids", None)
        cfg["misc_campaign_force"] = bool(misc_campaign_ids)
        cfg["misc_campaign_manual"] = misc_manual
        cfg["misc_campaign_options"] = misc_options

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

        # Publish the same selection into the Hachimi private-master pack. The
        # stock Steam master is opened read-only by the server; publish() makes
        # an immutable copy and applies the selected event windows there.
        from app import custom_support as C, master_data as M
        kinds = {"story": "story", "transfer": "transfer",
                 "limited": "limited", "outing": "outing"}
        previous_overrides = C._event_window_overrides()
        managed = set(kinds.values()) | {"campaign"}
        overrides = [x for x in previous_overrides if x.get("kind") not in managed]
        for key, kind in kinds.items():
            event_id = clean.get(key)
            if event_id is None:
                continue
            if key == "story":
                row = M.get_connection().execute("SELECT start_date,end_date FROM story_event_data WHERE story_event_id=?", (event_id,)).fetchone()
            elif key == "transfer":
                row = M.get_connection().execute("SELECT start_date,end_date FROM transfer_event_data WHERE transfer_event_id=?", (event_id,)).fetchone()
            elif key == "limited":
                row = M.get_connection().execute("SELECT start_date,end_date FROM limited_exchange WHERE id=?", (event_id,)).fetchone()
            else:
                row = M.get_connection().execute("SELECT start_time AS start_date,end_time AS end_date FROM campaign_data WHERE campaign_id=?", (event_id,)).fetchone()
            if row is None:
                raise OpError(f"Selected {key} event {event_id} disappeared from master.mdb.")
            start_epoch, end_epoch = int(row["start_date"]), int(row["end_date"])
            if bool(force.get(key, False)):
                # The client gates event screens against its own servertime.
                # When Force is enabled, move the private-master window to that
                # same day while preserving the original event duration.
                from app.patch import _servertime
                start_day = datetime.fromtimestamp(_servertime(), timezone.utc).date()
                duration_days = max(1, (max(1, end_epoch - start_epoch) + 86399) // 86400)
                start = start_day.isoformat()
                end = (start_day + timedelta(days=duration_days - 1)).isoformat()
            else:
                start = datetime.fromtimestamp(start_epoch, timezone.utc).date().isoformat()
                end = datetime.fromtimestamp(end_epoch, timezone.utc).date().isoformat()
            overrides.append({"kind": kind, "id": int(event_id),
                              "start_date": start, "end_date": end})

        campaign_rows_by_id = {
            int(r["campaign_id"]): r
            for r in _rows("campaign_data", "campaign_id")
        }
        for event_id in misc_campaign_ids:
            if event_id not in campaign_rows_by_id:
                raise OpError(f"Selected campaign {event_id} disappeared from master.mdb.")
            # Long-lived explicit switches, not historical windows. Dates
            # remain within signed 32-bit Unix time for older clients.
            from app.patch import _servertime
            start_day = datetime.fromtimestamp(_servertime(), timezone.utc).date()
            end_day = max(start_day + timedelta(days=1), datetime(2037,12,31).date())
            overrides.append({"kind":"campaign", "id":event_id,
                              "start_date":start_day.isoformat(), "end_date":end_day.isoformat()})

        try:
            C.set_event_window_overrides(overrides)
            private_master = C.publish(allow_empty=True)
            manifest = C.manifest()
            if not private_master.get("skipped") and (not manifest or manifest.get("digest") != private_master.get("digest")):
                raise OpError("Private master publication did not activate the expected revision.")
        except Exception:
            # Do not leave a half-saved event schedule if the private master
            # could not be built or activated.
            C.set_event_window_overrides(previous_overrides)
            if previous_config_bytes is None:
                try:
                    os.unlink(path)
                except FileNotFoundError:
                    pass
            else:
                with open(path, "wb") as original:
                    original.write(previous_config_bytes)
            server_config._cache["mtime"] = None
            raise
        return {"selected": clean, "force": effective["force"], "overwrite_all": effective["overwrite_all"],
                "special": effective["special"], "misc_options":effective["misc_options"], "misc_manual":effective["misc_manual"], "config_path": path, "reloaded": True,
                "private_master": {"published": not private_master.get("skipped", False), "digest": private_master.get("digest"),
                                  "event_windows": len(private_master.get("event_window_overrides") or [])}}
    except Exception:
        raise


