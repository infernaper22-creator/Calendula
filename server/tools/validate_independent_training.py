#!/usr/bin/env python3
"""Run isolated 78-turn Independent Training smoke tests for Global scenarios 1-5.

Run from the server directory with the normal master.mdb and race_exact_rs.exe
available. A random temporary viewer key is created and deleted for each run;
no real account, roster, currency, TP, or progression record is modified.
"""
from __future__ import annotations

import json
import sys
import time
import traceback
import uuid
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app import state  # noqa: E402
from app.handlers import independent_training_controller as controller  # noqa: E402
from app.handlers import single_mode_team as single_mode  # noqa: E402

SCENARIOS = {
    1: "URA Finale",
    2: "Unity Cup / Aoharu",
    3: "Grand Live",
    4: "Trackblazer / Make a New Track",
    5: "Grand Masters / Venus",
}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _start_payload(scenario_id: int) -> dict:
    # Special Week (Global card_id 101101) is a valid common baseline in the
    # supplied Global master. No support cards or inheritance are required.
    return {
        "viewer_id": None,
        "start_chara": {
            "card_id": 101101,
            "rarity": 3,
            "talent_level": 1,
            "scenario_id": scenario_id,
            "support_card_ids": [],
            "succession_trained_chara_id_1": 0,
            "succession_trained_chara_id_2": 0,
        },
    }


def _temporary_viewer_id() -> str:
    """Return a numeric, collision-checked ID in a reserved negative range.

    Game handlers serialize viewer_id as an integer in starter roster rows.
    A textual sentinel therefore fails during handle_start before a Career is
    created. Negative IDs cannot belong to a real game account and state.py
    stores IDs as text, so this remains isolated from real viewers.
    """
    existing = set(state.all_viewer_ids())
    while True:
        candidate = str(-int(uuid.uuid4().hex[:15], 16))
        if candidate not in existing and state.get_state(candidate) is None:
            return candidate


def run_scenario(scenario_id: int) -> dict:
    viewer_id = _temporary_viewer_id()
    started = time.monotonic()
    try:
        state.save_state(viewer_id, {})
        payload = _start_payload(scenario_id)
        payload["viewer_id"] = viewer_id
        start_response = single_mode.handle_start(payload)
        _require(start_response.get("response_code") == 1,
                 f"{SCENARIOS[scenario_id]}: Career start was refused")

        full = state.get_state(viewer_id) or {}
        full["idle_single_mode_run"] = {
            "simulation_active": True,
            "simulation_complete": False,
            "consecutive_races": 0,
        }
        state.save_state(viewer_id, full)

        result = controller.simulate(viewer_id, {
            "training_policy_param_rate_set_id": 3,
            "priority_skill_array": [],
            "race_array": [],
        })
        full = state.get_state(viewer_id) or {}
        career = full.get(single_mode.STATE_KEY) or {}
        data = career.get("data") or {}
        chara = data.get("chara_info") or {}
        _require(result.get("completed") is True,
                 f"{SCENARIOS[scenario_id]}: controller did not report completion")
        _require(int(chara.get("turn") or 0) >= 78 and int(chara.get("state") or 0) == 3,
                 f"{SCENARIOS[scenario_id]}: Career ended at turn {chara.get('turn')} / state {chara.get('state')}")

        row = {
            "scenario_id": scenario_id,
            "scenario": SCENARIOS[scenario_id],
            "completed": True,
            "turn": int(chara.get("turn") or 0),
            "actions": int(result.get("actions") or 0),
            "ordinary_races": len(data.get("race_history") or []),
        }
        if scenario_id == 2:
            team = full.get("unity_cup") or {}
            row["team_races"] = len(team.get("races") or [])
            _require(row["team_races"] == 5,
                     "Unity Cup: expected all five team races")
        elif scenario_id == 3:
            live = full.get("grand_live") or {}
            row["concerts"] = len(live.get("lives_done") or [])
            _require(row["concerts"] == 5,
                     "Grand Live: expected all five concerts")
        elif scenario_id == 4:
            track = full.get("trackblazer") or {}
            objectives = track.get("objectives") or {}
            row["objectives"] = objectives
            climax = track.get("climax") or {}
            row["climax_turns"] = [int(x.get("turn") or 0)
                                   for x in climax.get("results") or []]
            _require(all(objectives.get(str(t)) is True for t in (24, 48, 72)),
                     "Trackblazer: one or more Grade Point objectives were not cleared")
            _require(row["climax_turns"] == [74, 76, 78],
                     f"Trackblazer: Climax legs incomplete: {row['climax_turns']}")
        elif scenario_id == 5:
            venus = full.get("venus") or {}
            special = venus.get("sprace") or {}
            row["special_race_turn"] = int(special.get("turn") or 0)
            row["special_races"] = [int(x.get("turn") or 0)
                                    for x in venus.get("races") or []]
            _require(row["special_races"] == [24, 48, 72],
                     f"Grand Masters: expected three Venus races, got {row['special_races']}")
        row["elapsed_seconds"] = round(time.monotonic() - started, 2)
        return row
    finally:
        # The test viewer is never an account. Remove every key even when a
        # scenario refuses, the native race engine is missing, or an assertion
        # fails halfway through the Career.
        try:
            single_mode.clear_active_career(viewer_id)
        finally:
            state.delete_state(viewer_id)


def main() -> int:
    results = []
    try:
        for scenario_id in SCENARIOS:
            row = run_scenario(scenario_id)
            results.append(row)
            print(json.dumps(row, ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"failed": True, "error": str(exc),
                          "completed_scenarios": results}, ensure_ascii=False), file=sys.stderr)
        traceback.print_exc()
        return 1
    print(json.dumps({"all_scenarios_completed": True,
                      "scenario_count": len(results)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
