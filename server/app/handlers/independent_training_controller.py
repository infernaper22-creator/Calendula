"""Server-side driver for Independent Training (idle Career).

The controller advances the persisted Career through the same handlers used
by the interactive client. It never writes stats, skills, race history or
rewards directly; those are produced by single_mode_team and the scenario
handlers. This first controller targets the Grand Masters (scenario 5) flow
used by the current Global server build. Unsupported client sub-flows fail
closed instead of manufacturing a completed trainee.
"""
from __future__ import annotations

import logging
import random

class _LazyModule:
    def __init__(self, loader):
        self._loader = loader
        self._module = None

    def __getattr__(self, name):
        if self._module is None:
            self._module = self._loader()
        return getattr(self._module, name)


def _load_smt():
    from . import single_mode_team
    return single_mode_team


def _load_state_store():
    from .. import state
    return state


def _load_career_events():
    from .. import career_events
    return career_events


def _load_venus_endpoints():
    from ..scenarios.venus import endpoints
    return endpoints


def _load_venus_impl():
    from ..scenarios.venus import impl
    return impl


def _load_unity_endpoints():
    from ..scenarios.unity_cup import endpoints
    return endpoints


def _load_unity_impl():
    from ..scenarios.unity_cup import impl
    return impl


def _load_live_endpoints():
    from ..scenarios.grand_live import endpoints
    return endpoints


def _load_live_impl():
    from ..scenarios.grand_live import impl
    return impl


def _load_trackblazer_shop():
    from ..scenarios.trackblazer import shop
    return shop


def _load_trackblazer_endpoints():
    from ..scenarios.trackblazer import endpoints
    return endpoints


def _load_trackblazer_impl():
    from ..scenarios.trackblazer import impl
    return impl


smt = _LazyModule(_load_smt)
state_store = _LazyModule(_load_state_store)
career_events = _LazyModule(_load_career_events)
venus_endpoints = _LazyModule(_load_venus_endpoints)
venus_impl = _LazyModule(_load_venus_impl)
unity_endpoints = _LazyModule(_load_unity_endpoints)
unity_impl = _LazyModule(_load_unity_impl)
live_endpoints = _LazyModule(_load_live_endpoints)
live_impl = _LazyModule(_load_live_impl)
trackblazer_shop = _LazyModule(_load_trackblazer_shop)
trackblazer_endpoints = _LazyModule(_load_trackblazer_endpoints)
trackblazer_impl = _LazyModule(_load_trackblazer_impl)

log = logging.getLogger("uma-server")

_STATS = {1: "speed", 2: "stamina", 3: "power", 4: "guts", 5: "wiz"}
_END_TURN = 78
_MAX_ACTIONS = 180
_MAX_EVENT_CHAIN = 40


class IndependentTrainingError(RuntimeError):
    pass


def _response_ok(response: dict) -> bool:
    if not isinstance(response, dict) or response.get("response_code") != 1:
        return False
    return int((response.get("data_headers") or {}).get("result_code", 1) or 1) == 1


def _data(response: dict) -> dict:
    value = (response or {}).get("data")
    return value if isinstance(value, dict) else {}


def _career_is_over(chara_info: dict) -> bool:
    """The shared Career completion flag is state=3 in Global scenarios 1-5."""
    return int((chara_info or {}).get("state") or 0) == 3


def _career(viewer_id):
    full = state_store.get_state(viewer_id) or {}
    career = full.get(smt.STATE_KEY)
    if not isinstance(career, dict) or not isinstance(career.get("data"), dict):
        raise IndependentTrainingError("Career state disappeared during simulation")
    ci = career["data"].get("chara_info")
    if not isinstance(ci, dict):
        raise IndependentTrainingError("Career has no chara_info")
    return full, career, ci


def _invoke(viewer_id, suffix: str, handler, payload: dict) -> dict:
    """Run an internal Career call through dispatch's post-handler pipeline.

    Direct handler calls alone skip CURRENT_ENDPOINT, condition guards,
    sync_chara_info, scenario settle/attach, data-set replacement, held-turn
    handling, and story/archive hooks. The idle driver must preserve the same
    pipeline as a real API request or persisted Career state diverges from the
    response the client would receive.
    """
    full_state, career_state, career_info = _career(viewer_id)
    scenario = smt.scenarios.for_chara(career_info)
    endpoint = f"{scenario.endpoint_prefix}/{suffix}"
    token = smt.CURRENT_ENDPOINT.set(endpoint)
    try:
        smt.conditions.begin_request()
        response = handler(payload)
        try:
            from .. import custom_support
            custom_support.pin_career(endpoint, payload, response)
        except Exception:
            log.exception("Independent Training: custom-support pin failed at %s", endpoint)
        guards = smt.conditions.guard_report()
        data = response.get("data") if isinstance(response, dict) else None
        if guards and isinstance(data, dict):
            data["not_down_parameter_info"] = guards
        # Match dispatch's compatibility layer before state synchronization;
        # some Global client versions require response-shape normalization.
        try:
            from .. import dispatch
            response = dispatch._apply_version_compat(endpoint, response)
        except Exception:
            log.exception("Independent Training: version compatibility hook failed at %s", endpoint)
        response = smt.sync_chara_info(viewer_id, endpoint, response)
        if endpoint.startswith("single_mode"):
            try:
                from .. import concerts
                response = concerts.attach_story_songs(viewer_id, endpoint, response)
                # Simulated scenes are never viewed: do not unlock Archive events.
            except Exception:
                log.exception("Independent Training: story/archive hooks failed at %s", endpoint)
        return response
    finally:
        smt.CURRENT_ENDPOINT.reset(token)


# Practical local policy profiles. Global 1.36.0's captured pre_start request
# confirms that policy id 3 is the default, but neither master.mdb nor the
# available client metadata exposes the numeric enum mapping for the other
# labels. Keep that uncertainty explicit: 1=Stamina and 2=Sprint are this
# server's provisional assignments, not claims about Cygames' internal IDs.
# Values are relative priorities, not direct stat caps.
_POLICY_PROFILES = {
    1: {"speed": 20, "stamina": 30, "power": 20, "guts": 10, "wiz": 20},
    2: {"speed": 35, "stamina": 10, "power": 30, "guts": 10, "wiz": 15},
    3: {"speed": 20, "stamina": 20, "power": 20, "guts": 20, "wiz": 20},
}


def _policy_weights(policy_id: int) -> dict[str, float]:
    """Return normalized relative weights for the selected local profile.

    The default ID 3 is grounded in the Global pre_start capture. IDs 1 and 2
    are provisional local assignments until a request made with each UI option
    is captured. Unknown IDs safely use Balanced rather than blocking a Career.
    """
    try:
        selected = int(policy_id or 3)
    except (TypeError, ValueError):
        selected = 3
    profile = _POLICY_PROFILES.get(selected)
    if profile is None:
        log.warning("Independent Training: unknown policy id %s; using Balanced", selected)
        profile = _POLICY_PROFILES[3]
    mean = sum(profile.values()) / len(profile)
    return {stat: (float(profile[stat]) / mean if mean else 1.0)
            for stat in _STATS.values()}


def _stat_need_multipliers(chara_info: dict, weights: dict[str, float]) -> dict[str, float]:
    """Favor stats below the profile's desired share of the current total.

    The bounded multiplier prevents a low starting stat from dominating every
    turn and avoids treating the percentages as hard caps.
    """
    values = {}
    for stat in _STATS.values():
        try:
            values[stat] = max(0.0, float(chara_info.get(stat) or 0))
        except (TypeError, ValueError):
            values[stat] = 0.0
    total = sum(values.values())
    if total <= 0:
        return {stat: 1.0 for stat in _STATS.values()}
    target_total = sum(max(0.0, float(weights.get(stat, 1.0))) for stat in _STATS.values()) or 5.0
    multipliers = {}
    for stat, value in values.items():
        target_share = max(0.0, float(weights.get(stat, 1.0))) / target_total
        actual_share = value / total
        ratio = target_share / max(actual_share, 0.025)
        multipliers[stat] = max(0.65, min(1.50, ratio ** 0.5))
    return multipliers


def choose_action(home_info: dict, chara_info: dict, policy_id: int = 3) -> dict | None:
    """Choose an enabled Career action from the live home_info preview."""
    rows = [r for r in (home_info or {}).get("command_info_array") or ()
            if isinstance(r, dict) and int(r.get("is_enable", 1) or 0) == 1]
    if not rows:
        return None

    vital = int(chara_info.get("vital") or 0)
    rest = next((r for r in rows if int(r.get("command_type") or 0) == 7), None)
    outing = next((r for r in rows if int(r.get("command_type") or 0) == 3), None)
    if vital <= 25 and rest:
        return rest
    if vital <= 43 and outing:
        return outing

    weights = _policy_weights(policy_id)
    need = _stat_need_multipliers(chara_info, weights)
    training_rows = [r for r in rows if int(r.get("command_type") or 0) == 1]
    if training_rows:
        def score(row):
            total = 0.0
            for gain in row.get("params_inc_dec_info_array") or ():
                if not isinstance(gain, dict):
                    continue
                target = int(gain.get("target_type") or 0)
                value = float(gain.get("value") or 0)
                if target in _STATS:
                    stat = _STATS[target]
                    total += value * weights[stat] * need[stat]
                elif target == 30:       # skill points
                    total += value * 0.20
                elif target == 10:       # vital cost (negative in the preview)
                    total += value * 0.10
            total += 0.45 * len(row.get("training_partner_array") or ())
            total += 0.30 * len(row.get("tips_event_partner_array") or ())
            # Preview failure_rate is expressed as percentage points (0..100).
            total -= max(0.0, min(100.0, float(row.get("failure_rate") or 0))) * 0.08
            return total
        return max(training_rows, key=score)

    # No enabled training: prefer an outing to an arbitrary disabled command.
    return outing or rest or max(rows, key=lambda r: int(r.get("command_type") or 0) == 3)


def should_use_venus_wisdom(wisdom_is_ready: bool, active_turn: int,
                            cleared_turn: int, current_turn: int) -> bool:
    """Use a ready Grand Masters Wisdom once, but never twice in one turn.

    The Venus slot remains populated until the first action after use, so
    checking only ``wisdom_ready`` would repeatedly level the same goddess.
    ``active_turn`` and ``cleared_turn`` are the persisted idempotency guards.
    """
    turn = int(current_turn or 0)
    return bool(wisdom_is_ready and turn > 0
                and int(active_turn or 0) != turn
                and int(cleared_turn or 0) != turn)


def _use_ready_venus_wisdom(viewer_id, full_state: dict, turn: int) -> bool:
    """Resolve Grand Masters' free Wisdom action through its real endpoint."""
    st = venus_impl.state(full_state)
    if not should_use_venus_wisdom(venus_impl.wisdom_ready(st),
                                   (st.get("active") or {}).get("turn"),
                                   st.get("cleared_turn"), turn):
        return False
    response = _invoke(viewer_id, "spirit_use", venus_endpoints.handle_spirit_use, {
        "viewer_id": viewer_id, "current_turn": int(turn)})
    if not _response_ok(response):
        raise IndependentTrainingError(
            f"Grand Masters refused Wisdom use on turn {turn}")
    log.info("Independent Training: used Grand Masters Wisdom on turn %s", turn)
    return True


def reset_race_streak(run: dict) -> bool:
    """Clear the race chain after a non-race action; return whether it changed."""
    if not isinstance(run, dict) or not int(run.get("consecutive_races") or 0):
        return False
    run["consecutive_races"] = 0
    return True


def _reset_race_streak(viewer_id) -> None:
    """A training/rest/outing turn breaks the consecutive-race streak."""
    full = state_store.get_state(viewer_id) or {}
    if reset_race_streak(full.get("idle_single_mode_run")):
        state_store.save_state(viewer_id, full)


def _available_race_ids(career: dict, ci: dict) -> set[int]:
    turn = int(ci.get("turn") or 1)
    history = career["data"].get("race_history") or []
    try:
        rows = smt._build_race_condition_array(ci, turn, history)
    except Exception:
        log.exception("Independent Training: could not build current race list")
        rows = career["data"].get("race_condition_array") or []
    return {int(r.get("program_id") or 0) for r in rows if isinstance(r, dict)} - {0}


def _trackblazer_objective_race(full_state: dict, career: dict, ci: dict, turn: int) -> int | None:
    """Choose an optional Trackblazer race when its next Grade-Point target needs it.

    Mandatory route races always take precedence. The policy only considers
    races the live scenario calendar exposes for this exact turn, and scores
    them with Trackblazer's master-backed Grade Point table (3rd-place value
    as a conservative planning estimate). It does not award points itself.
    """
    target_turn = next((t for t in trackblazer_impl.OBJECTIVE_TURNS if int(t) > int(turn)), None)
    if target_turn is None:
        return None
    target = int(trackblazer_impl.objective_target(ci, target_turn) or 0)
    if target <= 0:
        return None
    st = trackblazer_impl.state(full_state)
    deficit = target - int(st.get("win_points") or 0)
    if deficit <= 0:
        return None

    history = career["data"].get("race_history") or []
    try:
        rows = smt._build_race_condition_array(ci, turn, history) or []
    except Exception:
        log.exception("Independent Training: Trackblazer race calendar unavailable")
        rows = career["data"].get("race_condition_array") or []
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            pid = int(row.get("program_id") or 0)
            grade = trackblazer_impl.grade_of(pid) if pid else None
            conservative = trackblazer_impl.win_points_for(grade, 3) if grade is not None else 0
        except (TypeError, ValueError):
            continue
        if pid > 0 and conservative > 0:
            candidates.append((conservative, int(grade or 0), pid))
    if not candidates:
        return None

    # If this turn already has a scenario-generated Rival Race, prefer that
    # program when we have decided to enter an optional race. Its extra stats,
    # skill hint and shop-appearance effects are awarded by the real race_out
    # handler; selecting a different graded race would silently forfeit them.
    try:
        rival_array = trackblazer_impl.rival_for_turn(full_state, ci, turn) or []
        rival_ids = {int(x.get("program_id") or 0) for x in rival_array
                     if isinstance(x, dict)}
        rival_choice = next((pid for _pts, _grade, pid in candidates
                             if pid in rival_ids), None)
    except Exception:
        log.exception("Independent Training: could not read Trackblazer Rival Race")
        rival_choice = None

    best_points = max(x[0] for x in candidates)
    turns_left = int(target_turn) - int(turn)
    # Don't turn every free turn into a race. Start supplementing when the
    # deficit is material, space optional entries by two turns, and use every
    # remaining opportunity only in the final two turns before the objective.
    if deficit <= best_points * 2 and turns_left > 2:
        return None
    if turns_left > 2 and (int(turn) % 2):
        return None
    if rival_choice is not None:
        rival_points = next((pts for pts, _grade, pid in candidates if pid == rival_choice), 0)
        if rival_points >= best_points * 0.8:
            return rival_choice
    return max(candidates)[2]


def _scheduled_race(start_info: dict, turn: int, available: set[int], done: set[tuple]) -> int | None:
    year = (int(turn) - 1) // 24 + 1
    for row in start_info.get("race_array") or ():
        if not isinstance(row, dict):
            continue
        try:
            key = (int(row.get("year") or 0), int(row.get("program_id") or 0))
        except (TypeError, ValueError):
            continue
        if key[0] == year and key[1] in available and key not in done:
            return key[1]
    return None


def _priority_skill_ids(start_info: dict) -> list[int]:
    """Normalize the up-to-ten skill IDs selected on the idle setup screen."""
    out = []
    for item in (start_info or {}).get("priority_skill_array") or ():
        try:
            sid = int(item.get("skill_id") or item.get("id") or 0) if isinstance(item, dict) else int(item)
        except (TypeError, ValueError):
            continue
        if sid > 0 and sid not in out:
            out.append(sid)
    return out[:10]


def _choice_priority_match(choice: dict, chara_info: dict, priority_ids: list[int]) -> int | None:
    """Return the best-priority requested skill hinted by this event choice."""
    if not priority_ids or not isinstance(choice, dict):
        return None
    engine = smt.event_engine
    resolved = engine.resolve_segments(choice, chara_info)
    wanted = {sid: index for index, sid in enumerate(priority_ids)}
    found = []
    learned = {int(x.get("skill_id") or 0) for x in chara_info.get("skill_array") or ()}
    for group in engine._choice_effect_groups(resolved):
        for effect in group or ():
            if not isinstance(effect, dict):
                continue
            candidates = []
            if effect.get("type") in ("skill_hint", "obtain_skill"):
                candidates.append(effect.get("skill_id"))
            elif effect.get("type") == "skill_hint_or":
                candidates.extend(o.get("skill_id") for o in effect.get("options") or ()
                                  if isinstance(o, dict))
            for raw in candidates:
                try:
                    sid = int(raw or 0)
                except (TypeError, ValueError):
                    continue
                if sid in wanted and sid not in learned:
                    try:
                        if engine.skill_hint_level(chara_info, sid) >= engine.MAX_SKILL_HINT_LEVEL:
                            continue
                    except Exception:
                        pass
                    found.append(wanted[sid])
    return min(found) if found else None


def _prioritized_event_choice(event: dict, chara_info: dict, start_info: dict) -> int | None:
    """Choose the event branch that grants the highest-ranked requested hint."""
    priority = _priority_skill_ids(start_info)
    choices = (event or {}).get("choices") or []
    ranked = []
    for index, choice in enumerate(choices, start=1):
        rank = _choice_priority_match(choice, chara_info, priority)
        if rank is not None:
            ranked.append((rank, index))
    return min(ranked)[1] if ranked else None


def _event_choice(entry: dict, viewer_id=None, start_info: dict | None = None) -> int:
    choices = ((entry.get("event_contents_info") or {}).get("choice_array") or [])
    # One-choice/acknowledgement events are committed with 0 in the real client.
    if len(choices) <= 1:
        return 0
    if viewer_id is not None and start_info:
        try:
            full, career_state, ci = _career(viewer_id)
            event, _ctx = smt._career_event_from_ctx(full, int(entry.get("event_id") or 0))
            selected = _prioritized_event_choice(event or {}, ci, start_info)
            if selected is not None and selected <= len(choices):
                return selected
        except Exception:
            log.debug("Independent Training: prioritized event-choice lookup failed",
                      exc_info=True)
    return 1


def _finish_crane_minigame(viewer_id, turn: int) -> dict:
    full, _career_state, _ci = _career(viewer_id)
    salt = career_events.career_salt(full)
    rng = random.Random(f"independent-crane:{salt}:{turn}")
    tier = rng.choices((1, 2, 3), weights=(20, 65, 15), k=1)[0]
    value = {1: 0, 2: 4, 3: 6}[tier]
    return _invoke(viewer_id, "minigame_end", smt.handle_minigame_end, {
        "viewer_id": viewer_id,
        "current_turn": turn,
        "result": {"result_state": tier, "result_value": value,
                   "result_detail_array": []},
    })


def _drain_events(viewer_id, response: dict, turn: int, start_info: dict | None = None) -> dict:
    """Resolve queued story events through the real check_event handler."""
    # event_id is a wire TYPE/handle, not a globally unique story. Multiple
    # sequential outings (6000), support events (10002), etc. can legally
    # reuse it after the first event is consumed, including on one turn.
    # Keep a fail-closed guard on the actual displayed story/owner/turn,
    # ignoring presentation details (e.g. play_timing can change on load).
    seen: set[tuple[int, int, int, int, int]] = set()
    for _ in range(_MAX_EVENT_CHAIN):
        events = _data(response).get("unchecked_event_array") or []
        if not events:
            full, _career_state, ci = _career(viewer_id)
            ps = int(ci.get("playing_state") or 1)
            if ps == 6:
                response = _finish_crane_minigame(viewer_id, int(ci.get("turn") or turn))
                if not _response_ok(response):
                    raise IndependentTrainingError("Crane minigame result was refused")
                continue
            if ps == 12:
                return response       # Venus special-race state; caller resumes it.
            if ps not in (5, 1):
                return response       # another scenario-owned screen needs its own driver.
            if ps == 5:
                # load re-serves an active/queued event after a restart or an
                # endpoint that intentionally returned an empty event array.
                response = _invoke(viewer_id, "load", smt.handle_load, {"viewer_id": viewer_id})
                if not _response_ok(response):
                    raise IndependentTrainingError("Could not reload a pending event")
                if _data(response).get("unchecked_event_array"):
                    continue
            return response

        entry = events[0]
        event_id = int(entry.get("event_id") or 0)
        full, _career_state, ci = _career(viewer_id)
        actual_turn = int(ci.get("turn") or turn)
        story_id = int(entry.get("story_id") or 0)
        chara_id = int(entry.get("chara_id") or 0)
        support_card_id = int((entry.get("event_contents_info") or {}).get("support_card_id") or 0)
        key = (event_id, story_id, chara_id, support_card_id, actual_turn)
        if not event_id or key in seen:
            raise IndependentTrainingError(
                f"Event chain stalled on event {event_id}, story_id={story_id}, "
                f"chara_id={chara_id}, support_card_id={support_card_id}, "
                f"turn={actual_turn}, playing_state={ci.get('playing_state')}, "
                f"resolved_events={list(seen)}")
        seen.add(key)
        payload = {
            "viewer_id": viewer_id,
            "event_id": event_id,
            "chara_id": int((ci.get("card_id") or 0) // 100),
            "choice_number": _event_choice(entry, viewer_id, start_info or {}),
            "current_turn": actual_turn,
        }
        response = _invoke(viewer_id, "check_event", smt.handle_ura_check_event, payload)
        if not _response_ok(response):
            raise IndependentTrainingError(f"check_event refused event {event_id}")
        full, _career_state, ci = _career(viewer_id)
        if int(ci.get("playing_state") or 1) == 6:
            response = _finish_crane_minigame(viewer_id, int(ci.get("turn") or turn))
            if not _response_ok(response):
                raise IndependentTrainingError("Crane minigame result was refused")
    raise IndependentTrainingError("Event chain exceeded safety limit")


def _run_venus_race(viewer_id, start_info: dict | None = None) -> dict:
    """Resume the scenario-5 special-race state machine from its persisted stage."""
    response = {}
    for _ in range(4):
        _full, _career_state, ci = _career(viewer_id)
        ps = int(ci.get("playing_state") or 1)
        turn = int(ci.get("turn") or 1)
        payload = {"viewer_id": viewer_id, "current_turn": turn}
        if ps == 12:
            response = _invoke(viewer_id, "race_entry", venus_endpoints.handle_race_entry, payload)
        elif ps == 13:
            response = _invoke(viewer_id, "race_start", venus_endpoints.handle_race_start, payload)
        elif ps == 14:
            response = _invoke(viewer_id, "race_end", venus_endpoints.handle_race_end, payload)
        elif ps == 15:
            response = _invoke(viewer_id, "race_out", venus_endpoints.handle_race_out, payload)
        else:
            return response
        if not _response_ok(response):
            raise IndependentTrainingError(f"Venus special-race step refused at playing_state {ps}")
        if ps == 15:
            return _drain_events(viewer_id, response, turn, start_info)
    return response


def _run_regular_race(viewer_id, program_id: int, turn: int, start_info: dict | None = None) -> dict:
    payload = {"viewer_id": viewer_id, "program_id": int(program_id), "current_turn": int(turn)}
    response = _invoke(viewer_id, "check_event", smt.handle_ura_check_event, payload)
    if not _response_ok(response):
        raise IndependentTrainingError(f"Race entry refused for program {program_id} on turn {turn}")
    response = _drain_events(viewer_id, response, turn, start_info)
    # Race hand-off state is deliberately response-local: _sync_chara_info
    # skips check_event/race endpoints so a persisted training-state snapshot
    # cannot overwrite the in-flight race screen. Read the response, not the
    # stored chara_info (which correctly remains playing_state=1).
    race_ci = _data(response).get("chara_info") or {}
    if int(race_ci.get("playing_state") or 0) != 2:
        response = _invoke(viewer_id, "load", smt.handle_load, {"viewer_id": viewer_id})
        race_ci = _data(response).get("chara_info") or {}
    if int(race_ci.get("playing_state") or 0) != 2:
        raise IndependentTrainingError(
            f"Race program {program_id} did not reach race state "
            f"(response playing_state={race_ci.get('playing_state')})")
    for suffix, handler in (("race_entry", smt.handle_ura_race_entry),
                            ("race_start", smt.handle_ura_race_start),
                            ("race_end", smt.handle_ura_race_end),
                            ("race_out", smt.handle_ura_race_out)):
        response = _invoke(viewer_id, suffix, handler,
                           {"viewer_id": viewer_id, "program_id": int(program_id),
                            "current_turn": int(turn)})
        if not _response_ok(response):
            raise IndependentTrainingError(f"Race flow failed for program {program_id}")
        response = _drain_events(viewer_id, response, turn, start_info)
        full, _career_state, ci = _career(viewer_id)
        if int(ci.get("playing_state") or 1) == 12:
            response = _run_venus_race(viewer_id, start_info)
    return response


def _run_unity_team_race(viewer_id, turn: int, start_info: dict | None = None) -> dict:
    """Resolve Aoharu's five-round team race using its real scenario endpoints."""
    full, career, ci = _career(viewer_id)
    st = unity_impl.state(full)
    ps = int(ci.get("playing_state") or 1)
    payload = {"viewer_id": viewer_id, "current_turn": int(turn)}

    if ps == unity_impl.PLAYING_STATE_TEAM_RACE:
        response = _invoke(viewer_id, "opponent_list", unity_endpoints.handle_opponent_list, payload)
        if not _response_ok(response):
            raise IndependentTrainingError("Aoharu opponent list was refused")
        full, career, ci = _career(viewer_id)
        st = unity_impl.state(full)
        offers = list(unity_impl.offers(st) or [])
        if not offers:
            raise IndependentTrainingError("Aoharu has no team-race opponent offers")
        # Prefer the offer that gives the best ladder result on a win; this is
        # a deterministic policy choice, not a change to the race simulation.
        offer = max(offers, key=lambda x: int(x.get("win_up_rank") or 0))
        response = _invoke(viewer_id, "team_race_start", unity_endpoints.handle_team_race_start, {
            **payload, "team_race_set_id": int(offer.get("team_race_set_id") or 0)})
        if not _response_ok(response):
            raise IndependentTrainingError("Aoharu team-race start was refused")
        full, career, ci = _career(viewer_id)
        ps = int(ci.get("playing_state") or 1)

    if ps == unity_impl.PLAYING_STATE_TEAM_RACE_RUNNING:
        response = _invoke(viewer_id, "team_race_end", unity_endpoints.handle_team_race_end, payload)
        if not _response_ok(response):
            raise IndependentTrainingError("Aoharu team-race result was refused")
        full, career, ci = _career(viewer_id)
        ps = int(ci.get("playing_state") or 1)

    if ps == unity_impl.PLAYING_STATE_TEAM_RACE_RESULT:
        response = _invoke(viewer_id, "team_race_out", unity_endpoints.handle_team_race_out, payload)
        if not _response_ok(response):
            raise IndependentTrainingError("Aoharu team-race exit was refused")
        response = _drain_events(viewer_id, response, turn, start_info)
        return response

    full, _career_state, ci = _career(viewer_id)
    if int(ci.get("playing_state") or 1) == unity_impl.PLAYING_STATE_EVENT_CHAIN:
        return _invoke(viewer_id, "load", smt.handle_load, {"viewer_id": viewer_id})
    raise IndependentTrainingError(
        f"Unexpected Aoharu team-race state {ci.get('playing_state')}")


def _run_grand_live(viewer_id, turn: int, start_info: dict | None = None) -> dict:
    """Spend affordable Grand Live lessons, then perform the pending Live."""
    full, career, ci = _career(viewer_id)
    st = live_impl.state(full)
    for _ in range(12):
        board = list(live_impl.ensure_board(st, chara_info=ci) or [])
        affordable = [int(sid) for sid in board if live_impl.can_afford(st, int(sid))]
        if not affordable:
            break
        squares = live_impl._squares()
        bonuses = live_impl._master_bonuses()
        def lesson_score(sid):
            row = squares.get(sid) or {}
            bonus = bonuses.get(int(row.get("master_bonus_id") or 0), {})
            # Songs are long-term multipliers; recovery is useful only when
            # energy is low. Otherwise favour stat/hint lessons by their value.
            song = 1 if bonus.get("song_live_id") else 0
            gains = bonus.get("gains") or []
            energy = sum(int(v[0]) for kind, v in gains if kind == live_impl.GAIN_ENERGY)
            stat = sum(int(v[2]) for kind, v in gains
                       if kind == live_impl.GAIN_STAT and len(v) > 2)
            hint = sum(1 for kind, _v in gains if kind == live_impl.GAIN_HINT)
            vital = int(ci.get("vital") or 0)
            return song * 100 + (energy * (2 if vital < 45 else 0.25)) + stat + hint * 4
        square_id = max(affordable, key=lesson_score)
        response = _invoke(viewer_id, "master_square", live_endpoints.handle_master_square, {
            "viewer_id": viewer_id, "square_id": square_id,
            "current_turn": int(turn)})
        if not _response_ok(response):
            raise IndependentTrainingError(f"Grand Live lesson {square_id} was refused")
        full, career, ci = _career(viewer_id)
        st = live_impl.state(full)
    response = _invoke(viewer_id, "live_start", live_endpoints.handle_live_start, {
        "viewer_id": viewer_id, "current_turn": int(turn)})
    if not _response_ok(response):
        raise IndependentTrainingError("Grand Live concert was refused")
    return _drain_events(viewer_id, response, turn, start_info)


def _apply_trackblazer_shop(viewer_id: str, full_state: dict, career: dict,
                           ci: dict, turn: int, action_kind: str) -> tuple[int, int]:
    """Use Trackblazer's real shop endpoints and refresh previews after use.

    Buying is slot-based; use is item-id-based. At most one of each inventory
    item is used per turn. Training buffs are reserved for a training action,
    and race bonuses for an actual race, so the policy does not waste timed
    effects on the wrong action.
    """
    st = trackblazer_impl.state(full_state)
    trackblazer_shop.refresh(full_state, turn)
    state_store.save_state(viewer_id, full_state)
    offers = list(st.get("offers") or [])
    coins = int(st.get("coins") or 0)
    catalogue = trackblazer_shop._catalogue()
    scored = []
    for offer in offers:
        if int(offer.get("item_buy_num") or 0) >= int(offer.get("limit_buy_count") or 1):
            continue
        item_id = int(offer.get("item_id") or 0)
        effects = trackblazer_shop._effects_of(item_id)
        types = {int(e.get("effect_type") or 0) for e in effects}
        score = (50 if 13 in types and action_kind == "training" else 0) \
                + (35 if 11 in types and action_kind == "training" else 0) \
                + (45 if 14 in types and action_kind == "race" else 0) \
                + (25 if 2 in types else 0) + (15 if 1 in types else 0) \
                + (10 if 3 in types else 0) + (8 if 6 in types else 0)
        price = int(offer.get("coin_num") or catalogue.get(item_id, {}).get("price", 0))
        if score and price <= coins:
            scored.append((score, -price, int(offer.get("shop_item_id") or 0)))
    buy_entries = [{"shop_item_id": slot_id, "current_num": 0}
                   for _score, _price, slot_id in sorted(scored, reverse=True)]
    if buy_entries:
        state_store.save_state(viewer_id, full_state)
        response = _invoke(viewer_id, "multi_item_exchange2",
                           trackblazer_endpoints.handle_multi_item_exchange2,
                           {"viewer_id": viewer_id, "current_turn": int(turn),
                            "exchange_item_info_array": buy_entries})
        if not _response_ok(response):
            raise IndependentTrainingError("Trackblazer shop purchase was refused")
    full_state, career, ci = _career(viewer_id)
    st = trackblazer_impl.state(full_state)
    inventory = dict(st.get("items") or {})
    use_candidates = []
    for item_id, count in inventory.items():
        item_id, count = int(item_id), int(count or 0)
        if count <= 0:
            continue
        types = {int(e.get("effect_type") or 0)
                 for e in trackblazer_shop._effects_of(item_id)}
        usable = bool(types & {1, 2, 3, 6})
        usable |= action_kind == "training" and bool(types & {11, 13})
        usable |= action_kind == "race" and 14 in types
        if usable:
            priority = (100 if action_kind == "training" and 13 in types else 0) \
                       + (80 if action_kind == "training" and 11 in types else 0) \
                       + (100 if action_kind == "race" and 14 in types else 0) \
                       + (30 if 2 in types else 0) + (20 if 1 in types else 0) \
                       + (10 if 3 in types else 0) + (5 if 6 in types else 0)
            use_candidates.append((priority, item_id, count))
    use_entries = [{"item_id": item_id, "use_num": 1, "current_num": count}
                   for _priority, item_id, count in sorted(use_candidates, reverse=True)[:3]]
    if use_entries:
        response = _invoke(viewer_id, "multi_item_use",
                           trackblazer_endpoints.handle_multi_item_use,
                           {"viewer_id": viewer_id, "current_turn": int(turn),
                            "use_item_info_array": use_entries})
        if not _response_ok(response):
            raise IndependentTrainingError("Trackblazer shop item use was refused")
    full_state, career, ci = _career(viewer_id)
    return len(buy_entries), len(use_entries)


def _validate_venus_master() -> None:
    """Validate every Grand Masters master-data dependency before a run starts.

    Do not infer region support from the historical JP-only comment: some
    Global master builds ship scenario 5 and its complete Venus tables.
    """
    from .. import master_data

    master = venus_impl.M
    required_tables = (
        "single_mode_scenario",
        "single_mode_unique_chara",
        "single_mode_venus_spirit_group",
        "single_mode_venus_spirit_effect",
        "single_mode_venus_crystal_group",
        "single_mode_venus_sprace_data",
        "single_mode_venus_training_plate",
        "single_mode_race_group",
        "single_mode_program",
        "race_instance",
        "race",
        "race_course_set",
    )
    missing_tables = [name for name in required_tables if not master_data.has_table(name)]
    if missing_tables:
        raise IndependentTrainingError(
            "Grand Masters (scenario 5) is not supported by this master.mdb; "
            "missing tables: " + ", ".join(missing_tables))

    scenario = master_data.query_one(
        "SELECT id FROM single_mode_scenario WHERE id=?", (venus_impl.SCENARIO_ID,))
    if not scenario:
        raise IndependentTrainingError(
            "Grand Masters (scenario 5) is not enabled in this master.mdb.")

    checks = {
        "single_mode_unique_chara (scenario 5)": master_data.query(
            "SELECT partner_id FROM single_mode_unique_chara WHERE scenario_id=?",
            (venus_impl.SCENARIO_ID,)),
        "single_mode_venus_spirit_group": master.spirit_groups(),
        "single_mode_venus_spirit_effect": master._effects(),
        "single_mode_venus_crystal_group": master.crystal_groups(),
        "single_mode_venus_sprace_data": master.sprace_turns(),
        "single_mode_venus_training_plate": master_data.query(
            "SELECT id FROM single_mode_venus_training_plate"),
    }
    missing_data = [name for name, rows in checks.items() if not rows]
    if missing_data:
        raise IndependentTrainingError(
            "Grand Masters master-data tables exist but contain no usable rows: "
            + ", ".join(missing_data))

    missing_groups = [group for group in (50001, 50002, 50003, 50004)
                      if not master.group_programs(group)]
    if missing_groups:
        raise IndependentTrainingError(
            "Grand Masters special race groups are missing or incomplete in master.mdb: "
            + ", ".join(map(str, missing_groups)))


BENCHMARK_SUPPORTED_SCENARIOS = frozenset((1, 2, 3, 4, 5))
BENCHMARK_SUPPORTED_REGIONS = frozenset(("global",))


def simulate(viewer_id, start_info: dict, *, progress_callback=None) -> dict:
    """Advance a Global Career (scenarios 1-5) using its real scenario handlers."""
    initial_full, _initial_career, initial_ci = _career(viewer_id)
    initial_scenario = int(initial_ci.get("scenario_id") or 0)
    if initial_scenario not in BENCHMARK_SUPPORTED_SCENARIOS:
        raise IndependentTrainingError(
            f"Independent Training supports Global scenarios 1-5; got scenario {initial_scenario}")
    if initial_scenario == 5:
        _validate_venus_master()
    done_races: set[tuple] = set()
    actions = 0
    last_progress = None
    for _ in range(_MAX_ACTIONS):
        full, career, ci = _career(viewer_id)
        scenario_id = int(ci.get("scenario_id") or 0)
        if scenario_id != initial_scenario:
            raise IndependentTrainingError("Career scenario_id changed during simulation")

        ps = int(ci.get("playing_state") or 1)
        turn = int(ci.get("turn") or 1)
        if progress_callback is not None:
            progress_callback(turn, actions)
        if scenario_id == 2 and ps in (7, 8, 9):
            response = _run_unity_team_race(viewer_id, turn, start_info)
            actions += 1
            continue
        if scenario_id == 3 and ps == 10:
            response = _run_grand_live(viewer_id, turn, start_info)
            actions += 1
            continue
        if ps in (12, 13, 14, 15):
            if scenario_id != 5:
                raise IndependentTrainingError(
                    f"Unexpected Venus race state in scenario {scenario_id}: playing_state={ps}")
            response = _run_venus_race(viewer_id, start_info)
            actions += 1
            continue
        if ps == 6:
            response = _finish_crane_minigame(viewer_id, turn)
            if not _response_ok(response):
                raise IndependentTrainingError("Crane minigame result was refused")
            _drain_events(viewer_id, response, turn, start_info)
            actions += 1
            continue
        if ps not in (1, 5):
            raise IndependentTrainingError(
                f"Unsupported scenario screen during independent training: playing_state={ps}")

        # First drain any event already active or queued from the preceding turn.
        response = _invoke(viewer_id, "load", smt.handle_load, {"viewer_id": viewer_id})
        if not _response_ok(response):
            raise IndependentTrainingError("Career load failed while advancing independent training")
        if _data(response).get("unchecked_event_array"):
            _drain_events(viewer_id, response, turn, start_info)
            actions += 1
            continue

        full, career, ci = _career(viewer_id)
        turn = int(ci.get("turn") or turn)
        ps = int(ci.get("playing_state") or 1)
        if ps in (12, 13, 14, 15):
            if scenario_id != 5:
                raise IndependentTrainingError(
                    f"Unexpected Venus race state in scenario {scenario_id}: playing_state={ps}")
            continue
        if ps == 5 and full.get(smt.DISPLAY_EVENT_KEY):
            # The displayed event was not drained by the response pipeline.
            # Queued-but-not-yet-served scenario beats are different: the real
            # exec_command/race handlers poll them after the player's next
            # action, exactly as they do during an interactive Career. Never
            # force playing_state to 1 here.
            raise IndependentTrainingError("Career is held with an event still on screen")

        if turn >= _END_TURN and _career_is_over(ci):
            _full_after, career_after, ci_after = _career(viewer_id)
            # The priority list affects hint-seeking event choices only.
            # Cygames leaves actual skill purchases to the player on the
            # post-run Career completion screen; never spend SP here.
            return {"actions": actions, "turn": int(ci_after.get("turn") or turn),
                    "race_count": len(career_after["data"].get("race_history") or []),
                    "priority_skill_ids": _priority_skill_ids(start_info),
                    "completed": True}

        # Grand Masters Wisdom is a free scenario action, not an ordinary
        # training command. The automatic trainer must resolve it when ready
        # or it will leave fragments unused and train from a stale preview.
        if scenario_id == 5 and _use_ready_venus_wisdom(viewer_id, full, turn):
            full, career, ci = _career(viewer_id)
            turn = int(ci.get("turn") or turn)
        history = career["data"].get("race_history") or []
        mandatory = smt._race_for_turn(ci, turn, history)
        available = _available_race_ids(career, ci)
        scheduled = _scheduled_race(start_info, turn, available, done_races)
        program_id = int((mandatory or {}).get("program_id") or 0) or scheduled
        if not program_id and scenario_id == 4:
            program_id = _trackblazer_objective_race(full, career, ci, turn)
        if scenario_id == 4:
            _apply_trackblazer_shop(viewer_id, full, career, ci, turn,
                                    "race" if program_id else "training")
            full, career, ci = _career(viewer_id)
        if program_id:
            response = _run_regular_race(viewer_id, program_id, turn, start_info)
            if scheduled and program_id == scheduled:
                year = (turn - 1) // 24 + 1
                done_races.add((year, int(program_id)))
            actions += 1
        else:
            home = career["data"].get("home_info") or {}
            policy_id = int(start_info.get("training_policy_param_rate_set_id") or 3)
            command = choose_action(home, ci, policy_id)
            if command is None:
                raise IndependentTrainingError(f"No enabled Career action on turn {turn}")
            response = _invoke(viewer_id, "exec_command", smt.handle_exec_command, {
                "viewer_id": viewer_id,
                "command_type": int(command.get("command_type") or 0),
                "command_id": int(command.get("command_id") or 0),
                "command_group_id": int(command.get("command_group_id") or
                                         (command.get("command_id") if int(command.get("command_type") or 0) == 3 else 0)),
                "select_id": int(command.get("select_id") or 0),
                "current_turn": turn,
                "current_vital": int(ci.get("vital") or 0),
            })
            if not _response_ok(response):
                raise IndependentTrainingError(
                    f"Career action {command.get('command_id')} was refused on turn {turn}")
            # Any non-race action breaks the consecutive-race chain used by
            # Independent Training's aptitude penalty table.
            _reset_race_streak(viewer_id)
            _drain_events(viewer_id, response, turn, start_info)
            actions += 1

        full, career, ci = _career(viewer_id)
        progress = (int(ci.get("turn") or 0), int(ci.get("playing_state") or 0),
                    int(ci.get("state") or 0), len(career["data"].get("race_history") or []))
        if progress == last_progress:
            raise IndependentTrainingError(f"Career made no progress after action on turn {turn}")
        last_progress = progress

    full, career, ci = _career(viewer_id)
    raise IndependentTrainingError(
        f"Safety limit reached at turn {ci.get('turn')} / playing_state {ci.get('playing_state')}")
