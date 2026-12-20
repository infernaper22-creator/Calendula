"""idle_single_mode/* -- Independent Career Training.

The client supplies a trainee, deck, policy and optional race agenda, then
returns later to collect the result. The Career itself is advanced server-side
through the same handlers used by interactive Career. No max-stat, all-skills
or fabricated-race-history shortcut is used.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import time
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import accounts, config, custom_support, idle_jobs, master_data
from .. import region
from .. import state as state_store
from . import independent_training_controller, registry, single_mode_team, stamina
from ..result_codes import ResultCode, refuse

log = logging.getLogger("uma-server")

# Persisted while an idle run is "in flight" (park/resume-safe -- see the
# _CAREER_STATE_KEYS() entry added in single_mode_team.py). Cleared for free
# whenever the career itself is cleared (finish/give-up/new start).
IDLE_RUN_KEY = "idle_single_mode_run"

# NOT a per-career key -- this is a standing "remember my last idle settings"
# preference, like a real account would show on the next pre_start screen.
IDLE_LAST_START_INFO_KEY = "idle_single_mode_last_start_info"

# The time zone the client parses start_time/end_time in. Global reads them
# as UTC (see handle_start); the JP client reads every server time string as
# JST (TimeUtil.ToLocalDateTimeFromJstString), so UTC strings there put the
# countdown 9 hours in the future -- same bug jobs.py hit.
_CLIENT_TZ = (timezone(timedelta(hours=9)) if region.PROCESS_REGION == "jp"
              else timezone.utc)
_TIME_FMT = "%Y-%m-%d %H:%M:%S"


def _time_str(ts: float) -> str:
    tz = timezone(timedelta(hours=9)) if region.CURRENT_REGION.get() == "jp" else timezone.utc
    return datetime.fromtimestamp(ts, tz).strftime(_TIME_FMT)


def _account_reward_snapshot(viewer_id) -> dict:
    """Seed the same account containers load/index uses, then store compact baselines."""
    try:
        from . import collection, load
        seeds = load._load_seed()
        selected = {k: seeds[k] for k in collection.DYNAMIC_CONTAINERS if k in seeds}
        collection.get_or_seed_many(viewer_id, selected)
    except Exception:
        log.exception("idle_single_mode: could not seed reward containers before simulation")
    full = state_store.get_state(viewer_id) or {}

    def counts(rows, id_key, count_key):
        out = {}
        for row in rows or []:
            if isinstance(row, dict):
                ident = int(row.get(id_key) or 0)
                count = int(row.get(count_key) or 0)
                if ident:
                    out[ident] = count
            elif isinstance(row, int):
                out[int(row)] = 1
        return out

    def ids(rows, id_key):
        out = set()
        for row in rows or []:
            ident = row.get(id_key) if isinstance(row, dict) else row
            try:
                if int(ident or 0):
                    out.add(int(ident))
            except (TypeError, ValueError):
                continue
        return sorted(out)

    return {
        "items": counts(full.get("item_list_state"), "item_id", "number"),
        "pieces": counts(full.get("piece_list_state"), "piece_id", "piece_num"),
        "cards": ids(full.get("card_collection"), "card_id"),
        "support_cards": ids(full.get("support_card_collection"), "support_card_id"),
        "charas": ids(full.get("chara_collection"), "chara_id"),
        "cloths": ids(full.get("cloth_list_state"), "cloth_id"),
        "music": ids(full.get("music_list_state"), "music_id"),
        "fcoin": int((full.get("coin_info_state") or {}).get("fcoin") or 0),
    }


def _account_reward_summary(full_state: dict, snapshot: dict, fan_gain: int) -> dict:
    """Return only account rewards actually credited during the simulated run."""
    snapshot = snapshot or {}

    def baseline_counts(key):
        # Account snapshots pass through JSON persistence, which converts
        # integer keys to strings. Comparing int IDs to str keys treated the
        # whole wallet/inventory as new rewards on every idle result.
        return {int(k): int(v) for k,v in (snapshot.get(key) or {}).items()}

    def counts(rows, id_key, count_key):
        out = {}
        for row in rows or []:
            if isinstance(row, dict):
                ident = int(row.get(id_key) or 0)
                if ident:
                    out[ident] = int(row.get(count_key) or 0)
        return out

    def new_rows(rows, id_key, before):
        out = []
        for row in rows or []:
            ident = row.get(id_key) if isinstance(row, dict) else row
            try:
                ident = int(ident or 0)
            except (TypeError, ValueError):
                continue
            if ident and ident not in set(before or []):
                out.append(copy.deepcopy(row) if isinstance(row, dict) else row)
        return out

    items_now = counts(full_state.get("item_list_state"), "item_id", "number")
    pieces_now = counts(full_state.get("piece_list_state"), "piece_id", "piece_num")
    items_before, pieces_before = baseline_counts("items"), baseline_counts("pieces")
    # Old runs without a recorded baseline cannot prove account grants.
    item_delta = [{"item_id": ident, "number": count - items_before.get(ident, 0)}
                  for ident, count in sorted(items_now.items())
                  if count > items_before.get(ident, 0)] if "items" in snapshot else []
    piece_delta = [{"piece_id": ident, "piece_num": count - pieces_before.get(ident, 0)}
                   for ident, count in sorted(pieces_now.items())
                   if count > pieces_before.get(ident, 0)] if "pieces" in snapshot else []
    wallet = full_state.get("coin_info_state") or {}
    fcoin_delta = (max(0, int(wallet.get("fcoin") or 0) - int(snapshot.get("fcoin") or 0))
                   if "fcoin" in snapshot else 0)

    def additions(state_key, id_key, baseline_key):
        if baseline_key not in snapshot:
            return []
        return new_rows(full_state.get(state_key), id_key, snapshot[baseline_key])
    return {
        "add_item_list": item_delta,
        "add_piece_list": piece_delta,
        "add_card_list": additions("card_collection", "card_id", "cards"),
        "add_card_bonus_info": None,
        "add_support_card_list": additions("support_card_collection", "support_card_id", "support_cards"),
        "add_support_card_num_array": [],
        "add_honor_list": [],
        "add_chara_list": additions("chara_collection", "chara_id", "charas"),
        "add_cloth_list": additions("cloth_list_state", "cloth_id", "cloths"),
        "add_music_list": additions("music_list_state", "music_id", "music"),
        "add_story_id_array": [],
        "add_fcoin": fcoin_delta,
        "add_present_num": 0,
        "add_total_fan": fan_gain,
        "new_chara_profile_array": [],
        "force_update_honor_id": 0,
    }


_DEFAULT_START_INFO = {
    "training_policy_ground_type": 1,
    "training_policy_param_rate_set_id": 3,
    "priority_skill_array": [],
}

# Real ~50 minutes -> a private-server-cheat ~10 seconds. Configurable via
# client_config.json's "idle_single_mode_seconds" for anyone who wants the
# genuine wait back.
_IDLE_READY_SECONDS_DEFAULT = 10
_READY_TOLERANCE_SECONDS = 2.0      # see _build_result's comment

# Copied out of the (now gitignored) captures/ corpus into server/fixtures/ so
# this stays available on a fresh checkout. Original path:
# captures/20260818_122351/0027_idle_single_mode_pre_start.json
_PRE_START_CAPTURE = (Path(__file__).resolve().parents[2] / "fixtures"
                     / "captures" / "20260818_122351"
                     / "0027_idle_single_mode_pre_start.json")


def _idle_ready_seconds() -> float:
    return float(config.get("idle_single_mode_seconds", _IDLE_READY_SECONDS_DEFAULT) or 0)


@functools.lru_cache(maxsize=1)
def _default_reserved_race_info() -> dict:
    """The deck-agenda picker (deck_num 1..8, 'Agenda N') -- static preset
    race schedules, not derived from anything player-specific (verified: the
    same 8 agendas, unrelated to this account's own deck, in the one real
    capture we have). Replayed verbatim from that capture rather than
    reimplementing a preset-generation system neither this server nor its
    master.mdb currently has a source for. Falls back to an empty single
    deck if the capture isn't present on this checkout."""
    try:
        doc = json.loads(_PRE_START_CAPTURE.read_text(encoding="utf-8"))
        return copy.deepcopy(doc["response"]["data"]["reserved_race_info"])
    except Exception:
        log.warning("idle_single_mode: pre_start capture missing at %s -- "
                    "serving an empty deck agenda", _PRE_START_CAPTURE)
        return {"default_deck_num": 0, "needs_default_confirm": 0,
                "reserved_race_array": []}


def _envelope(data: dict | None = None) -> dict:
    base = {"response_code": 1, "data_headers": {"result_code": 1, "notifications": {}}}
    if data is not None:
        base["data"] = data
    return base


def _refuse(code: int = ResultCode.PARAM_ERROR) -> dict:
    """result_code 205 (PARAM_ERROR) -- what /end and /check_progress_log
    genuinely answer while the timer is still running, confirmed against
    AutoIndependentCareer's own aic/independent.py (an independent client
    of this SAME real endpoint, written against the actual Cygames server):
    its check_progress_log() docstring states outright "while the timer is
    still running there is no progress log yet and the server answers 205".
    Previously this module answered a bare response_code=1 success with no
    'data' key instead -- this project's OWN main.py has already hit this
    exact class of bug once before (see _REFUSE's comment there): serving a
    success envelope where the real server would refuse corrupts client
    state instead of being cleanly retried, which is exactly what user-
    reported 2026-08-19 "whenever it hits 0, it just softlocks me" looks
    like -- the eventual real /end call, once ready, was being preceded by
    however many polls the client made in between that each got a
    malformed 'success', which downstream state the finish flow choked on."""
    return refuse(code)


# ------------------------------------------------------------ skill grants --

# ------------------------------------------------------------- endpoints ----

@registry.endpoint("idle_single_mode/pre_start")
def handle_pre_start(payload: dict) -> dict:
    """idle_single_mode/pre_start -- the deck-agenda + 'last settings' screen
    shown before starting a run. See _default_reserved_race_info's docstring
    for the agenda list; last_idle_single_mode_start_info is this viewer's
    own last real idle start (genuinely remembered, not the fixture's frozen
    values) once they've started at least one."""
    viewer_id = payload["viewer_id"]
    full_state = state_store.get_state(viewer_id) or {}
    last = full_state.get(IDLE_LAST_START_INFO_KEY) or _DEFAULT_START_INFO
    return _envelope({
        # _reserved_race_info, not the raw capture: an agenda the player saved
        # through idle_single_mode/multi_race_reserve_deck has to show up here,
        # or the save is invisible on the very screen that made it.
        "reserved_race_info": _reserved_race_info(full_state),
        "last_idle_single_mode_start_info": copy.deepcopy(last),
    })


def _progress_response(viewer_id, run: dict) -> dict:
    """Rebuild the progress_info returned by /start, including on retries."""
    full_state = state_store.get_state(viewer_id) or {}
    return _envelope({
        "progress_info": {
            "chara_info": copy.deepcopy(run.get("start_chara_info") or {}),
            "start_time": run.get("start_time") or "",
            "end_time": run.get("end_time") or "",
            "dress_id": 0,
        },
        "tp_info": dict(stamina.TP.read(full_state)),
        "user_item_array": [],
        "mission_list": [],
        "story_event_mission_list": [],
        "story_event_chara_bonus_list": [],
        "add_trained_chara_array": [],
    })


def _simulate_and_finish(viewer_id, start_info: dict, progress=None) -> None:
    """Called only against isolated state; exceptions discard the entire run."""
    simulation_result = independent_training_controller.simulate(
        viewer_id, copy.deepcopy(start_info), progress_callback=progress)
    completed_at = time.time()
    full_state = state_store.get_state(viewer_id) or {}
    run = full_state.get(IDLE_RUN_KEY) or {}
    target_ready_at = float(run.get("ready_at") or completed_at)
    run.update({
        "simulation_active": False,
        "simulation_complete": True,
        "simulation_failed": False,
        "simulation_error": None,
        "simulation_result": copy.deepcopy(simulation_result),
        "simulation_completed_at": completed_at,
        "ready_at": max(target_ready_at, completed_at),
    })
    # Freeze the account delta at completion; subsequent mail/shop
    # actions while a completed run waits for collection are not part
    # of its reward summary. This is display-only, not another grant.
    career = full_state.get(single_mode_team.STATE_KEY) or {}
    ci = (career.get("data") or {}).get("chara_info") or {}
    start_ci = run.get("start_chara_info") or {}
    if ci:
        fan_gain = max(0, int(ci.get("fans") or 0) - int(start_ci.get("fans") or 0))
        run["account_reward_summary"] = _account_reward_summary(
            full_state, run.get("account_reward_snapshot") or {}, fan_gain)
    full_state[IDLE_RUN_KEY] = run
    state_store.save_state(viewer_id, full_state)
    log.info("idle_single_mode: Career simulation completed for viewer %s "
             "(scenario=%s, actions=%s, turn=%s)",
             viewer_id, (run.get("start_chara") or {}).get("scenario_id", "from-career"),
             simulation_result.get("actions"), simulation_result.get("turn"))



@registry.endpoint("idle_single_mode/start")
def handle_start(payload: dict) -> dict:
    """Atomically persist the initial Career, TP charge and queue record."""
    viewer_id = payload["viewer_id"]
    with accounts.viewer_lock(viewer_id):
        baseline = state_store.snapshot_rows(viewer_id)
        with state_store.isolated(viewer_id, baseline) as staged:
            response = _prepare_start(payload)
        if response.get("data_headers", {}).get("result_code") != 1:
            return response
        if state_store.commit_rows(viewer_id, baseline, staged):
            return _refuse()
        run = state_store.load_lazy_key(viewer_id, IDLE_RUN_KEY) or {}
        if idle_jobs.active(run) and run.get("job_id"):
            idle_jobs.submit(viewer_id, run["job_id"])
        return response


def _prepare_start(payload):
    viewer_id = payload["viewer_id"]
    common = payload.get("single_mode_start_request_common") or {}
    start_chara = common.get("start_chara") or {}
    start_info = payload.get("start_info") or {}

    existing_state = state_store.get_state(viewer_id) or {}
    existing_run = existing_state.get(IDLE_RUN_KEY)
    existing_career = existing_state.get(single_mode_team.STATE_KEY)
    if (isinstance(existing_run, dict) and isinstance(existing_career, dict)
            and existing_run.get("start_time")):
        if existing_run.get("simulation_failed"):
            log.warning("idle_single_mode: refusing retry for failed run viewer=%s error=%s",
                        viewer_id, existing_run.get("simulation_error"))
            return _refuse()
        log.info("idle_single_mode: duplicate start reused existing run viewer=%s complete=%s",
                 viewer_id, bool(existing_run.get("simulation_complete")))
        return _progress_response(viewer_id, existing_run)

    # Never convert a manual Career (or an orphaned checkpoint) into an
    # automatic job. Only the exact existing idle job may be resumed above.
    if isinstance(existing_career, dict) or isinstance(existing_run, dict):
        return _refuse()
    if not idle_jobs.can_accept():
        return _refuse()
    started = single_mode_team.handle_start({"viewer_id": viewer_id, "start_chara": start_chara})
    if isinstance(started, dict) and (started.get("data_headers") or {}).get("result_code", 1) != 1:
        return started
    full_state = state_store.get_state(viewer_id) or {}
    career = full_state.get(single_mode_team.STATE_KEY)
    if not isinstance(career, dict):
        return _envelope({})

    turn1_chara_info = copy.deepcopy(career["data"]["chara_info"])
    account_snapshot = _account_reward_snapshot(viewer_id)
    full_state = state_store.get_state(viewer_id) or {}
    started_at = time.time()
    start_time = _time_str(started_at)
    ready_at = started_at + _idle_ready_seconds()
    end_time = _time_str(ready_at)
    pack = custom_support.CURRENT_PACK.get()
    base = master_data.MASTER_MDB_PATH.stat() if not pack else None
    full_state[IDLE_RUN_KEY] = {
        "job_id": uuid4().hex,
        "job_viewer": str(viewer_id),
        "job_region": region.CURRENT_REGION.get(),
        "master_pack": pack,
        "base_master": [base.st_size, base.st_mtime_ns] if base else None,
        "queued_at": started_at,
        "simulation_active": True,
        "simulation_complete": False,
        "simulation_failed": False,
        "consecutive_races": 0,
        "start_time": start_time,
        "end_time": end_time,
        "ready_at": ready_at,
        "start_chara_info": copy.deepcopy(turn1_chara_info),
        "account_reward_snapshot": account_snapshot,
        "start_info": copy.deepcopy(start_info),
        "start_chara": copy.deepcopy(start_chara),
    }
    full_state[IDLE_LAST_START_INFO_KEY] = {
        "training_policy_ground_type": start_info.get(
            "training_policy_ground_type", _DEFAULT_START_INFO["training_policy_ground_type"]),
        "training_policy_param_rate_set_id": start_info.get(
            "training_policy_param_rate_set_id",
            _DEFAULT_START_INFO["training_policy_param_rate_set_id"]),
        "priority_skill_array": copy.deepcopy(start_info.get("priority_skill_array") or []),
    }
    if not stamina.spend_career_tp(viewer_id, full_state, start_chara, common.get("use_tp")):
        return _refuse()
    if pack:
        full_state["_custom_support_pack"] = pack
    tp_state = stamina.TP.read(full_state)
    state_store.save_state(viewer_id, full_state)

    log.info("idle_single_mode: start accepted viewer=%s; simulation dispatched "
             "to background worker (end_time=%s)", viewer_id, end_time)
    return _envelope({
        "progress_info": {
            "chara_info": turn1_chara_info,
            "start_time": start_time,
            "end_time": end_time,
            "dress_id": 0,
        },
        "tp_info": dict(tp_state),
        "user_item_array": [],
        "mission_list": [],
        "story_event_mission_list": [],
        "story_event_chara_bonus_list": [],
        "add_trained_chara_array": [],
    })


def _idle_race_history(history: list) -> list:
    """Idle progress entries wrap the ordinary Career race record.

    The shipped official JP idle/end schema confirms the nested
    race_history, race_reward_info and lose_tips_id fields (unlike
    single_mode/load). The result card uses the actual committed reward
    when recorded by the simulator; old saved runs have no detailed card,
    so leave unknown reward fields empty rather than rerolling drops.
    """
    result = []
    for row in history:
        if not isinstance(row, dict):
            continue
        wire = {key: int(row.get(key) or 0)
                for key in single_mode_team._WIRE_RACE_HISTORY_FIELDS}
        actual = row.get("idle_race_reward_info") or {}
        # Explicit wire fields only: no private facts, no rerolled rewards.
        info = {
            "result_rank": wire["result_rank"],
            "result_time": int(actual.get("result_time") or 0),
            "gained_fans": int(actual.get("gained_fans") or 0),
        }
        for key in ("race_reward", "race_reward_bonus", "race_reward_limit",
                    "race_reward_plus_bonus", "race_reward_bonus_win",
                    "campaign_id_array", "subscription_effect_id_array"):
            info[key] = copy.deepcopy(actual.get(key) or [])
        result.append({"race_history": wire, "race_reward_info": info,
                       "lose_tips_id": int(row.get("idle_lose_tips_id") or 0)})
    return result


def _build_result(viewer_id) -> dict | None:
    """Shared by check_progress_log and end: None while the run isn't ready
    yet, else the {progress_log_info, end_info} payload. Idempotent -- doesn't
    touch IDLE_RUN_KEY/STATE_KEY, so either endpoint can be polled
    repeatedly once ready without side effects; the client's own next
    calls, single_mode_live/factor_select then single_mode_live/finish
    (both real, unmodified handlers; see main._install_scenario_routes),
    are what actually consume/clear the career."""
    full_state = state_store.get_state(viewer_id) or {}
    run = full_state.get(IDLE_RUN_KEY)
    career = full_state.get(single_mode_team.STATE_KEY)
    if not run or not isinstance(career, dict) or not run.get("simulation_complete"):
        return None
    # A few seconds of slack: the client's own local countdown (driven by
    # the end_time string /start handed it) and our ready_at (an epoch
    # computed a moment earlier/independently) can drift apart by a couple
    # seconds -- request latency, clock granularity, whatever -- and a call
    # landing a hair before ready_at got hard-refused (205) instead. On the
    # real ~50-minute timer that's noise; on this server's 10s cheat timer
    # it's a meaningfully large fraction of the whole wait, and user-
    # reported 2026-08-19 ("Why am I getting a 205 connection error when
    # timer ends?") is consistent with exactly that gap being hit right as
    # the client's own countdown reached zero.
    if time.time() < float(run.get("ready_at") or 0) - _READY_TOLERANCE_SECONDS:
        return None

    ci = copy.deepcopy(career["data"]["chara_info"])
    start_ci = run.get("start_chara_info") or {}

    def _gain_block() -> dict:
        def signed(key):
            delta = int(ci.get(key) or 0) - int(start_ci.get(key) or 0)
            return {"sign": 1 if delta > 0 else (-1 if delta < 0 else 0),
                    "value": abs(delta)}

        tip_before = {(int(t.get("group_id") or 0), int(t.get("rarity") or 0)):
                      int(t.get("level") or 0) for t in start_ci.get("skill_tips_array") or []}
        tip_after = {(int(t.get("group_id") or 0), int(t.get("rarity") or 0)):
                     int(t.get("level") or 0) for t in ci.get("skill_tips_array") or []}
        tips = [{"group_id": group, "rarity": rarity, "level": level - tip_before.get((group, rarity), 0)}
                for (group, rarity), level in sorted(tip_after.items())
                if level > tip_before.get((group, rarity), 0)]
        block = {stat: signed(stat) for stat in ("speed", "stamina", "power", "wiz", "guts")}
        for key in ("max_speed", "max_stamina", "max_power", "max_wiz", "max_guts",
                    "proper_distance_short", "proper_distance_mile", "proper_distance_middle",
                    "proper_distance_long", "proper_running_style_nige", "proper_running_style_senko",
                    "proper_running_style_sashi", "proper_running_style_oikomi",
                    "proper_ground_turf", "proper_ground_dirt"):
            block[key] = int(ci.get(key) or 0) - int(start_ci.get(key) or 0)
        # Only the five basic stats are signed-value STRUCTS; skill_point
        # is a signed integer (the shipped idle/end schema has t=int).
        # A two-field map starts with 0x82, precisely the reported
        # code:130 format:fixmap deserialization error.
        block["skill_point"] = int(ci.get("skill_point") or 0) - int(start_ci.get("skill_point") or 0)
        block["skill_tips_array"] = tips
        return block

    before_skills = {int(x.get("skill_id") or 0) for x in start_ci.get("skill_array") or []}
    gained_skills = sorted({int(x.get("skill_id") or 0) for x in ci.get("skill_array") or []}
                           - before_skills)
    career_history = career["data"].get("race_history") or []
    history = _idle_race_history(career_history)
    try:
        win_saddles = single_mode_team.trained_chara._win_saddles_from_results(career_history)
    except Exception:
        log.debug("idle_single_mode: could not derive win saddle list", exc_info=True)
        win_saddles = []
    start_fans = int(start_ci.get("fans") or 0)
    fan_gain = max(0, int(ci.get("fans") or 0) - start_fans)
    zero = {"sign": 0, "value": 0}
    zero_block = {
        "speed": dict(zero), "stamina": dict(zero), "power": dict(zero),
        "wiz": dict(zero), "guts": dict(zero),
        "max_speed": 0, "max_stamina": 0, "max_power": 0, "max_wiz": 0, "max_guts": 0,
        "proper_distance_short": 0, "proper_distance_mile": 0,
        "proper_distance_middle": 0, "proper_distance_long": 0,
        "proper_running_style_nige": 0, "proper_running_style_senko": 0,
        "proper_running_style_sashi": 0, "proper_running_style_oikomi": 0,
        "proper_ground_turf": 0, "proper_ground_dirt": 0,
        "skill_point": 0, "skill_tips_array": [],
    }

    return {
        "progress_log_info": {
            "chara_effect_log_array": [],
            "support_card_gain_info_array": [],
            "event_gain_info": _gain_block(),
            "succession_gain_info": zero_block,
            "succession_factor_gain_array": [],
            "race_history_array": history,
            "gain_skill_id_array": gained_skills,
            "total_skill_point": ci.get("skill_point", 0),
        },
        "end_info": {
            "chara_info": ci,
            "race_condition_array": [],
            "unchecked_event_array": [],
            "home_info": None,
            "win_saddle_id_array": win_saddles,
            "effected_factor_array": [],
            "race_start_info": None,
            "race_scenario": None,
            "add_trophy_info": None,
            "trophy_reward_info": None,
            "prev_chara_grade": career["data"].get("prev_chara_grade"),
            "race_add_reward_info": [],
            "reserved_race_info": None,
            "mission_list": [],
            "story_event_mission_list": [],
            "start_dress_info": [],
            "story_event_chara_bonus_list": [],
            "resume_factor_select": None,
            "race_random_program_array": [],
            "race_reward_limit_more_list": [],
            "skill_filter_setting_array": [],
            "reward_summary_info": (copy.deepcopy(run["account_reward_summary"])
                if isinstance(run.get("account_reward_summary"), dict)
                else _account_reward_summary(full_state, run.get("account_reward_snapshot") or {}, fan_gain)),
            "is_umaplan": False,
        },
    }


@registry.endpoint("idle_single_mode/check_progress_log")
def handle_check_progress_log(payload: dict) -> dict:
    """idle_single_mode/check_progress_log -- the finished run's log, valid
    ONLY after /end. AutoIndependentCareer's aic/independent.py (an
    independent real-server client) states this outright: "while the timer
    is still running there is no progress log yet and the server answers
    205" -- confirmed real ground truth, not a guess. See _refuse()."""
    result = _build_result(payload["viewer_id"])
    if result is not None:
        _log_result_shape(payload["viewer_id"], result, "check_progress_log")
        return _envelope(result)
    return _refuse()


@registry.endpoint("idle_single_mode/end")
def handle_end(payload: dict) -> dict:
    """idle_single_mode/end -- {} -> {progress_log_info, end_info} once the
    run is ready (see _build_result). Before then, refuses with result_code
    205 -- user-reported 2026-08-19, "whenever it hits 0, it just softlocks
    me": this endpoint was answering a bare response_code=1 SUCCESS with no
    'data' key while not-yet-ready, which is exactly the failure mode this
    project's own main.py._REFUSE comment already documents once before
    (serving success where the real server refuses corrupts client state
    rather than being cleanly retried). See _refuse()'s docstring for the
    real-server confirmation this should be 205, not a fake success."""
    result = _build_result(payload["viewer_id"])
    if result is not None:
        _log_result_shape(payload["viewer_id"], result, "end")
        return _envelope(result)
    full_state = state_store.get_state(payload["viewer_id"]) or {}
    run = full_state.get(IDLE_RUN_KEY) or {}
    log.warning("idle_single_mode: end not ready viewer=%s active=%s complete=%s failed=%s ready_at=%s",
                payload["viewer_id"], run.get("simulation_active"),
                run.get("simulation_complete"), run.get("simulation_failed"),
                run.get("ready_at"))
    return _refuse()


def _log_result_shape(viewer_id, result: dict, endpoint: str) -> None:
    """Record a compact wire-shape diagnostic without dumping account data."""
    progress = result.get("progress_log_info") or {}
    end = result.get("end_info") or {}
    ci = end.get("chara_info") or {}
    rewards = end.get("reward_summary_info") or {}
    log.debug("idle_single_mode: %s response built viewer=%s progress_fields=%s "
             "end_fields=%s chara_state=%s turn=%s race_history=%s reward_fields=%s",
             endpoint, viewer_id, sorted(progress), sorted(end), ci.get("state"),
             ci.get("turn"), len(progress.get("race_history_array") or []),
             sorted(rewards))


@registry.endpoint("idle_single_mode/result")
def handle_result(payload: dict) -> dict:
    """idle_single_mode/result -- dump.cs's IdleSingleModeResultRequest ->
    IdleSingleModeResultResponse.CommonResponse{progress_log_info, end_info},
    byte-identical field shape to /end's response, but a genuinely separate
    endpoint this module previously never implemented at all (fell through
    to main.py's NOOP_SUCCESS, a bare no-'data' envelope -- the same wrong-
    success-instead-of-refuse shape /end and check_progress_log had). Wired
    up as the likely resume-path call for "close the game... return... if
    it's ended you just go to the career finished screen"; refuses (205)
    the same way the other two do while not ready."""
    result = _build_result(payload["viewer_id"])
    return _envelope(result) if result is not None else _refuse()


# --------------------------------------------------------------------------
# dump.cs shapes:
#   IdleSingleModeStatusRequest {} -> {progress_info}
#     IdleSingleModeProgressInfo {chara_info, start_time, end_time}
#   IdleSingleModeMultiRaceReserveDeckRequest
#     {scenario_id, multi_race_reserve_deck} -> {reserved_race_info}


@registry.endpoint("idle_single_mode/status")
def handle_status(payload: dict) -> dict:
    """idle_single_mode/status -- "is a run going, and when does it land".

    The resume/poll read: the SAME progress_info /start returned, rebuilt from
    the stored run rather than remembered, so closing the game and coming back
    shows the real remaining time instead of a countdown that restarts.

    Refuses (205) when no run is in flight. That matches how this module's
    other three read endpoints behave when there is nothing to report, and is
    the shape this project has already established as correct for a
    not-yet/nothing-here idle response -- see handle_end's docstring for the
    live softlock that answering a bare success instead caused.

    start_time/end_time are the ones /start committed (_CLIENT_TZ strings, same
    format and the same reason -- see handle_start), not recomputed here: a
    second computation against a drifting clock is exactly what would make
    the resumed countdown disagree with the one already on screen.

    NOTE this reports a run in flight OR finished-but-not-yet-collected; it
    deliberately does not gate on ready_at. "Done, go collect it" is a status,
    and /end is the endpoint that decides whether the reward is unlockable."""
    viewer_id = payload["viewer_id"]
    full_state = state_store.get_state(viewer_id) or {}
    run = full_state.get(IDLE_RUN_KEY)
    career = full_state.get(single_mode_team.STATE_KEY)
    if not run or not isinstance(career, dict):
        return _refuse()

    start_time = run.get("start_time") or ""
    end_time = run.get("end_time")
    if not end_time:
        # Runs started before end_time was stored alongside start_time still
        # have ready_at, which is the same instant as an epoch -- derive from
        # that rather than refusing a legitimately live run.
        ready_at = float(run.get("ready_at") or 0)
        end_time = _time_str(ready_at) if ready_at else start_time

    return _envelope({"progress_info": {
        "chara_info": copy.deepcopy(career["data"]["chara_info"]),
        "start_time": start_time,
        "end_time": end_time,
        "dress_id": 0,
    }})


def _reserved_race_info(full_state: dict) -> dict:
    """The deck-agenda picker, with this account's own saved agendas overlaid
    on the captured defaults.

    _default_reserved_race_info() replays the one real capture verbatim, which
    is right for the CONTENT of Agenda 1..8 but wrong the moment the player
    saves over a slot -- the save would be invisible on the very next
    pre_start. Saves live account-level in single_mode_team's
    RESERVED_DECKS_KEY (the same store the interactive career's own
    multi_race_reserve writes), so the overlay here is what makes the two
    screens agree.

    Deck 0 is deliberately absent: it is the CURRENT career's live schedule,
    per-career state that an idle deck picker has no business showing.

    A region whose presets are not seeded from a capture (JP) builds the
    picker from this account's saves alone -- the Global capture replayed here
    is another account's schedule."""
    if single_mode_team._reserved_deck_profile()["fixture_dir"] is None:
        info = single_mode_team._reserved_race_info(full_state)
        info["reserved_race_array"] = [d for d in info["reserved_race_array"]
                                       if d.get("deck_num")]
        return info
    info = copy.deepcopy(_default_reserved_race_info())
    saved = full_state.get(single_mode_team.RESERVED_DECKS_KEY) or {}
    if not isinstance(saved, dict) or not saved:
        return info

    decks = info.get("reserved_race_array") or []
    by_num = {d.get("deck_num"): d for d in decks}
    for key, row in saved.items():
        if not isinstance(row, dict):
            continue
        num = int(key) if str(key).isdigit() else 0
        if num <= 0:
            continue
        deck = by_num.get(num)
        if deck is None:
            deck = {"deck_num": num, "deck_name": f"Agenda {num}", "race_array": []}
            decks.append(deck)
            by_num[num] = deck
        deck["deck_name"] = row.get("deck_name") or deck.get("deck_name")
        deck["race_array"] = copy.deepcopy(row.get("race_array") or [])
    decks.sort(key=lambda d: d.get("deck_num") or 0)
    info["reserved_race_array"] = decks
    return info


@registry.endpoint("idle_single_mode/multi_race_reserve_deck")
def handle_multi_race_reserve_deck(payload: dict) -> dict:
    """idle_single_mode/multi_race_reserve_deck -- save an agenda from the
    idle run's own deck picker.

    The nested `multi_race_reserve_deck` block is the same
    {deck_num, deck_name, add_race_array, cancel_race_array} payload the
    interactive career's single_mode/multi_race_reserve takes, so the write
    goes through THAT handler -- one implementation of the add/cancel delta
    and the account-level preset store, not a second one that drifts. Its own
    response is discarded; this endpoint's declared field is
    reserved_race_info (the whole picker), not reserved_race_array.

    `scenario_id` is accepted and ignored: agendas are account-level presets
    shared across scenarios (see single_mode_team._reserved_decks), not
    per-scenario state.

    Deck 0 is refused. Through this endpoint it would write the live career's
    schedule from a screen that is picking a preset for a run that has not
    started, and it is not what the picker offers."""
    viewer_id = payload["viewer_id"]
    req = payload.get("multi_race_reserve_deck")
    if not isinstance(req, dict):
        return _refuse()
    try:
        deck_num = int(req.get("deck_num") or 0)
    except (TypeError, ValueError):
        return _refuse()
    if deck_num <= 0:
        return _refuse()

    result = single_mode_team.handle_multi_race_reserve(
        {"viewer_id": viewer_id, "multi_race_reserve_deck": req})
    if (result.get("data_headers") or {}).get("result_code") != 1:
        return _refuse()

    full_state = state_store.get_state(viewer_id) or {}
    return _envelope({"reserved_race_info": _reserved_race_info(full_state)})
