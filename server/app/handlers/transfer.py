"""
transfer/* -- the "Transfer Event" feature (dump.cs: TransferIndexRequest,
TransferDetailRequest, TransferExecMultiRequest). NEVER captured from the real
server -- built from dump.cs field shapes + master.mdb's transfer_event_*
tables. transfer_rotation_* tables exist in the schema but are entirely EMPTY
in this master.mdb snapshot, so the always-on schedule comes straight from
transfer_event_data's own start_date/end_date windows, not a rotation.

Mechanic (inferred, no real capture confirms sequencing or exact formulas):
  - transfer_event_data: which transfer_event_id is "live" right now (a
    servertime window, same pattern as team_stadium.py's _current_term_state).
  - transfer_event_detail: multiple time-boxed "requests" within that event,
    each themed around a trainer_type (which in-game NPC is asking -- pure
    flavor, not a stat gate) and scored against up to 5 condition{type,
    value1,value2} checks (dump.cs: TransferEventDefine.ConditionType --
    Speed/Stamina/Power/Guts/Wiz, GroundTurf/Dirt, DistanceShort/Mile/Middle/
    Long, RunStyleNige/Senko/Sashi/Oikomi, Skill, InheritChara, FanNum,
    RaceHistory). value1 is read as the threshold/target each condition's
    matching trained_chara field must reach.
  - Submitting (exec_multi) hands a trained_chara over for good -- CONSUMED,
    removed from the owned roster -- in exchange for rewards scaled by how
    many of the detail's defined conditions that specific horse satisfies:
    dump.cs's TransferEventDefine.RewardRank Premium=1 (all conditions met)
    down to Regular=3 (guaranteed baseline, matches its own Min=3). Every
    real row in transfer_event_reward has odds=1000000 (100%) -- there is no
    lottery despite the column name, so all reward rows for the achieved
    rank are granted together.
  - transfer/detail's response is a PER-TRAINED-CHARA preview (dump.cs:
    TransferEventRewardInfo{reward_array, trained_chara_id}) -- only for owned
    trained_chara rows that satisfy every configured condition in that detail.
    transfer/index's response is much thinner
    (TransferEventDetailInfo{transfer_detail_id, exists_trained_chara,
    remaining_num} per period): just "can you do this, how many times".
  - remaining_num/cooldown: transfer_event_detail.cool_time (seconds) gates
    resubmitting to the SAME detail_id -- tracked per-viewer since no capture
    exists to confirm the real cap shape; modeled as "1 submission per
    cool_time window" rather than a fixed lifetime count, the more common
    real-game convention for this kind of repeatable request.
"""

from __future__ import annotations

import copy
import logging

from .. import master_data, config
from .. import patch
from .. import state as state_store
from . import archive_directory, registry, trained_chara, shop
from ..result_codes import ResultCode, refuse

log = logging.getLogger("uma-server")

TRANSFER_STATE_KEY = "transfer_state"   # {detail_id (str): {"last_submit_at": int}}


def _ok(data: dict) -> dict:
    return {"response_code": 1,
            "data_headers": {"result_code": 1, "notifications": {}}, "data": data}


def _refuse(code: int = ResultCode.PARAM_ERROR) -> dict:
    return refuse(code)


def _transfer_state(full_state: dict) -> dict:
    st = full_state.get(TRANSFER_STATE_KEY)
    if not isinstance(st, dict):
        st = {}
        full_state[TRANSFER_STATE_KEY] = st
    return st


def _submitted_count(transfer_state: dict, detail_id: int) -> int:
    """Lifetime submissions recorded for one request period.

    Older builds stored only last_submit_at. Preserve that history as one
    consumed submission instead of silently resetting a previously used slot.
    """
    entry = transfer_state.get(str(detail_id), {})
    if isinstance(entry, int):
        return max(0, entry)
    if not isinstance(entry, dict):
        return 0
    if "count" in entry:
        try:
            return max(0, int(entry.get("count") or 0))
        except (TypeError, ValueError):
            return 0
    return 1 if int(entry.get("last_submit_at") or 0) > 0 else 0


def _remaining_num(row, transfer_state: dict) -> int:
    """remaining_num is a finite per-detail quota, not a cooldown flag.

    The master stores the quota in limited_type (1, 3 or 5 in Global 1.36.0).
    cool_time is zero in the supplied master for every Transfer detail.
    """
    try:
        limit = max(0, int(row["limited_type"] or 0))
    except (KeyError, TypeError, ValueError):
        limit = 0
    if limit <= 0:
        return 0
    used = _submitted_count(transfer_state, int(row["transfer_detail_id"]))
    return max(0, limit - used)


def _home_detail_info(event_id: int, transfer_state: dict, roster: list) -> list:
    """Build the complete active Home list after a submission."""
    return [{
        "transfer_detail_id": int(row["transfer_detail_id"]),
        "exists_trained_chara": bool(roster),
        "remaining_num": _remaining_num(row, transfer_state),
    } for row in _active_details(event_id)]


# ============================================================ master.mdb ====

def _active_event():
    """The selected transfer event, or the naturally scheduled one.

    Transfer APIs carry one transfer_event_id, therefore this category is
    single-select. A forced historical event also exposes its detail rows.
    """
    selected = config.get("transfer_event_id")
    if selected is not None:
        try: selected = int(selected)
        except (TypeError, ValueError): selected = None
        if selected is not None:
            row = master_data.query_one("SELECT * FROM transfer_event_data WHERE transfer_event_id=?", (selected,))
            now = patch._servertime()
            if row and (config.get("transfer_event_force", False) or row["start_date"] <= now <= row["end_date"]):
                return row
            return None
    if config.get("event_overwrite_all", False):
        return None
    now = patch._servertime()
    return master_data.query_one(
        "SELECT * FROM transfer_event_data WHERE start_date<=? AND end_date>=?"
        " ORDER BY start_date DESC LIMIT 1", (now, now))


def _active_details(event_id: int) -> list:
    """Return one coherent detail window for the selected transfer event.

    A transfer event spans several consecutive detail windows. `force` is
    intended to pin the parent event, not to expose every historical/future
    detail row at once. The previous implementation returned ALL rows when
    force=True; for event 20 this exposed IDs 20001-20015 even though only
    20011-20015 were valid at the current server time. The client then opened
    the first expired detail and backed out of the transfer screen.

    Prefer the detail rows whose own window contains server time. For a
    forced historical event with no currently-open detail window, expose only
    the latest complete window, preserving a coherent group rather than
    mixing every period in the event.
    """
    now = patch._servertime()
    rows = master_data.query(
        "SELECT * FROM transfer_event_detail WHERE transfer_event_id=? "
        "ORDER BY start_date, transfer_detail_id", (event_id,))
    active = [r for r in rows
              if int(r["start_date"] or 0) <= now <= int(r["end_date"] or 0)]
    if active:
        return active

    selected = config.get("transfer_event_id")
    try:
        selected = int(selected) if selected is not None else None
    except (TypeError, ValueError):
        selected = None
    forced = bool(config.get("transfer_event_force", False)) and selected == int(event_id)
    if not forced or not rows:
        return []

    # Historical forced event: choose the most recent detail period only.
    latest_start = max(int(r["start_date"] or 0) for r in rows)
    latest_rows = [r for r in rows if int(r["start_date"] or 0) == latest_start]
    log.info(
        "transfer details: forced historical event=%s; selected latest detail window start=%s ids=%s",
        event_id, latest_start, [int(r["transfer_detail_id"]) for r in latest_rows],
    )
    return latest_rows


def _detail_row(detail_id: int):
    return master_data.query_one(
        "SELECT * FROM transfer_event_detail WHERE transfer_detail_id=?", (detail_id,))


def _reward_rows(detail_id: int, reward_rank: int) -> list:
    return master_data.query(
        "SELECT * FROM transfer_event_reward WHERE transfer_detail_id=? AND reward_rank=?",
        (detail_id, reward_rank))


# ========================================================== conditions ====
# TransferEventDefine.ConditionType (dump.cs) -- see module docstring.
# Condition slots are enforced as transfer eligibility requirements. The same
# predicate is used by detail preview and exec_multi server-side validation.
_STAT_FIELD = {100: "speed", 110: "stamina", 120: "power", 130: "guts", 140: "wiz"}
_APTITUDE_FIELD = {
    200: "proper_ground_turf", 210: "proper_ground_dirt",
    300: "proper_distance_short", 310: "proper_distance_mile",
    320: "proper_distance_middle", 330: "proper_distance_long",
    400: "proper_running_style_nige", 410: "proper_running_style_senko",
    420: "proper_running_style_sashi", 430: "proper_running_style_oikomi",
}
_COND_SKILL = 500
_COND_INHERIT_CHARA = 600
_COND_FAN_NUM = 700
_COND_RACE_HISTORY = 800


def _condition_met(chara: dict, ctype: int, value1: int) -> bool:
    """One condition{type,value1} check against an owned trained_chara dict.
    value2 is currently unused everywhere it's been observed (always 0 in
    every real transfer_event_detail row) -- not modeled."""
    if ctype in _STAT_FIELD:
        return (chara.get(_STAT_FIELD[ctype]) or 0) >= value1
    if ctype in _APTITUDE_FIELD:
        return (chara.get(_APTITUDE_FIELD[ctype]) or 0) >= value1
    if ctype == _COND_FAN_NUM:
        return (chara.get("fans") or 0) >= value1
    if ctype == _COND_SKILL:
        # INFERRED: value1 read as a required skill_id the horse must own.
        return any(s.get("skill_id") == value1 for s in (chara.get("skill_array") or []))
    if ctype == _COND_INHERIT_CHARA:
        # INFERRED: value1 read as a required card_id somewhere in succession.
        return any(c.get("card_id") == value1 for c in (chara.get("succession_chara_array") or []))
    if ctype == _COND_RACE_HISTORY:
        # INFERRED: value1 read as a required program_id (race) previously run.
        return any(r.get("program_id") == value1 for r in (chara.get("race_result_list") or []))
    # Eligibility must fail closed. Treating an unknown condition as satisfied
    # would expose (and potentially consume) Umas that have not been checked.
    log.warning("transfer: unsupported eligibility condition type=%s value1=%s", ctype, value1)
    return False


def _eligibility_conditions(detail_row) -> list[tuple[int, int]]:
    """Return every configured requirement for this transfer detail.

    The five condition slots are the requirements stored in master data.
    Empty (type=0) slots are ignored; value1 carries the threshold/target.
    """
    conditions = []
    for i in range(1, 6):
        ctype = int(detail_row[f"condition{i}_type"] or 0)
        if ctype:
            conditions.append((ctype, int(detail_row[f"condition{i}_value1"] or 0)))
    return conditions


def _is_eligible(detail_row, chara: dict) -> bool:
    """A Uma is selectable only when it satisfies every configured condition.

    A detail with no requirements is not treated as an unrestricted transfer:
    master data must explicitly describe at least one eligibility condition.
    This prevents an incomplete/unknown row from exposing the whole roster.
    """
    conditions = _eligibility_conditions(detail_row)
    if not conditions:
        log.warning("transfer: detail_id=%s has no eligibility conditions; no Umas exposed",
                    detail_row["transfer_detail_id"])
        return False
    for i in range(1, 6):
        ctype = int(detail_row[f"condition{i}_type"] or 0)
        if not ctype:
            continue
        v1 = int(detail_row[f"condition{i}_value1"] or 0)
        v2 = int(detail_row[f"condition{i}_value2"] or 0) if f"condition{i}_value2" in detail_row.keys() else 0
        if not _slot_met(chara, ctype, v1, v2):
            return False
    return True


def _slot_met(chara, ctype, v1, v2=0):
    # Optional local design rules for otherwise unsupported conditions.
    # Known zero-secondary conditions retain their established behavior.
    known = ctype in _STAT_FIELD or ctype in _APTITUDE_FIELD or ctype in (
        _COND_SKILL, _COND_INHERIT_CHARA, _COND_FAN_NUM, _COND_RACE_HISTORY)
    if known and not v2:
        return _condition_met(chara, ctype, v1)
    rules = config.get("transfer_extra_conditions", {})
    rule = rules.get(str(ctype)) if isinstance(rules, dict) else None
    if not isinstance(rule, dict) or not isinstance(rule.get("field"), str):
        return False
    value = chara.get(rule["field"])
    if type(value) is not int:
        return False
    op = rule.get("op")
    if op == "range":
        return v1 <= value <= v2
    if v2:
        return False
    if op == "gte":
        return value >= v1
    if op == "eq":
        return value == v1
    if op == "lte":
        return value <= v1
    return False


def _achieved_rank(detail_row, chara: dict) -> int:
    """TransferEventDefine.RewardRank: 1 (Premium/Max) when every DEFINED
    condition is met, 3 (Regular/Min) when none are, 2 (Special) for partial
    credit. A detail with zero defined conditions trivially maxes out."""
    total = met = 0
    for i in range(1, 6):
        ctype = detail_row[f"condition{i}_type"] or 0
        if not ctype:
            continue
        total += 1
        v2 = detail_row[f"condition{i}_value2"] if f"condition{i}_value2" in detail_row.keys() else 0
        if _slot_met(chara, ctype, detail_row[f"condition{i}_value1"] or 0, v2 or 0):
            met += 1
    if total == 0 or met == total:
        return 1
    if met == 0:
        return 3
    return 2


def _piece_id_for_card(card_id: int) -> int:
    """Same lookup daily_races.py's own _piece_id_for_card performs (no
    shared helper exists in this codebase)."""
    row = master_data.query_one("SELECT get_piece_id FROM card_data WHERE id=?", (card_id,))
    return row["get_piece_id"] if row and row["get_piece_id"] else card_id


def _resolve_reward_item(row, chara: dict) -> tuple[int, int, int]:
    """(item_type, item_id, item_num). item_category=102 (piece) rows with
    item_id=0 in transfer_event_reward -- confirmed real, not a data gap --
    read as "a piece of the card being traded in": a pity-refund convention,
    since the submitted trained_chara itself is otherwise gone for good."""
    cat, iid, num = row["item_category"], row["item_id"], row["item_num"]
    if cat == _ITEM_TYPE_PIECE and not iid:
        iid = _piece_id_for_card(chara.get("card_id"))
    return cat, iid, num


def _reward_array_for(detail_row, chara: dict) -> list:
    rank = _achieved_rank(detail_row, chara)
    out = []
    for r in _reward_rows(detail_row["transfer_detail_id"], rank):
        cat, iid, num = _resolve_reward_item(r, chara)
        out.append({"item_type": cat, "item_id": iid, "item_num": num})
    return out


# =============================================================== reward ====

def _empty_summary() -> dict:
    return {"add_item_list": [], "add_piece_list": [], "add_fcoin": 0}


_ITEM_TYPE_CARAT = 90
_ITEM_TYPE_PIECE = 102


def _grant(full_state: dict, category: int, item_id: int, num: int, summary: dict) -> None:
    """Mirrors daily_races.py's own _grant (no shared helper exists in this
    codebase -- every feature that grants rewards keeps its own copy)."""
    if not item_id or num <= 0:
        return
    if category == _ITEM_TYPE_CARAT:
        wallet = full_state.setdefault("coin_info_state", {"fcoin": 0, "coin": 0})
        before = wallet.get("fcoin") or 0
        actual = max(0, min(num, 2147483647 - before))
        wallet["fcoin"] = before + actual
        summary["add_fcoin"] += actual
    elif category == _ITEM_TYPE_PIECE:
        pieces = full_state.setdefault("piece_list_state", [])
        p = next((p for p in pieces if p.get("piece_id") == item_id), None)
        if p:
            p["piece_num"] = (p.get("piece_num") or 0) + num
        else:
            pieces.append({"piece_id": item_id, "piece_num": num})
        summary["add_piece_list"].append({"piece_id": item_id, "piece_num": num})
    else:
        before = shop._item_count(full_state, item_id)
        actual = shop._add_item(full_state, item_id, num) - before
        summary["add_item_list"].append({"item_id": item_id, "number": actual})


# ============================================================= endpoints ====

@registry.endpoint("transfer/index")
def handle_index(payload: dict) -> dict:
    viewer_id = payload["viewer_id"]
    event = _active_event()
    if not event:
        return _ok({"transfer_event_id": 0, "transfer_event_detail_array": []})

    full_state = state_store.get_state(viewer_id) or {}
    st = full_state.get(TRANSFER_STATE_KEY)
    if not isinstance(st, dict):
        st = {}
    roster = trained_chara._get_or_seed_roster(viewer_id)

    active_rows = _active_details(event["transfer_event_id"])
    detail_array = [{
        "transfer_detail_id": int(row["transfer_detail_id"]),
        "exists_trained_chara": bool(roster),
        "remaining_num": _remaining_num(row, st),
    } for row in active_rows]
    log.info(
        "transfer/index viewer=%s selected_event=%s force=%s detail_ids=%s remaining=%s",
        viewer_id, event["transfer_event_id"],
        bool(config.get("transfer_event_force", False)),
        [int(r["transfer_detail_id"]) for r in active_rows],
        [x["remaining_num"] for x in detail_array],
    )
    return _ok({"transfer_event_id": event["transfer_event_id"],
                "transfer_event_detail_array": detail_array})


def home_info(full_state: dict) -> dict | None:
    """Read-only TransferEventInfo snapshot for load/index Home."""
    event = _active_event()
    if not event:
        return None
    state = full_state if isinstance(full_state, dict) else {}
    transfer_state = state.get(TRANSFER_STATE_KEY)
    if not isinstance(transfer_state, dict):
        transfer_state = {}
    roster = state.get(trained_chara.ROSTER_KEY)
    if not isinstance(roster, list):
        roster = []
    details = _home_detail_info(int(event["transfer_event_id"]), transfer_state, roster)
    return {
        "transfer_event_id": int(event["transfer_event_id"]),
        "transfer_event_home_detail_info": details,
    }


def transfer_event_info(viewer_id) -> dict | None:
    """TransferEventInfo snapshot embedded by other endpoints."""
    event = _active_event()
    if not event:
        return None
    full_state = state_store.get_state(viewer_id) or {}
    transfer_state = full_state.get(TRANSFER_STATE_KEY)
    if not isinstance(transfer_state, dict):
        transfer_state = {}
    roster = full_state.get(trained_chara.ROSTER_KEY)
    if not isinstance(roster, list):
        roster = trained_chara._get_or_seed_roster(viewer_id)
    return {
        "transfer_event_id": int(event["transfer_event_id"]),
        "transfer_event_home_detail_info": _home_detail_info(
            int(event["transfer_event_id"]), transfer_state, roster),
    }


@registry.endpoint("transfer/detail")
def handle_detail(payload: dict) -> dict:
    viewer_id = payload["viewer_id"]
    detail_id = payload.get("transfer_detail_id")
    requested_event_id = payload.get("transfer_event_id")
    if type(detail_id) is not int or type(requested_event_id) is not int:
        return _refuse()
    event = _active_event()
    row = _detail_row(detail_id)
    if (not event or not row
            or int(event["transfer_event_id"]) != int(requested_event_id or 0)
            or int(row["transfer_event_id"]) != int(event["transfer_event_id"])
            or int(detail_id or 0) not in {
                int(r["transfer_detail_id"])
                for r in _active_details(event["transfer_event_id"])
            }):
        log.warning(
            "transfer/detail refused viewer=%s event=%s detail=%s active_event=%s",
            viewer_id, requested_event_id, detail_id,
            int(event["transfer_event_id"]) if event else None,
        )
        return _refuse()

    roster = trained_chara._get_or_seed_roster(viewer_id)
    eligible_roster = [chara for chara in roster if _is_eligible(row, chara)]
    reward_info = [
        {"reward_array": _reward_array_for(row, chara),
         "trained_chara_id": chara.get("trained_chara_id")}
        for chara in eligible_roster
    ]
    log.info(
        "transfer/detail eligibility viewer=%s event=%s detail=%s roster=%s eligible=%s",
        viewer_id, requested_event_id, detail_id, len(roster),
        [c.get("trained_chara_id") for c in eligible_roster],
    )
    return _ok({
        "transfer_event_reward_info": reward_info,
        "room_match_entry_chara_id_array": [],   # RoomMatch doesn't exist yet
    })


@registry.endpoint("transfer/exec_multi")
def handle_exec_multi(payload: dict) -> dict:
    viewer_id = payload["viewer_id"]
    requested_event_id = payload.get("transfer_event_id")
    detail_id = payload.get("transfer_detail_id")
    ids = payload.get("trained_chara_ids")
    if (not isinstance(ids, list) or not ids
            or any(type(i) is not int or i <= 0 for i in ids)
            or type(requested_event_id) is not int or type(detail_id) is not int
            or len(set(ids)) != len(ids)):
        return _refuse()

    event = _active_event()
    row = _detail_row(detail_id)
    if (not event or not row
            or int(event["transfer_event_id"]) != int(requested_event_id or 0)
            or int(row["transfer_event_id"]) != int(event["transfer_event_id"])
            or int(detail_id or 0) not in {
                int(r["transfer_detail_id"])
                for r in _active_details(event["transfer_event_id"])
            }):
        return _refuse()

    full_state = state_store.get_state(viewer_id) or {}
    st = _transfer_state(full_state)
    used = _submitted_count(st, int(detail_id))
    limit = max(0, int(row["limited_type"] or 0))
    if limit <= 0 or used + len(ids) > limit:
        log.warning(
            "transfer/exec_multi quota refused viewer=%s event=%s detail=%s used=%s requested=%s limit=%s",
            viewer_id, requested_event_id, detail_id, used, len(ids), limit,
        )
        return _refuse()

    roster = full_state.get(trained_chara.ROSTER_KEY)
    if roster is None:
        # Seed before loading mutable state; do not overwrite newly seeded rows.
        roster = trained_chara._get_or_seed_roster(viewer_id)
        full_state = state_store.get_state(viewer_id) or {}
        st = _transfer_state(full_state)
        used = _submitted_count(st, int(detail_id))
        if used + len(ids) > limit:
            return _refuse()
    by_id = {c.get("trained_chara_id"): c for c in roster}
    if any(i not in by_id for i in ids):
        return _refuse()
    submitted = [by_id[i] for i in ids]
    ineligible = [c.get("trained_chara_id") for c in submitted
                  if not _is_eligible(row, c)]
    if ineligible:
        log.warning(
            "transfer/exec_multi refused ineligible Umas viewer=%s detail=%s trained_chara_ids=%s",
            viewer_id, detail_id, ineligible,
        )
        return _refuse()

    # Never consume a trained Uma when this detail has no reward row for the
    # rank it actually achieved. The real master can contain only rank-1 reward
    # rows for a detail; non-qualifying horses previously got silently deleted
    # with an empty reward_summary_info. transfer/detail already previews this.
    ranked_rewards = []
    for chara in submitted:
        rank = _achieved_rank(row, chara)
        rewards = _reward_rows(detail_id, rank)
        if not rewards:
            log.warning(
                "transfer/exec_multi refused no-reward submission viewer=%s detail=%s trained_chara=%s rank=%s",
                viewer_id, detail_id, chara.get("trained_chara_id"), rank,
            )
            return _refuse()
        ranked_rewards.append((rank, chara, rewards))

    summary = _empty_summary()
    best_rank = 3
    for rank, chara, rewards in ranked_rewards:
        best_rank = min(best_rank, rank)
        for reward in rewards:
            cat, iid, num = _resolve_reward_item(reward, chara)
            _grant(full_state, cat, iid, num, summary)

    submitted_ids = {c.get("trained_chara_id") for c in submitted}
    archive_directory.retire(full_state, roster, submitted_ids)
    full_state[trained_chara.ROSTER_KEY] = [
        c for c in roster if c.get("trained_chara_id") not in submitted_ids]

    now = patch._servertime()
    st[str(detail_id)] = {"count": used + len(submitted), "last_submit_at": now}
    full_state[TRANSFER_STATE_KEY] = st
    state_store.save_state(viewer_id, full_state)

    remaining_roster = full_state[trained_chara.ROSTER_KEY]
    home_details = _home_detail_info(
        int(event["transfer_event_id"]), st, remaining_roster)
    log.info(
        "transfer/exec_multi success viewer=%s event=%s detail=%s submitted=%s count=%s/%s remaining=%s",
        viewer_id, event["transfer_event_id"], detail_id, sorted(submitted_ids),
        used + len(submitted), limit, [x["remaining_num"] for x in home_details],
    )
    return _ok({
        "rank": best_rank,
        "reward_summary_info": summary,
        "trained_chara_array": copy.deepcopy(remaining_roster),
        "transfer_event_info": {
            "transfer_event_id": int(event["transfer_event_id"]),
            "transfer_event_home_detail_info": home_details,
        },
    })
