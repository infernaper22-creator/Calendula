import threading
import unittest
from contextlib import nullcontext
from unittest.mock import patch

from app.handlers import idle_single_mode as idle


class _FakeThread:
    instances = []

    def __init__(self, target, args=(), kwargs=None, **_):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.started = False
        self.instances.append(self)

    def start(self):
        self.started = True


class IdleSingleModeAsyncTests(unittest.TestCase):
    def setUp(self):
        _FakeThread.instances.clear()

    def test_start_returns_progress_before_simulation_worker_runs(self):
        state = {
            idle.single_mode_team.STATE_KEY: {
                "data": {"chara_info": {"card_id": 105201, "scenario_id": 1, "turn": 1}}
            }
        }
        payload = {
            "viewer_id": 123,
            "single_mode_start_request_common": {
                "start_chara": {"card_id": 105201, "scenario_id": 1},
                "use_tp": 15,
            },
            "start_info": {"training_policy_param_rate_set_id": 3},
        }
        with patch.object(idle.state_store, "get_state", return_value=state), \
             patch.object(idle.state_store, "save_state"), \
             patch.object(idle.single_mode_team, "handle_start"), \
             patch.object(idle, "_account_reward_snapshot", return_value={}), \
             patch.object(idle.stamina, "spend_career_tp"), \
             patch.object(idle.stamina.TP, "read", return_value={"current_tp": 85}), \
             patch.object(idle, "Thread", _FakeThread), \
             patch.object(idle.time, "time", return_value=1000.0):
            response = idle.handle_start(payload)

        self.assertEqual(response["data_headers"]["result_code"], 1)
        self.assertEqual(response["data"]["progress_info"]["start_time"], idle._time_str(1000.0))
        self.assertEqual(response["data"]["progress_info"]["end_time"],
                         idle._time_str(1000.0 + idle._idle_ready_seconds()))
        self.assertEqual(len(_FakeThread.instances), 1)
        self.assertTrue(_FakeThread.instances[0].started)
        self.assertFalse(state[idle.IDLE_RUN_KEY]["simulation_complete"])

    def test_worker_persists_completed_result_and_waits_until_timer_target(self):
        target = 2000.0
        state = {idle.IDLE_RUN_KEY: {"ready_at": target, "start_chara": {"scenario_id": 1}}}
        with patch.object(idle.accounts, "viewer_lock", return_value=nullcontext()), \
             patch.object(idle.state_store, "get_state", return_value=state), \
             patch.object(idle.state_store, "save_state") as save, \
             patch.object(idle.independent_training_controller, "simulate",
                          return_value={"actions": 90, "turn": 78}), \
             patch.object(idle.time, "time", return_value=1900.0):
            idle._run_simulation_worker(123, {"training_policy_param_rate_set_id": 3})

        run = state[idle.IDLE_RUN_KEY]
        self.assertTrue(run["simulation_complete"])
        self.assertFalse(run["simulation_active"])
        self.assertEqual(run["simulation_result"], {"actions": 90, "turn": 78})
        self.assertEqual(run["ready_at"], target)
        save.assert_called_once()

    def test_worker_marks_failure_without_claiming_completion(self):
        state = {idle.IDLE_RUN_KEY: {"ready_at": 2000.0}}
        with patch.object(idle.accounts, "viewer_lock", return_value=nullcontext()), \
             patch.object(idle.state_store, "get_state", return_value=state), \
             patch.object(idle.state_store, "save_state") as save, \
             patch.object(idle.independent_training_controller, "simulate",
                          side_effect=RuntimeError("synthetic failure")):
            idle._run_simulation_worker(123, {})

        run = state[idle.IDLE_RUN_KEY]
        self.assertFalse(run["simulation_complete"])
        self.assertFalse(run["simulation_active"])
        self.assertTrue(run["simulation_failed"])
        self.assertIn("synthetic failure", run["simulation_error"])
        save.assert_called_once()

    def test_duplicate_start_reuses_existing_run_without_restarting_or_charging(self):
        state = {
            idle.IDLE_RUN_KEY: {
                "start_time": "2026-12-14 10:00:00",
                "end_time": "2026-12-14 10:00:10",
                "start_chara_info": {"card_id": 105201},
                "simulation_complete": False,
            },
            idle.single_mode_team.STATE_KEY: {"data": {"chara_info": {"card_id": 105201}}},
        }
        payload = {"viewer_id": 123}
        with patch.object(idle.state_store, "get_state", return_value=state), \
             patch.object(idle.stamina.TP, "read", return_value={"current_tp": 85}), \
             patch.object(idle.single_mode_team, "handle_start") as start, \
             patch.object(idle.stamina, "spend_career_tp") as spend, \
             patch.object(idle, "Thread", _FakeThread):
            response = idle.handle_start(payload)
        self.assertEqual(response["data"]["progress_info"]["chara_info"], {"card_id": 105201})
        start.assert_not_called()
        spend.assert_not_called()
        self.assertEqual(_FakeThread.instances, [])


if __name__ == "__main__":
    unittest.main()
