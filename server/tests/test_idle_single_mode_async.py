import threading
import copy
import json
from pathlib import Path
import msgpack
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
        state = {}
        def seed_career(_payload):
            state[idle.single_mode_team.STATE_KEY] = {
                "data": {"chara_info": {"card_id": 105201, "scenario_id": 1, "turn": 1}}
            }
            return {"data_headers": {"result_code": 1}}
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
             patch.object(idle.single_mode_team, "handle_start", side_effect=seed_career), \
             patch.object(idle, "_account_reward_snapshot", return_value={}), \
             patch.object(idle.stamina, "spend_career_tp"), \
             patch.object(idle.stamina.TP, "read", return_value={"current_tp": 85}), \
             patch.object(idle.idle_jobs, "submit"), \
             patch.object(idle.time, "time", return_value=1000.0):
            response = idle._prepare_start(payload)

        self.assertEqual(response["data_headers"]["result_code"], 1)
        self.assertEqual(response["data"]["progress_info"]["start_time"], idle._time_str(1000.0))
        self.assertEqual(response["data"]["progress_info"]["end_time"],
                         idle._time_str(1000.0 + idle._idle_ready_seconds()))
        self.assertTrue(state[idle.IDLE_RUN_KEY]["job_id"])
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
            idle._simulate_and_finish(123, {"training_policy_param_rate_set_id": 3})

        run = state[idle.IDLE_RUN_KEY]
        self.assertTrue(run["simulation_complete"])
        self.assertFalse(run["simulation_active"])
        self.assertEqual(run["simulation_result"], {"actions": 90, "turn": 78})
        self.assertEqual(run["ready_at"], target)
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
             patch.object(idle.idle_jobs, "submit"):
            response = idle._prepare_start(payload)
        self.assertEqual(response["data"]["progress_info"]["chara_info"], {"card_id": 105201})
        start.assert_not_called()
        spend.assert_not_called()
        self.assertEqual(_FakeThread.instances, [])


    def _finished_state(self):
        return {
            idle.IDLE_RUN_KEY: {"simulation_complete": True, "ready_at": 1,
                "start_chara_info": {"speed": 120, "skill_point": 150, "fans": 1},
                "account_reward_snapshot": {"items": {"59": 100, "60": 5},
                                            "pieces": {"1": 10}, "fcoin": 20}},
            idle.single_mode_team.STATE_KEY: {"data": {
                "chara_info": {"speed": 400, "skill_point": 110, "fans": 1200,
                               "turn": 78, "state": 3},
                "prev_chara_grade": None,
                "race_history": [{"turn": 12, "program_id": 100, "weather": 1,
                    "ground_condition": 1, "running_style": 2, "result_rank": 1,
                    "frame_order": 2, "npc_count": 10, "fans_after": 1200,
                    "idle_race_reward_info": {"result_time": 11234, "gained_fans": 1199,
                       "race_reward": [{"item_type":1,"item_id":59,"item_num":8}]}}]}},
            "item_list_state": [{"item_id":59,"number":108},{"item_id":60,"number":5}],
            "piece_list_state": [{"piece_id":1,"piece_num":10}],
            "coin_info_state": {"fcoin":22}
        }

    def test_idle_end_messagepack_shape_for_all_result_endpoints(self):
        state = self._finished_state()
        original = copy.deepcopy(state)
        schema = json.loads((Path(__file__).resolve().parents[1] /
                 "data/jp/response_schema.json").read_text(encoding="utf-8"))
        progress_schema = schema["endpoints"]["idle_single_mode/end"]["f"]["progress_log_info"]
        def assert_shape(node, spec, path="progress"):
            types = {"map":dict,"array":list,"int":int,"str":str,"bool":bool,"nil":type(None)}
            self.assertIs(type(node),types[spec["t"]],path)
            if spec["t"] == "map":
                for k,sub in spec["f"].items():
                    self.assertIn(k,node,path)
                    assert_shape(node[k],sub,path+"."+k)
            if spec["t"] == "array" and spec.get("e"):
                for i,x in enumerate(node):
                    assert_shape(x,spec["e"],path+"[]")
        with patch.object(idle.state_store,"get_state",return_value=state), \
             patch.object(idle.state_store,"save_state") as save, \
             patch.object(idle.single_mode_team.trained_chara,"_win_saddles_from_results", return_value=[]):
            results = [f({"viewer_id":123}) for f in
                       (idle.handle_end,idle.handle_result,idle.handle_check_progress_log,idle.handle_end)]
        self.assertTrue(all(x==results[0] for x in results))
        data=msgpack.unpackb(msgpack.packb(results[0]["data"],use_bin_type=True),raw=False)
        log=data["progress_log_info"]
        self.assertEqual(log["event_gain_info"]["skill_point"],-40)
        self.assertEqual(log["succession_gain_info"]["skill_point"],0)
        self.assertEqual(log["event_gain_info"]["speed"],{"sign":1,"value":280})
        self.assertNotEqual(msgpack.packb(log["event_gain_info"]["skill_point"])[0],0x82)
        assert_shape(log,progress_schema)
        self.assertEqual(log["race_history_array"][0]["race_reward_info"]["race_reward"][0]["item_num"],8)
        self.assertNotIn("fans_after",log["race_history_array"][0]["race_history"])
        self.assertEqual(data["end_info"]["reward_summary_info"]["add_item_list"],[{"item_id":59,"number":8}])
        self.assertEqual(data["end_info"]["reward_summary_info"]["add_piece_list"],[])
        self.assertEqual(data["end_info"]["reward_summary_info"]["add_fcoin"],2)
        self.assertEqual(state,original)
        save.assert_not_called()

    def test_snapshot_json_roundtrip_and_missing_baseline(self):
        st=self._finished_state()
        old={"items":{59:100,60:5},"pieces":{1:8},"fcoin":20}
        persisted=json.loads(json.dumps(old))
        self.assertEqual(idle._account_reward_summary(st,old,0),idle._account_reward_summary(st,persisted,0))
        result=idle._account_reward_summary(st,persisted,0)
        self.assertEqual(result["add_piece_list"],[{"piece_id":1,"piece_num":2}])
        empty=idle._account_reward_summary(st,{},0)
        self.assertEqual(empty["add_item_list"],[])
        self.assertEqual(empty["add_piece_list"],[])
        self.assertEqual(empty["add_fcoin"],0)

    def test_completed_worker_freezes_rewards_and_does_not_reroll(self):
        state=self._finished_state()
        run=state[idle.IDLE_RUN_KEY]
        with patch.object(idle.accounts,"viewer_lock",return_value=nullcontext()), \
             patch.object(idle.state_store,"get_state",return_value=state), \
             patch.object(idle.state_store,"save_state"), \
             patch.object(idle.independent_training_controller,"simulate",return_value={"completed":True}), \
             patch.object(idle.time,"time",return_value=1000), \
             patch.object(idle.single_mode_team.trained_chara,"_win_saddles_from_results",return_value=[]):
            idle._simulate_and_finish(123,{})
            saved=copy.deepcopy(run["account_reward_summary"])
            state["item_list_state"][0]["number"]+=1000
            self.assertEqual(idle.handle_end({"viewer_id":123})["data"]["end_info"]["reward_summary_info"],saved)
        self.assertEqual(saved["add_item_list"],[{"item_id":59,"number":8}])

    def test_old_race_history_no_invented_drops_and_normal_projection(self):
        st=self._finished_state()
        history=st[idle.single_mode_team.STATE_KEY]["data"]["race_history"]
        del history[0]["idle_race_reward_info"]
        self.assertEqual(idle._idle_race_history(history)[0]["race_reward_info"]["race_reward"],[])
        idle.single_mode_team._record_idle_race_reward(st,history,12,100,{"gained_fans":1199})
        self.assertNotIn("idle_race_reward_info",history[0])  # completed, not simulating
        st[idle.IDLE_RUN_KEY]["simulation_active"]=True
        idle.single_mode_team._record_idle_race_reward(st,history,12,101,{"gained_fans":1199})
        self.assertNotIn("idle_race_reward_info",history[0])  # wrong program
        idle.single_mode_team._record_idle_race_reward(st,history,12,100,{"gained_fans":1199})
        self.assertEqual(idle._idle_race_history(history)[0]["race_reward_info"]["gained_fans"],1199)
        self.assertNotIn("idle_race_reward_info",idle.single_mode_team._wire_race_history(history)[0])

    def test_not_ready_and_already_collected_refuse(self):
        st=self._finished_state()
        with patch.object(idle.state_store,"get_state",return_value=st):
            st[idle.IDLE_RUN_KEY]["simulation_complete"]=False
            self.assertEqual(idle.handle_end({"viewer_id":123})["data_headers"]["result_code"],205)
            st[idle.IDLE_RUN_KEY]["simulation_complete"]=True
            del st[idle.single_mode_team.STATE_KEY]
            self.assertEqual(idle.handle_end({"viewer_id":123})["data_headers"]["result_code"],205)


if __name__ == "__main__":
    unittest.main()
