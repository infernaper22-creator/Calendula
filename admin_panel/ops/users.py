"""Users: every viewer with a save in this region, their details, and the
account-level actions (profile, password, delete, copy)."""

from __future__ import annotations

import json
import sqlite3
import time

from app import accounts, player_profiles, profile_sessions
from app import paid_features as PF
from app import region
from app import state as state_store

from .. import history
from . import op
from .catalog import rank_label
from .common import DEFAULT_VIEWERS, OpError, card_name, load, region_name, save


def _q(sql, params=()):
    return history._state_db().execute(sql, params).fetchall()


def _per_key(key: str, expr: str) -> dict:
    return {r[0]: r[1] for r in _q(f"SELECT viewer_id, {expr} FROM viewer_state_kv WHERE key=?", (key,))}


def _account_rows() -> dict:
    path = region.data_dir() / "accounts.sqlite3"
    if not path.exists():
        return {}
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute("SELECT viewer_id, created_at, last_seen, transition_password IS NOT NULL,"
                            " pending_deletion_at, udid FROM accounts").fetchall()
    finally:
        conn.close()
    return {r[0]: {"created_at": r[1], "last_seen": r[2], "has_password": bool(r[3]),
                   "pending_deletion_at": r[4], "udid": r[5]} for r in rows}


@op("users.list")
def users_list(viewer, args):
    # Complete old auxiliary rows and convert every stored injection exactly
    # once, before listing (including friends not yet opened in the client).
    for vid in state_store.all_viewer_ids():
        if player_profiles.valid_id(vid):
            if not player_profiles.complete(vid):
                player_profiles.ensure(vid)
            player_profiles.migrate(vid)
            player_profiles.audit_graph(vid)
    present = [r[0] for r in _q("SELECT viewer_id FROM viewer_state_present") if player_profiles.complete(r[0])]
    sizes: dict = {}
    for vid, n, total in _q("SELECT viewer_id, COUNT(*), SUM(length(value)) FROM viewer_state_kv GROUP BY viewer_id"):
        sizes[vid] = (n, total)
    name = _per_key("load_index", "json_extract(value, '$.data.user_info.name')")
    social = _per_key("social_directory_card", "json_extract(value, '$.name')")
    leader = _per_key("load_index", "json_extract(value, '$.data.user_info.leader_chara_id')")
    level = _per_key("social_directory_card", "json_extract(value, '$.directory_level')")
    fcoin = _per_key("coin_info_state", "json_extract(value, '$.fcoin')")
    coin = _per_key("coin_info_state", "json_extract(value, '$.coin')")
    counts = {k: _per_key(k, "json_array_length(value)") for k in
              ("card_collection", "support_card_collection", "legacy_roster", "item_list_state")}
    career = {r[0]: r[1:] for r in _q(
        "SELECT viewer_id, json_extract(value, '$.data.chara_info.card_id'),"
        " json_extract(value, '$.data.chara_info.turn'), json_extract(value, '$.data.chara_info.scenario_id')"
        " FROM viewer_state_kv WHERE key='single_mode_team'")}
    acct = _account_rows()
    out = []
    for vid in present:
        a = acct.get(vid, {})
        c = career.get(vid)
        out.append({
            "id": vid, "name": name.get(vid) or social.get(vid) or "",
            "leader": leader.get(vid), "level": level.get(vid),
            "fcoin": fcoin.get(vid), "coin": coin.get(vid),
            "umas": counts["card_collection"].get(vid), "supports": counts["support_card_collection"].get(vid),
            "veterans": counts["legacy_roster"].get(vid), "items": counts["item_list_state"].get(vid),
            "career": {"card_id": c[0], "turn": c[1], "scenario": c[2]} if c and c[0] else None,
            "keys": sizes.get(vid, (0, 0))[0], "bytes": sizes.get(vid, (0, 0))[1] or 0,
            "created_at": a.get("created_at"), "last_seen": a.get("last_seen"),
            "has_password": a.get("has_password", False), "pending_deletion_at": a.get("pending_deletion_at"),
            "account": bool(a), "default": vid == DEFAULT_VIEWERS[region_name()],
        })
    out.sort(key=lambda u: -(u["last_seen"] or 0))
    return {"region": region_name(), "default": DEFAULT_VIEWERS[region_name()], "users": out,
            "routes": profile_sessions.status(), "devices": profile_sessions.devices()}


def _user_info(full_state) -> dict:
    blob = full_state.get("load_index")
    data = (blob or {}).get("data") if isinstance(blob, dict) else None
    return (data or {}).get("user_info") or {}


@op("users.detail")
def users_detail(viewer, args):
    full_state = load(viewer)
    info = _user_info(full_state)
    acct = accounts.get_account(viewer) or {}
    keys = [{"key": k, "size": n} for k, n in
            _q("SELECT key, length(value) FROM viewer_state_kv WHERE viewer_id=? ORDER BY key", (viewer,))]
    career = full_state.get("single_mode_team")
    ci = (career or {}).get("data", {}).get("chara_info") if isinstance(career, dict) else None
    box = (full_state.get("present_box_state") or {}).get("presents") or []
    social = full_state.get("social_directory_card") or {}
    roster = full_state.get("legacy_roster") or []
    best = max(roster, key=lambda r: r.get("rank_score") or 0, default=None)
    return {
        "id": viewer, "region": region_name(),
        "profile": {k: info.get(k) for k in ("name", "comment", "sex", "honor_id", "leader_chara_id",
                                             "leader_chara_dress_id", "support_card_id", "fan", "register_time",
                                             "create_time", "birth_day", "tutorial_step")},
        "social": {k: social.get(k) for k in ("directory_level", "team_evaluation_point", "single_mode_play_count",
                                              "last_login_time", "comment")},
        "account": {
            "exists": bool(acct), "created_at": acct.get("created_at"), "last_seen": acct.get("last_seen"),
            "has_password": bool(acct.get("transition_password")),
            "password_reset": acct.get("transition_password") == accounts._RESET_SENTINEL,
            "pending_deletion_at": acct.get("pending_deletion_at"), "udid": acct.get("udid"),
            "has_auth_key": bool(acct.get("auth_key")),
        },
        "wallet": full_state.get("coin_info_state") or {},
        "tp": full_state.get("tp_info_state") or {}, "rp": full_state.get("rp_info_state") or {},
        "money": next((i.get("number") for i in full_state.get("item_list_state") or [] if i.get("item_id") == 59), 0),
        "counts": {
            "umas": len(full_state.get("card_collection") or []),
            "supports": len(full_state.get("support_card_collection") or []),
            "characters": len(full_state.get("chara_collection") or []),
            "veterans": len(roster), "items": len(full_state.get("item_list_state") or []),
            "pieces": len(full_state.get("piece_list_state") or []),
            "music": len(full_state.get("music_list_state") or []),
            "mail_unclaimed": sum(1 for p in box if not p.get("state")), "mail_total": len(box),
        },
        "best_veteran": {"card": card_name(best.get("card_id")), "card_id": best.get("card_id"),
                         "score": best.get("rank_score"), "rank": rank_label(best.get("rank") or 1)} if best else None,
        "career": {"card_id": ci.get("card_id"), "card": card_name(ci.get("card_id")), "turn": ci.get("turn"),
                   "scenario": ci.get("scenario_id"), "state": ci.get("state")} if ci else None,
        "parked": sorted((full_state.get("career_save_slots") or {}).keys()),
        "paid": {name: PF.end_time(full_state, name) for name in PF.FEATURES},
        "keys": keys,
    }


@op("users.profile", label="Edit profile")
def users_profile(viewer, args):
    full_state = load(viewer)
    from app.handlers import load as L
    info = L.get_or_seed_data(full_state, viewer).setdefault("user_info", {})
    social = full_state.get("social_directory_card")
    changed = []
    for field, cast in (("name", str), ("comment", str), ("sex", int), ("honor_id", int),
                        ("leader_chara_id", int), ("leader_chara_dress_id", int), ("birth_day", str)):
        if field not in args or args[field] is None:
            continue
        value = cast(args[field])
        if field == "name" and not value.strip():
            raise OpError("The name can't be blank.")
        info[field] = value
        if field == "honor_id":
            info["honor_data"] = {"honor_id": value}
        if isinstance(social, dict) and field in social:
            social[field] = value
            if field == "honor_id":
                social["honor_data"] = {"honor_id": value}
        changed.append(field)
    save(viewer, full_state)
    return {"changed": changed}


@op("users.set_password")
def users_set_password(viewer, args):
    pw = str(args.get("password") or "")
    if not pw:
        raise OpError("Give a password.")
    accounts.set_transition_password(viewer, pw)
    return {"ok": True}


@op("users.reset_password")
def users_reset_password(viewer, args):
    accounts.reset_transition_password(viewer)
    return {"ok": True}


@op("users.cancel_deletion")
def users_cancel_deletion(viewer, args):
    accounts.cancel_deletion(viewer)
    return {"ok": True}


@op("users.delete", label="Delete account")
def users_delete(viewer, args):
    if str(args.get("confirm")) != viewer:
        raise OpError("Type the viewer id to confirm.")
    if profile_sessions.is_bound(viewer) and (accounts.get_account(viewer) or {}).get("sid"):
        raise OpError("This profile has an active game binding. Close the game and release the binding first.")
    player_profiles.remove_links(viewer)
    state_store.delete_state(viewer)
    accounts.delete_account(viewer)
    return {"deleted": viewer}


@op("users.copy", label="Copy save from {source}")
def users_copy(viewer, args):
    """Copy another viewer's whole save onto this one (same region)."""
    source = "".join(str(args.get("source") or "").split())
    if not source or source == viewer:
        raise OpError("Pick a different source viewer.")
    src = state_store.get_state(source)
    if src is None:
        raise OpError(f"No save for viewer {source}.")
    data = json.loads(json.dumps(src.copy()))
    target = state_store.get_state(viewer)
    if target is not None and not args.get("overwrite"):
        raise OpError("This viewer already has a save; tick overwrite to replace it.")
    if profile_sessions.is_bound(viewer):
        raise OpError("Cannot overwrite a profile bound to a game session.")
    for key in ("injected_friend_support_cards", "profile_loan_preferences", "house_lender",
                "legacy_lender_profile", "house_friends_initialized", "career_rented_veteran"):
        data.pop(key, None)
    data.pop("idle_job_monitor", None)
    data["profile_loans_migrated_v1"] = True
    if data.get("single_mode_team") or data.get("career_save_slots"):
        raise OpError("Finish or clear the source career before copying a profile.")
    _retarget(data, viewer)
    fresh = target if target is not None else {}
    for k in list(fresh.keys()):
        del fresh[k]
    fresh.update(data)
    save(viewer, fresh)
    player_profiles.ensure(viewer)
    return {"keys": len(data)}


def _retarget(data: dict, viewer: str) -> None:
    """Fields that name the owning viewer inside a copied save."""
    try:
        vid_int = int(viewer)
    except ValueError:
        return
    card = data.get("social_directory_card")
    if isinstance(card, dict):
        card["viewer_id"] = vid_int
        usc = card.get("user_support_card")
        if isinstance(usc, dict):
            usc["viewer_id"] = vid_int
    for key in ("legacy_roster", "legacy_roster_pre_house", "support_card_collection", "card_collection", "chara_collection"):
        for rec in data.get(key) or []:
            if isinstance(rec, dict) and "viewer_id" in rec:
                rec["viewer_id"] = vid_int
    # The directory is rebuilt from the new owners actual data.
    data.pop("social_directory_card", None)


@op("users.new", label="Create save")
def users_new(viewer, args):
    if not player_profiles.valid_id(viewer):
        raise OpError("Invalid viewer ID.")
    if state_store.get_state(viewer) is not None or accounts.get_account(viewer) or player_profiles.deleted(viewer):
        raise OpError("That viewer already exists.")
    player_profiles.ensure(viewer, args.get("name"))
    return {"id": viewer, "created": time.time()}


@op("users.activate")
def users_activate(viewer, args):
    try:
        return profile_sessions.select(args.get("origin"), viewer)
    except ValueError as ex:
        raise OpError(str(ex)) from ex


@op("users.release")
def users_release(viewer, args):
    if str(args.get("confirm")) != viewer:
        raise OpError("Confirm the viewer ID.")
    try:
        return profile_sessions.release(viewer)
    except ValueError as ex:
        raise OpError(str(ex)) from ex


@op("users.devices")
def users_devices(viewer, args):
    data = profile_sessions.device_inventory()
    # Unmanaged origins can be protected explicitly without selecting a
    # different profile; no changes to ordinary unbound account logins.
    if data["supported"]:
        managed = {o["origin"] for o in data["origins"]}
        data["available"] = [v for v in profile_sessions.devices()
                             if v not in managed and player_profiles.complete(v)
                             and not profile_sessions.is_bound(v)]
    return data


@op("users.device_protect")
def users_device_protect(viewer, args):
    if region_name() != "global":
        raise OpError("Device management is available for Global only.")
    try:
        # Never change an existing pending selection.
        if profile_sessions.is_bound(viewer):
            raise ValueError("This origin is already managed or bound.")
        return profile_sessions.select(viewer, viewer, only_new=True)
    except ValueError as ex:
        raise OpError(str(ex)) from ex


@op("users.device_manage")
def users_device_manage(viewer, args):
    try:
        return profile_sessions.manage_device(viewer, args.get("device"), args.get("action"), args.get("name"))
    except ValueError as ex:
        raise OpError(str(ex)) from ex


@op("users.idle_jobs")
def idle_jobs_monitor(viewer, args):
    from app.idle_jobs import KEY, MONITOR, active
    runs = state_store.all_states_for_key(KEY)
    monitors = state_store.all_states_for_key(MONITOR)
    names = _per_key("load_index", "json_extract(value, '$.data.user_info.name')")
    jobs = []
    for vid, run in runs.items():
        if not isinstance(run, dict):
            continue
        progress = monitors.get(vid) or {}
        if progress.get("job_id") != run.get("job_id"):
            progress = {}
        result = run.get("simulation_result") or {}
        status = ("failed" if run.get("simulation_failed") else
                  "complete" if run.get("simulation_complete") else
                  progress.get("status", "queued") if active(run) else "inactive")
        jobs.append({"viewer": vid, "name": names.get(vid) or vid,
                     "scenario": (run.get("start_chara") or {}).get("scenario_id"),
                     "status": status, "turn": result.get("turn", progress.get("turn", 1)),
                     "actions": result.get("actions", progress.get("actions", 0)),
                     "attempt": progress.get("attempt", 0),
                     "queued_at": run.get("queued_at"), "updated_at": progress.get("updated_at"),
                     "ready_at": run.get("ready_at"), "error": run.get("simulation_error")})
    jobs.sort(key=lambda j: (j["status"] not in ("running", "queued"), -(j["queued_at"] or 0)))
    return {"region": region_name(), "jobs": jobs}
