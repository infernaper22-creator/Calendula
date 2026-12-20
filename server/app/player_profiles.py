"""Region-local playable profiles and ownership-backed lending.

Legacy injected lists are migration input only, never a source of wire loans.
"""
from __future__ import annotations

import copy
import base64
import logging
import secrets

from . import accounts, master_data, social, state, region
from .handlers import collection, directory, load, trained_chara

log = logging.getLogger("uma-server")
LEGACY = "injected_friend_support_cards"
MIGRATED = "profile_loans_migrated_v1"
PREFERENCES = "profile_loan_preferences"


def valid_id(value):
    s = str(value)
    return s.isdecimal() and 0 < int(s) < 10**12


def has_identity(viewer):
    return valid_id(viewer) and isinstance(
        state.extract_json_path(str(viewer), "load_index", "$.data.user_info"), dict)


def complete(viewer):
    if not has_identity(viewer):
        return False
    st = state.get_state(viewer)
    return bool(st is not None and
                all(st.get(k) is not None for k in (*collection.DYNAMIC_CONTAINERS.values(), trained_chara.ROSTER_KEY))
                and accounts.get_account(viewer))


def ensure(viewer, name=None):
    """Materialize missing containers; never overwrite existing progress."""
    viewer = str(viewer)
    if not valid_id(viewer):
        raise ValueError("Invalid viewer ID")
    with accounts.viewer_lock(viewer):
        st = state.get_state(viewer)
        existed = st is not None
        if st is None:
            st = {}
        was_complete = has_identity(viewer)
        data = load.get_or_seed_data(st, viewer)
        info = data.setdefault("user_info", {})
        seed_data = None
        if any(data.get(k) is None for k in collection.DYNAMIC_CONTAINERS):
            seed_data = load._neutralize_identity(load._load_seed(), viewer).get("data") or {}
        if not was_complete:
            info["tutorial_step"] = 1000
            old = st.get(directory.DIRECTORY_KEY) or {}
            if existed or old or st.get("house_lender"):
                st["legacy_lender_profile"] = True
            for key in ("name", "comment", "honor_id", "leader_chara_id",
                        "leader_chara_dress_id", "support_card_id"):
                if old.get(key) is not None:
                    info[key] = old[key]
            if name:
                info["name"] = str(name)
        for key, dest in collection.DYNAMIC_CONTAINERS.items():
            if st.get(dest) is None:
                value = data.get(key)
                if value is None and seed_data is not None:
                    value = seed_data.get(key)
                st[dest] = copy.deepcopy(value if value is not None else
                                         ({} if key.endswith("_info") else []))
        if not was_complete and st.get("legacy_lender_profile"):
            # House lenders used to own only one card. Add the normal starter
            # inventory without altering previously persisted cards or LB.
            for wire, key, idkey in (("support_card_list", collection.SUPPORT_CARD_KEY, "support_card_id"),
                                     ("card_list", collection.CARD_LIST_KEY, "card_id"),
                                     ("chara_list", collection.CHARA_LIST_KEY, "chara_id")):
                have = {r.get(idkey) for r in st[key]}
                st[key].extend(copy.deepcopy(r) for r in data.get(wire, []) if r.get(idkey) not in have)
        if st.get(trained_chara.ROSTER_KEY) is None:
            st[trained_chara.ROSTER_KEY] = trained_chara._load_starter_trained_chara(viewer)
            st[trained_chara.ROSTER_VERSION_KEY] = trained_chara.ROSTER_VERSION
        elif not was_complete:
            # Legacy house rows sometimes contain directory summaries, NOT
            # playable veterans. Keep full entries, replace incomplete rows
            # with the same starter roster a new player receives.
            roster = [r for r in st[trained_chara.ROSTER_KEY]
                      if r.get("trained_chara_id") and "speed" in r and "skill_array" in r]
            starters = trained_chara._load_starter_trained_chara(viewer)
            ids = {r["trained_chara_id"] for r in roster}
            st[trained_chara.ROSTER_KEY] = roster + [r for r in starters if r["trained_chara_id"] not in ids]
            st[trained_chara.ROSTER_VERSION_KEY] = trained_chara.ROSTER_VERSION
        if not was_complete and region.CURRENT_REGION.get() == "jp":
            # Use actual owned picks in JP's six-slot public profile.
            lead = directory._lead_support_card(st[collection.SUPPORT_CARD_KEY], info.get("support_card_id") or 0)
            if lead:
                info["support_card_id"] = lead["support_card_id"]
                info["support_card_id_array"] = [lead["support_card_id"], 0, 0, 0, 0, 0]
            partner = directory._best_trained_chara(st[trained_chara.ROSTER_KEY])
            if partner:
                tid = partner["trained_chara_id"]
                info["partner_chara_id"] = tid
                info["partner_chara_id_array"] = [tid, 0, 0, 0, 0, 0]
                st[directory.PARTNER_KEY] = tid
        if not accounts.get_account(viewer):
            accounts.record_signup(viewer, base64.b64encode(secrets.token_bytes(50 if region.CURRENT_REGION.get() == "jp" else 24)).decode())
        elif not accounts.get_account(viewer).get("auth_key"):
            accounts.record_signup(viewer, base64.b64encode(secrets.token_bytes(50 if region.CURRENT_REGION.get() == "jp" else 24)).decode())
        directory.publish(viewer, st)
        state.save_state(viewer, st)
    return viewer


def new_id():
    while True:
        vid = str(910000000000 + secrets.randbelow(80000000000))
        if state.get_state(vid) is None and not accounts.get_account(vid) and not deleted(vid):
            return vid


def owned_support(viewer, card_id):
    if not complete(viewer):
        return None
    st = state.get_state(viewer) or {}
    card = next((dict(c, viewer_id=int(viewer)) for c in
                 st.get(collection.SUPPORT_CARD_KEY, []) if c.get("support_card_id") == card_id), None)
    if card is None:
        return None
    if not master_data.query_one("SELECT id FROM support_card_data WHERE id=?", (card_id,)):
        return None
    card.setdefault("favorite_flag", 1)
    card.setdefault("stock", 0)
    card.setdefault("exp", 0)
    card.setdefault("limit_break_count", 0)
    card.setdefault("possess_time", social.now())
    card.setdefault("create_time", card["possess_time"])
    return card


def migrate(viewer):
    """Convert the old per-borrower rows in place, retaining stable IDs."""
    viewer = str(viewer)
    st = state.get_state(viewer)
    if st is None or st.get(MIGRATED):
        return
    if not complete(viewer):
        ensure(viewer)
        st = state.get_state(viewer)
    entries = st.get(LEGACY) or []
    prefs = dict(st.get(PREFERENCES) or {})
    for entry in entries:
        other = str(entry.get("viewer_id"))
        if other == viewer or not valid_id(other) or deleted(other):
            continue
        card = entry.get("user_support_card") or {}
        cid = card.get("support_card_id") or entry.get("support_card_id")
        if not cid or not master_data.query_one("SELECT id FROM support_card_data WHERE id=?", (cid,)):
            log.warning("Ignoring invalid legacy loan %s/%s", other, cid)
            continue
        already = has_identity(other)
        if not complete(other):
            ensure(other, entry.get("name"))
        with accounts.viewer_lock(other):
            lender = state.get_state(other)
            inventory = lender[collection.SUPPORT_CARD_KEY]
            owned = next((c for c in inventory if c.get("support_card_id") == cid), None)
            # Preserve established players' actual inventory. For legacy
            # auxiliary profiles, the recorded loan is the acquisition.
            if not already or lender.get("house_lender") or lender.get("legacy_lender_profile"):
                if not already:
                    lender["legacy_lender_profile"] = True
                if owned is None:
                    owned = {"support_card_id": cid}
                    inventory.append(owned)
                # Repeated legacy rows must not downgrade an existing card.
                migrated_cards = lender.get("legacy_migrated_cards") or []
                first = not already or (lender.get("legacy_lender_profile") and cid not in migrated_cards and not lender.get("house_lender"))
                owned.update({"viewer_id": int(other), "support_card_id": cid,
                              "exp": int(card.get("exp") or 0) if first else max(int(owned.get("exp") or 0), int(card.get("exp") or 0)),
                              "limit_break_count": min(4, max(0, int(card.get("limit_break_count") or 0))) if first else max(int(owned.get("limit_break_count") or 0),
                                                       min(4, max(0, int(card.get("limit_break_count") or 0)))) ,
                              "stock": int(owned.get("stock") or 0),
                              "favorite_flag": 1})
                if cid not in migrated_cards:
                    lender["legacy_migrated_cards"] = migrated_cards + [cid]
                info = load.get_or_seed_data(lender, other)["user_info"]
                if not already or not info.get("support_card_id"):
                    info["support_card_id"] = cid
                    if region.CURRENT_REGION.get() == "jp":
                        info["support_card_id_array"] = [cid, 0, 0, 0, 0, 0]
                old_v = entry.get("user_trained_chara") or {}
                if (old_v.get("trained_chara_id") and "speed" in old_v and "skill_array" in old_v
                        and master_data.query_one("SELECT id FROM card_data WHERE id=?", (old_v.get("card_id"),))):
                    roster = lender[trained_chara.ROSTER_KEY]
                    if not any(r.get("trained_chara_id") == old_v["trained_chara_id"] for r in roster):
                        roster.append(dict(copy.deepcopy(old_v), viewer_id=int(other), owner_viewer_id=0))
                directory.publish(other, lender)
                state.save_state(other, lender)
            if owned is not None:
                prefs[other] = cid
        social.follow(viewer, other)
        if entry.get("friend_state") == 3 or entry.get("state") == 3:
            social.follow(other, viewer)
    st[PREFERENCES] = prefs
    st[MIGRATED] = True
    state.save_state(viewer, st)


def prepare(viewer):
    from .handlers import house_lenders
    if not complete(viewer):
        ensure(viewer)
    house_lenders.ensure_accounts()
    migrate(viewer)
    house_lenders.ensure_followed(viewer)
    audit_graph(viewer)


def live_directory_card(viewer):
    """Build the social view from current regional ownership, not a cached card."""
    if not complete(viewer):
        return None
    st = state.get_state(viewer)
    card = directory.build_card(viewer, st)
    if not card:
        return None
    # The directory builder copies the selected IDs, including JP slot arrays.
    # A formerly selected item may have since left this account's inventory.
    supports = {c.get("support_card_id") for c in st.get(collection.SUPPORT_CARD_KEY, [])}
    veterans = {c.get("trained_chara_id") for c in st.get(trained_chara.ROSTER_KEY, [])}
    if card.get("support_card_id") not in supports:
        card["support_card_id"] = 0
        card.pop("user_support_card", None)
    if card.get("partner_chara_id") not in veterans:
        card["partner_chara_id"] = 0
        card.pop("user_trained_chara", None)
    for key, owned in (("support_card_id_array", supports),
                       ("partner_chara_id_array", veterans)):
        if key in card:
            card[key] = [cid if cid in owned else 0 for cid in card[key]]
    return card


def summaries(viewer):
    """Always use the lender's live inventory, never stale directory copies."""
    viewer = str(viewer)
    prefs = (state.get_state(viewer) or {}).get(PREFERENCES) or {}
    result = []
    for other in social.following(viewer):
        if other == viewer or not complete(other):
            continue
        card = live_directory_card(other)
        if not card:
            continue
        cid = prefs.get(other) or card.get("support_card_id")
        support = owned_support(other, cid)
        if support:
            card["support_card_id"] = cid
            card["user_support_card"] = support
        else:
            card["support_card_id"] = 0
            card.pop("user_support_card", None)
        result.append(directory.summary(other, card, social.friend_data(viewer, other)["state"]))
    return result


def loan_cards(viewer):
    return [s for s in summaries(viewer) if s.get("user_support_card")]


def borrowed_support(viewer, other, card_id):
    if str(other) == str(viewer) or str(other) not in social.following(viewer):
        return None
    primary = next((s["user_support_card"] for s in loan_cards(viewer)
                    if str(s["viewer_id"]) == str(other)
                    and s["user_support_card"].get("support_card_id") == card_id), None)
    if primary is not None:
        return primary
    if region.CURRENT_REGION.get() == "jp" and complete(other):
        info = state.extract_json_path(str(other), "load_index", "$.data.user_info") or {}
        if card_id in (info.get("support_card_id_array") or []):
            return owned_support(other, card_id)
    return None


def veterans(viewer):
    result = []
    for other in social.following(viewer):
        if other == str(viewer) or not complete(other):
            continue
        st = state.get_state(other)
        roster = st.get(trained_chara.ROSTER_KEY) or []
        card = directory.build_card(other, st)
        if not card:
            continue
        chosen = card.get("user_trained_chara") or {}
        tid = chosen.get("trained_chara_id")
        for entry in roster:
            if entry.get("trained_chara_id") == tid:
                result.append(dict(copy.deepcopy(entry), viewer_id=int(other)))
                break
    return result


def remove_links(viewer):
    with social._lock, social._connect() as conn:
        conn.execute("DELETE FROM follow_edge WHERE follower_id=? OR followee_id=?", (str(viewer), str(viewer)))

def borrowed_veteran(viewer, other, tid):
    if str(other) == str(viewer):
        return None
    primary = next((r for r in veterans(viewer) if str(r["viewer_id"]) == str(other)
                    and r["trained_chara_id"] == tid), None)
    if primary is not None:
        return primary
    if region.CURRENT_REGION.get() == "jp" and str(other) in social.following(viewer) and complete(other):
        info = state.extract_json_path(str(other), "load_index", "$.data.user_info") or {}
        if tid in (info.get("partner_chara_id_array") or []):
            return next((dict(copy.deepcopy(r), viewer_id=int(other)) for r in
                         state.get_state(other).get(trained_chara.ROSTER_KEY) or []
                         if r.get("trained_chara_id") == tid), None)
    return None


def audit_graph(viewer):
    viewer = str(viewer)
    for other in set(social.following(viewer)) | set(social.followers(viewer)):
        if other != viewer and valid_id(other) and (complete(other) or state.get_state(other) is not None):
            if not complete(other):
                ensure(other)
            continue
        with social._lock, social._connect() as conn:
            conn.execute("DELETE FROM follow_edge WHERE (follower_id=? AND followee_id=?) OR (follower_id=? AND followee_id=?)",
                         (viewer, other, other, viewer))

def clear_preferences(lender):
    lender = str(lender)
    for borrower in social.followers(lender):
        st = state.get_state(borrower)
        prefs = (st or {}).get(PREFERENCES) or {}
        if lender in prefs:
            del prefs[lender]
            st[PREFERENCES] = prefs
            state.save_state(borrower, st)

def deleted(viewer):
    with accounts._transaction() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS deleted_profiles (viewer_id TEXT PRIMARY KEY)")
        return bool(conn.execute("SELECT 1 FROM deleted_profiles WHERE viewer_id=?", (str(viewer),)).fetchone())


def mark_deleted(viewer):
    with accounts._transaction() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS deleted_profiles (viewer_id TEXT PRIMARY KEY)")
        conn.execute("INSERT OR IGNORE INTO deleted_profiles VALUES (?)", (str(viewer),))
