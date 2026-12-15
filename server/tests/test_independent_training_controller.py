import unittest
from unittest.mock import patch

from app.handlers import independent_training_controller as controller
from app.handlers.independent_training_controller import (
    choose_action, _scheduled_race, should_use_venus_wisdom,
    _priority_skill_ids, _prioritized_event_choice, reset_race_streak,
    _policy_weights, _stat_need_multipliers, _trackblazer_objective_race)


class IndependentTrainingControllerTests(unittest.TestCase):
    def setUp(self):
        self.home = {"command_info_array": [
            {"command_type": 1, "command_id": 101, "is_enable": 1,
             "params_inc_dec_info_array": [
                 {"target_type": 1, "value": 10}, {"target_type": 10, "value": -20}],
             "training_partner_array": [1], "tips_event_partner_array": [], "failure_rate": 0},
            {"command_type": 1, "command_id": 105, "is_enable": 1,
             "params_inc_dec_info_array": [
                 {"target_type": 2, "value": 15}, {"target_type": 10, "value": -20}],
             "training_partner_array": [], "tips_event_partner_array": [], "failure_rate": 0},
            {"command_type": 7, "command_id": 701, "is_enable": 1},
            {"command_type": 3, "command_id": 301, "is_enable": 1},
        ]}

    def test_scenario_adapters_are_available_for_global_1360(self):
        self.assertEqual(controller.unity_impl.PLAYING_STATE_TEAM_RACE, 7)
        self.assertEqual(controller.live_impl.PLAYING_STATE_BACKSTAGE, 10)
        self.assertTrue(callable(controller.unity_endpoints.handle_team_race_start))
        self.assertTrue(callable(controller.live_endpoints.handle_live_start))
        self.assertTrue(callable(controller.trackblazer_shop.buy))

    def test_aoharu_adapter_resolves_team_race_with_real_endpoint_sequence(self):
        ci = {"scenario_id": 2, "turn": 24, "playing_state": 7}
        career = {"data": {"chara_info": ci, "home_info": {}, "race_history": []}}
        full = {}
        response = {"response_code": 1,
                    "data_headers": {"result_code": 1}, "data": {}}
        offer = {"team_race_set_id": 501, "win_up_rank": 3}
        def start(_payload):
            ci["playing_state"] = 8
            return response
        def end(_payload):
            ci["playing_state"] = 9
            return response
        def out(_payload):
            ci["playing_state"] = 5
            return response
        with patch.object(controller, "_career", return_value=(full, career, ci)), \
             patch.object(controller, "_invoke", side_effect=lambda _v, _s, handler, payload: handler(payload)), \
             patch.object(controller, "_response_ok", return_value=True), \
             patch.object(controller.unity_impl, "state", return_value={}), \
             patch.object(controller.unity_impl, "offers", return_value=[offer]), \
             patch.object(controller.unity_endpoints, "handle_opponent_list", return_value=response), \
             patch.object(controller.unity_endpoints, "handle_team_race_start", side_effect=start) as race_start, \
             patch.object(controller.unity_endpoints, "handle_team_race_end", side_effect=end) as race_end, \
             patch.object(controller.unity_endpoints, "handle_team_race_out", side_effect=out) as race_out, \
             patch.object(controller, "_drain_events", return_value=response):
            result = controller._run_unity_team_race("viewer", 24, {})
        self.assertIs(result, response)
        race_start.assert_called_once()
        race_end.assert_called_once()
        race_out.assert_called_once()

    def test_grand_live_adapter_runs_concert_when_no_affordable_lessons(self):
        ci = {"scenario_id": 3, "turn": 24, "playing_state": 10, "vital": 60}
        career = {"data": {"chara_info": ci, "home_info": {}, "race_history": []}}
        full = {}
        response = {"response_code": 1,
                    "data_headers": {"result_code": 1}, "data": {}}
        with patch.object(controller, "_career", return_value=(full, career, ci)), \
             patch.object(controller, "_invoke", side_effect=lambda _v, _s, handler, payload: handler(payload)), \
             patch.object(controller.live_impl, "state", return_value={}), \
             patch.object(controller.live_impl, "ensure_board", return_value=[]), \
             patch.object(controller.live_endpoints, "handle_live_start", return_value=response) as live, \
             patch.object(controller, "_drain_events", return_value=response):
            result = controller._run_grand_live("viewer", 24, {})
        self.assertIs(result, response)
        live.assert_called_once()

    def test_trackblazer_shop_adapter_is_safe_with_empty_stock(self):
        full = {}
        ci = {"scenario_id": 4, "turn": 13}
        career = {"data": {"chara_info": ci}}
        with patch.object(controller.trackblazer_impl, "state", return_value={"offers": [], "coins": 0, "items": {}}), \
             patch.object(controller.trackblazer_shop, "refresh", return_value=False), \
             patch.object(controller.trackblazer_shop, "_catalogue", return_value={}), \
             patch.object(controller.state_store, "save_state"), \
             patch.object(controller, "_career", return_value=(full, career, ci)):
            self.assertEqual(controller._apply_trackblazer_shop(
                "viewer", full, career, ci, 13, "training"), (0, 0))

    def test_trackblazer_shop_uses_timed_buff_only_for_matching_action(self):
        full = {}
        ci = {"scenario_id": 4, "turn": 13}
        career = {"data": {"chara_info": ci}}
        st = {"offers": [{"item_id": 100, "shop_item_id": 7, "item_buy_num": 0,
                           "limit_buy_count": 1, "coin_num": 10}],
              "coins": 50, "items": {"100": 2}}
        calls = []
        def invoke(_viewer, suffix, _handler, payload):
            calls.append((suffix, payload))
            return {"response_code": 1, "data_headers": {"result_code": 1}, "data": {}}
        with patch.object(controller.trackblazer_impl, "state", return_value=st), \
             patch.object(controller.trackblazer_shop, "refresh"), \
             patch.object(controller.trackblazer_shop, "_catalogue", return_value={100: {"price": 10}}), \
             patch.object(controller.trackblazer_shop, "_effects_of", return_value=[{"effect_type": 13}]), \
             patch.object(controller.state_store, "save_state"), \
             patch.object(controller, "_career", return_value=(full, career, ci)), \
             patch.object(controller, "_invoke", side_effect=invoke), \
             patch.object(controller, "_response_ok", return_value=True):
            bought, used = controller._apply_trackblazer_shop(
                "viewer", full, career, ci, 13, "training")
        self.assertEqual((bought, used), (1, 1))
        self.assertEqual([x[0] for x in calls], ["multi_item_exchange2", "multi_item_use"])
        self.assertEqual(calls[1][1]["use_item_info_array"],
                         [{"item_id": 100, "use_num": 1, "current_num": 2}])

    def test_selects_highest_preview_value(self):
        self.assertEqual(choose_action(self.home, {"vital": 80}, 3)["command_id"], 105)


    def test_internal_calls_use_dispatch_post_processing(self):
        from types import SimpleNamespace
        ci = {"scenario_id": 4, "turn": 13}
        career = {"data": {"chara_info": ci}}
        response = {"response_code": 1, "data": {"chara_info": ci}}
        seen = {}
        def handler(payload):
            seen["endpoint_during_handler"] = controller.smt.CURRENT_ENDPOINT.get()
            return response
        with patch.object(controller, "_career", return_value=({}, career, ci)), \
             patch.object(controller.smt.scenarios, "for_chara", return_value=SimpleNamespace(endpoint_prefix="single_mode_free")), \
             patch.object(controller.smt.conditions, "begin_request") as begin, \
             patch.object(controller.smt.conditions, "guard_report", return_value=[]), \
             patch.object(controller.smt, "sync_chara_info", side_effect=lambda _v, endpoint, reply: seen.update(sync_endpoint=endpoint) or reply) as sync:
            result = controller._invoke("viewer", "exec_command", handler, {"x": 1})
        self.assertIs(result, response)
        self.assertEqual(seen["endpoint_during_handler"], "single_mode_free/exec_command")
        self.assertEqual(seen["sync_endpoint"], "single_mode_free/exec_command")
        begin.assert_called_once()
        sync.assert_called_once()
        self.assertEqual(controller.smt.CURRENT_ENDPOINT.get(), "")

    def test_scenario_calendar_uses_the_matching_global_turn_set(self):
        from app.handlers import single_mode_team as smt
        for scenario_id in range(1, 6):
            self.assertEqual(smt._turn_set_id_for({"scenario_id": scenario_id}), scenario_id)

    def test_race_handoff_reads_response_state_not_persisted_training_state(self):
        ci = {"scenario_id": 4, "turn": 12, "playing_state": 1}
        career = {"data": {"chara_info": ci, "race_history": []}}
        full = {}
        calls = []
        def invoke(_viewer, suffix, _handler, _payload):
            calls.append(suffix)
            state = 2 if suffix in ("check_event", "race_entry", "race_start") else (4 if suffix == "race_end" else 1)
            return {"response_code": 1, "data_headers": {"result_code": 1},
                    "data": {"chara_info": {"playing_state": state}, "unchecked_event_array": []}}
        with patch.object(controller, "_career", return_value=(full, career, ci)), \
             patch.object(controller, "_invoke", side_effect=invoke), \
             patch.object(controller, "_response_ok", return_value=True):
            controller._run_regular_race("viewer", 685, 12, {})
        self.assertEqual(calls, ["check_event", "race_entry", "race_start", "race_end", "race_out"])
        self.assertEqual(ci["playing_state"], 1)  # persisted training state is intentionally unchanged

    def test_trackblazer_objective_race_uses_master_point_values(self):
        full = {}
        career = {"data": {"race_history": []}}
        ci = {"scenario_id": 4, "turn": 22}
        with patch.object(controller.trackblazer_impl, "objective_target", return_value=60), \
             patch.object(controller.trackblazer_impl, "state", return_value={"win_points": 0}), \
             patch.object(controller.smt, "_build_race_condition_array", return_value=[
                 {"program_id": 100}, {"program_id": 200}]), \
             patch.object(controller.trackblazer_impl, "grade_of", side_effect=lambda pid: 100 if pid == 100 else 300), \
             patch.object(controller.trackblazer_impl, "win_points_for", side_effect=lambda grade, rank: 40 if grade == 100 else 24):
            self.assertEqual(_trackblazer_objective_race(full, career, ci, 22), 100)

    def test_trackblazer_rival_race_is_preferred_when_objective_race_is_due(self):
        full = {}
        career = {"data": {"race_history": []}}
        ci = {"scenario_id": 4, "turn": 22}
        with patch.object(controller.trackblazer_impl, "objective_target", return_value=200), \
             patch.object(controller.trackblazer_impl, "state", return_value={"win_points": 0}), \
             patch.object(controller.smt, "_build_race_condition_array", return_value=[
                 {"program_id": 100}, {"program_id": 200}]), \
             patch.object(controller.trackblazer_impl, "grade_of", return_value=100), \
             patch.object(controller.trackblazer_impl, "win_points_for", return_value=40), \
             patch.object(controller.trackblazer_impl, "rival_for_turn", return_value=[{"program_id": 200}]):
            self.assertEqual(_trackblazer_objective_race(full, career, ci, 22), 200)

    def test_trackblazer_objective_race_waits_when_points_are_sufficient(self):
        full = {}
        career = {"data": {"race_history": []}}
        ci = {"scenario_id": 4, "turn": 21}
        with patch.object(controller.trackblazer_impl, "objective_target", return_value=60), \
             patch.object(controller.trackblazer_impl, "state", return_value={"win_points": 55}), \
             patch.object(controller.smt, "_build_race_condition_array", return_value=[{"program_id": 100}]), \
             patch.object(controller.trackblazer_impl, "grade_of", return_value=100), \
             patch.object(controller.trackblazer_impl, "win_points_for", return_value=40):
            self.assertIsNone(_trackblazer_objective_race(full, career, ci, 21))


    def test_controller_reaches_turn_78_in_synthetic_orchestration(self):
        # This is deliberately a controller-flow harness, not a replacement
        # for a real Career integration run: the Career handlers are mocked.
        ci = {"scenario_id": 5, "turn": 1, "playing_state": 1, "state": 1,
              "vital": 80, "speed": 300, "stamina": 300, "power": 300,
              "guts": 300, "wiz": 300}
        career = {"data": {"chara_info": ci, "home_info": {}, "race_history": []}}
        full = {}
        response = {"response_code": 1,
                    "data_headers": {"result_code": 1, "notifications": {}},
                    "data": {}}
        executed = []

        def exec_command(payload):
            executed.append(int(ci["turn"]))
            ci["turn"] += 1
            if ci["turn"] >= 78:
                ci["state"] = 3
            return response

        ri = controller.venus_impl.RI
        with patch.object(controller, "_validate_venus_master"), \
             patch.object(controller, "_career", return_value=(full, career, ci)), \
             patch.object(controller, "_invoke", side_effect=lambda _v, _s, handler, payload: handler(payload)), \
             patch.object(controller, "_available_race_ids", return_value=set()), \
             patch.object(controller, "_use_ready_venus_wisdom", return_value=False), \
             patch.object(controller, "_reset_race_streak"), \
             patch.object(controller, "choose_action", return_value={
                 "command_type": 1, "command_id": 101}), \
             patch.object(ri, "career_over", side_effect=lambda state: int(state["turn"]) >= 78), \
             patch.object(controller.smt, "handle_load", return_value=response, create=True), \
             patch.object(controller.smt, "handle_exec_command", side_effect=exec_command, create=True), \
             patch.object(controller.smt, "_race_for_turn", return_value=None, create=True):
            result = controller.simulate("synthetic-viewer", {"training_policy_param_rate_set_id": 3})

        self.assertTrue(result["completed"])
        self.assertEqual(result["turn"], 78)
        self.assertEqual(result["actions"], 77)
        self.assertEqual(executed, list(range(1, 78)))

    def test_policy_profiles_have_expected_relative_priorities(self):
        balanced = _policy_weights(3)
        stamina = _policy_weights(1)
        sprint = _policy_weights(2)
        self.assertEqual(len(set(round(v, 6) for v in balanced.values())), 1)
        self.assertGreater(stamina["stamina"], stamina["speed"])
        self.assertGreater(sprint["speed"], sprint["stamina"])
        self.assertGreater(sprint["power"], sprint["guts"])

    def test_stat_deficit_adjustment_favors_underdeveloped_attributes(self):
        weights = _policy_weights(3)
        need = _stat_need_multipliers({
            "speed": 1000, "stamina": 100, "power": 100,
            "guts": 100, "wiz": 100,
        }, weights)
        self.assertLess(need["speed"], need["stamina"])
        self.assertGreaterEqual(min(need.values()), 0.65)
        self.assertLessEqual(max(need.values()), 1.50)

    def test_stamina_and_sprint_profiles_change_training_choice(self):
        home = {"command_info_array": [
            {"command_type": 1, "command_id": 101, "is_enable": 1,
             "params_inc_dec_info_array": [{"target_type": 1, "value": 10}]},
            {"command_type": 1, "command_id": 105, "is_enable": 1,
             "params_inc_dec_info_array": [{"target_type": 2, "value": 10}]},
        ]}
        stats = {"vital": 80, "speed": 300, "stamina": 300,
                 "power": 300, "guts": 300, "wiz": 300}
        self.assertEqual(choose_action(home, stats, 1)["command_id"], 105)
        self.assertEqual(choose_action(home, stats, 2)["command_id"], 101)

    def test_low_vital_selects_rest(self):
        self.assertEqual(choose_action(self.home, {"vital": 20}, 3)["command_id"], 701)

    def test_medium_vital_selects_outing(self):
        self.assertEqual(choose_action(self.home, {"vital": 40}, 3)["command_id"], 301)

    def test_ignores_disabled_commands(self):
        home = {"command_info_array": [
            {"command_type": 1, "command_id": 101, "is_enable": 0,
             "params_inc_dec_info_array": [{"target_type": 1, "value": 999}]},
            {"command_type": 1, "command_id": 105, "is_enable": 1,
             "params_inc_dec_info_array": [{"target_type": 2, "value": 1}]},
        ]}
        self.assertEqual(choose_action(home, {"vital": 80}, 3)["command_id"], 105)

    def test_venus_wisdom_is_used_once_when_ready(self):
        self.assertTrue(should_use_venus_wisdom(True, 0, 0, 24))
        self.assertFalse(should_use_venus_wisdom(False, 0, 0, 24))

    def test_venus_wisdom_is_not_reused_in_same_turn(self):
        self.assertFalse(should_use_venus_wisdom(True, 24, 24, 24))
        self.assertFalse(should_use_venus_wisdom(True, 0, 24, 24))
        self.assertTrue(should_use_venus_wisdom(True, 24, 24, 25))

    def test_priority_skill_ids_accepts_wire_objects_and_caps_at_ten(self):
        info = {"priority_skill_array": [
            {"skill_id": 200581}, 200582, {"id": 200581},
            *range(200600, 200609), 200700]}
        self.assertEqual(_priority_skill_ids(info),
                         [200581, 200582, 200600, 200601, 200602,
                          200603, 200604, 200605, 200606, 200607])

    def test_event_choice_lookup_does_not_shadow_career_function(self):
        ci = {"scenario_id": 1, "turn": 10}
        full = {"career": "state"}
        event = {"choices": [{"effects": []}, {"effects": []}]}
        with patch.object(controller, "_career", return_value=(full, {}, ci)) as career, \
             patch.object(controller.smt, "_career_event_from_ctx", return_value=(event, {})), \
             patch.object(controller, "_prioritized_event_choice", return_value=2):
            selected = controller._event_choice(
                {"event_contents_info": {"choice_array": [{}, {}]}, "event_id": 123},
                "viewer", {"priority_skill_array": [200581]})
        self.assertEqual(selected, 2)
        career.assert_called_once_with("viewer")

    def test_event_choice_prefers_requested_skill_hint(self):
        event = {"choices": [
            {"effects": [{"type": "speed", "value": "+10"}]},
            {"effects": [{"type": "skill_hint", "skill_id": 200581, "value": 1}]},
        ]}
        self.assertEqual(_prioritized_event_choice(
            event, {"skill_array": [], "skill_tips_array": []},
            {"priority_skill_array": [200581]}), 2)

    def test_event_choice_supports_random_skill_hint_options(self):
        event = {"choices": [
            {"effects": [{"type": "skill_hint_or", "options": [
                {"skill_id": 200581, "value": 1},
                {"skill_id": 200582, "value": 1}]}]},
        ]}
        self.assertEqual(_prioritized_event_choice(
            event, {"skill_array": [], "skill_tips_array": []},
            {"priority_skill_array": [200582]}), 1)

    def test_non_race_action_resets_consecutive_race_counter(self):
        run = {"consecutive_races": 4}
        self.assertTrue(reset_race_streak(run))
        self.assertEqual(run["consecutive_races"], 0)
        self.assertFalse(reset_race_streak(run))

    def test_scheduled_race_matches_year_and_availability(self):
        info = {"race_array": [
            {"year": 1, "program_id": 831},
            {"year": 3, "program_id": 81},
        ]}
        self.assertEqual(_scheduled_race(info, 12, {831, 81}, set()), 831)
        self.assertEqual(_scheduled_race(info, 60, {831, 81}, set()), 81)
        self.assertIsNone(_scheduled_race(info, 12, {81}, set()))

    def test_scheduled_race_is_not_repeated(self):
        info = {"race_array": [{"year": 1, "program_id": 831}]}
        self.assertIsNone(_scheduled_race(info, 12, {831}, {(1, 831)}))


if __name__ == "__main__":
    unittest.main()
