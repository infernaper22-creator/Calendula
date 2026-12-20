#!/usr/bin/env python3
"""Check Archive/epithet persistence through real idle career simulation and finish.

Uses the same disposable negative viewer IDs as validate_independent_training.
Run with the server stopped and configured Global master, seeds and race engines.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
import traceback
from pathlib import Path

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app import epithets, event_gallery, master_data, state
from app.handlers import independent_training_controller as controller
from app.handlers import single_mode_team as smt, trained_chara
from validate_independent_training import _temporary_viewer_id, _start_payload, SCENARIOS


def run_scenario(scenario):
    viewer = _temporary_viewer_id()
    try:
        state.save_state(viewer, {})
        payload = _start_payload(scenario)
        payload["viewer_id"] = viewer
        smt.handle_start(payload)
        full = state.get_state(viewer)
        full["idle_single_mode_run"] = {
            "simulation_active": True, "simulation_complete": False,
            "consecutive_races": 0,
        }
        # The Archive must preserve a previously viewed event and add none.
        story = master_data.query_one("SELECT story_id FROM single_mode_story_data LIMIT 1")
        event_gallery.record(full, story["story_id"], 1011)
        gallery = copy.deepcopy(full[event_gallery.STATE_KEY])
        state.save_state(viewer, full)
        result = controller.simulate(viewer, {
            "training_policy_param_rate_set_id": 3,
            "priority_skill_array": [], "race_array": [],
        })
        full = state.get_state(viewer)
        if not result.get("completed"):
            raise RuntimeError("Independent simulation did not complete")
        if full.get(event_gallery.STATE_KEY) != gallery:
            raise RuntimeError("Archive was modified during Independent Training")
        full["idle_single_mode_run"].update(simulation_active=False, simulation_complete=True)
        state.save_state(viewer, full)
        smt.handle_finish({"viewer_id": viewer})
        full = state.get_state(viewer)
        if full.get(event_gallery.STATE_KEY) != gallery:
            raise RuntimeError("Archive was modified while collecting the result")
        owned = epithets.owned_ids(full, 1011)
        records = full[trained_chara.ROSTER_KEY]
        displayed = records[-1].get("nickname_id_array", [])
        if owned != [394] or displayed != [394]:
            raise RuntimeError(f"Unexpected epithets: account={owned}, veteran={displayed}")
        return {"scenario_id": scenario, "scenario": SCENARIOS[scenario],
                "completed": True, "gallery_unchanged": True, "epithets": displayed}
    finally:
        try:
            smt.clear_active_career(viewer)
        finally:
            state.delete_state(viewer)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", type=int, nargs="+", choices=list(SCENARIOS),
                        default=list(SCENARIOS))
    args = parser.parse_args()
    failed = False
    for scenario in args.scenarios:
        try:
            print(json.dumps(run_scenario(scenario), ensure_ascii=False), flush=True)
        except Exception as exc:
            failed = True
            print(json.dumps({"scenario_id": scenario, "error": str(exc)}, ensure_ascii=False), flush=True)
            traceback.print_exc()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
