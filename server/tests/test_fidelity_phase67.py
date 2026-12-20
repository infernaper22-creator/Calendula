"""Career lifecycle and local roster integrity, independent of game formulas."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import state, region
from app.handlers import single_mode_team as sm, trained_chara as tc, idle_single_mode as idle
from app.handlers import archive_directory as ad, training_challenge


class CareerIntegrity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "jp").mkdir()
        for p in (patch.object(region, "_DATA_ROOT", root),
                  patch.object(state, "_conns", {}),
                  patch.object(state, "_text_cache", {})):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lambda: [c.close() for c in state._conns.values()])
        self.viewer = 929999999001
        self.parents = [{"trained_chara_id": 100001, "card_id": 100101,
                         "factor_info_array": [{"factor_id": 103}]},
                        {"trained_chara_id": 100002, "card_id": 100201,
                         "factor_info_array": [{"factor_id": 203}]}]
        state.save_state(self.viewer, {tc.ROSTER_KEY: copy.deepcopy(self.parents), "tp_test": 50})

    def test_only_live_owned_records_are_eligible_for_new_selection(self):
        st = state.get_state(self.viewer)
        st[tc.ROSTER_BACKUP_KEY] = [{"trained_chara_id": 900}]
        st["load_index"] = {"data": {"trained_chara": [{"trained_chara_id": 901}]}}
        state.save_state(self.viewer, st)
        self.assertEqual(set(sm._roster_by_trained_id(self.viewer, False)), {100001, 100002})
        self.assertEqual(set(sm._roster_by_trained_id(self.viewer)), {100001, 100002})

    def test_old_active_run_can_recover_its_own_saved_selection(self):
        st = state.get_state(self.viewer)
        st[tc.ROSTER_BACKUP_KEY] = [{"trained_chara_id": 900}, {"trained_chara_id": 901}]
        st[sm.STATE_KEY] = {"data": {"chara_info": {"turn": 20}}}
        st[sm.START_CHARA_STATE_KEY] = {"succession_trained_chara_id_1": 900}
        state.save_state(self.viewer, st)
        self.assertIn(900, sm._roster_by_trained_id(self.viewer))
        self.assertNotIn(901, sm._roster_by_trained_id(self.viewer))
        self.assertNotIn(900, sm._roster_by_trained_id(self.viewer, False))

    def test_frozen_parent_survives_retirement_and_is_cleared_per_run(self):
        st = state.get_state(self.viewer)
        st[sm.PARENT_SNAPSHOT_KEY] = copy.deepcopy(self.parents)
        st[sm.START_CHARA_STATE_KEY] = {"succession_trained_chara_id_1": 100001,
                                        "succession_trained_chara_id_2": 100002}
        st[sm.STATE_KEY] = {"data": {"chara_info": {"turn": 20}}}
        st[tc.ROSTER_KEY] = []
        state.save_state(self.viewer, st)
        frozen = sm._roster_by_trained_id(self.viewer)
        self.assertEqual(frozen[100001]["factor_info_array"], [{"factor_id": 103}])
        self.assertEqual(sm._lineage_factor_groups(self.viewer, state.get_state(self.viewer)), {1: 1, 2: 1})
        self.assertEqual(sm._roster_by_trained_id(self.viewer, False), {})
        self.assertIn(sm.PARENT_SNAPSHOT_KEY, sm.career_state_keys())
        sm.clear_active_career(self.viewer)
        self.assertNotIn(sm.PARENT_SNAPSHOT_KEY, state.get_state(self.viewer))

    def _payload(self, scenario=1):
        return {"viewer_id": self.viewer, "use_tp": 15,
                "start_chara": {"card_id": 100301, "scenario_id": scenario,
                                "succession_trained_chara_id_1": 100001,
                                "succession_trained_chara_id_2": 100002}}

    def test_manual_start_failure_does_not_spend_or_replace(self):
        st = state.get_state(self.viewer)
        st[sm.STATE_KEY] = {"data": {"chara_info": {"turn": 34}}}
        st[sm.START_CHARA_STATE_KEY] = {"card_id": 100101}
        state.save_state(self.viewer, st)
        initial = state.snapshot_rows(self.viewer)
        def spend(_viewer, full, *_):
            full["tp_test"] -= 15
            return True
        with patch.object(sm.career_campaigns, "validate_difficulty", return_value=True), \
             patch.object(training_challenge, "validate_start", return_value=None), \
             patch.object(sm, "_banned_deck_cards", return_value=set()), \
             patch.object(sm.stamina, "spend_career_tp", side_effect=spend), \
             patch.object(sm, "_seed_dynamic_career", side_effect=RuntimeError("test seed failure")), \
             self.assertLogs(sm.log, level="ERROR"):
            result = sm.handle_start(self._payload())
        self.assertNotEqual(result["data_headers"]["result_code"], 1)
        self.assertEqual(state.snapshot_rows(self.viewer), initial)

    def test_snapshot_and_boundary_across_five_scenarios(self):
        # Exercise only lifecycle; simulation mechanics are not substituted.
        def seed(viewer, start):
            current = state.get_state(viewer)
            self.assertEqual(current[sm.PARENT_SNAPSHOT_KEY], self.parents)
            current[sm.STATE_KEY] = {"data": {"chara_info": {"turn": 1, "scenario_id": start["scenario_id"]}}}
            current[sm.START_CHARA_STATE_KEY] = start
            state.save_state(viewer, current)
            return {"data_headers": {"result_code": 1}}
        def spend(_viewer, full, *_):
            full["tp_test"] -= 1
            return True
        with patch.object(sm.career_campaigns, "validate_difficulty", return_value=True), \
             patch.object(training_challenge, "validate_start", return_value=None), \
             patch.object(training_challenge, "bind_start"), \
             patch.object(sm, "_banned_deck_cards", return_value=set()), \
             patch.object(sm.stamina, "spend_career_tp", side_effect=spend), \
             patch.object(sm, "_seed_dynamic_career", side_effect=seed), \
             patch.object(sm.master_data, "has_table", return_value=False):
            for scenario in range(1,6):
                with self.subTest(scenario=scenario):
                    self.assertEqual(sm.handle_start(self._payload(scenario))["data_headers"]["result_code"], 1)
                    self.assertEqual(state.get_state(self.viewer)[sm.PARENT_SNAPSHOT_KEY], self.parents)
                    sm.clear_active_career(self.viewer)
        self.assertEqual(state.get_state(self.viewer)["tp_test"], 45)

    def test_completed_career_kept_on_failed_veteran_build(self):
        st = state.get_state(self.viewer)
        st[sm.STATE_KEY] = {"data": {"chara_info": {"turn": 78, "state": 3}}}
        st["career_factor_roll"] = {"factors": [{"factor_id": 103}]}
        st[sm.PARENT_SNAPSHOT_KEY] = self.parents
        state.save_state(self.viewer, st)
        before = state.snapshot_rows(self.viewer)
        with patch.object(tc, "_get_or_seed_roster", return_value=self.parents), \
             patch.object(tc, "build_trained_chara_from_career", side_effect=RuntimeError("test graduate failure")), \
             self.assertLogs(sm.log, level="ERROR"):
            result = sm.handle_finish({"viewer_id": self.viewer})
        self.assertNotEqual(result["data_headers"]["result_code"], 1)
        self.assertEqual(state.snapshot_rows(self.viewer), before)

    def test_factor_select_without_career_never_creates_orphan(self):
        before = state.snapshot_rows(self.viewer)
        with patch.object(sm, "_ensure_factor_roll") as roll:
            result = sm.handle_factor_select({"viewer_id": self.viewer})
            roll.assert_not_called()
        self.assertNotEqual(result["data_headers"]["result_code"], 1)
        self.assertEqual(state.snapshot_rows(self.viewer), before)

    def test_invalid_reroll_payment_does_not_spend(self):
        st = state.get_state(self.viewer)
        st[sm.STATE_KEY] = {"data": {"chara_info": {"turn": 78}}}
        state.save_state(self.viewer, st)
        before = state.snapshot_rows(self.viewer)
        roll = {"rolls": [{"lottery_id": 1, "factors": []}]}
        with patch.object(sm, "_ensure_factor_roll", return_value=roll), \
             patch.object(sm.stamina.TP, "spend") as spend:
            for amount in (-1, True, 1.5):
                result = sm.handle_factor_lottery({"viewer_id": self.viewer, "use_tp": amount})
                self.assertNotEqual(result["data_headers"]["result_code"], 1)
            spend.assert_not_called()
        self.assertEqual(state.snapshot_rows(self.viewer), before)

    def test_idle_cannot_convert_manual_career(self):
        st = state.get_state(self.viewer)
        st[sm.STATE_KEY] = {"data": {"chara_info": {"turn": 16}}}
        state.save_state(self.viewer, st)
        before = state.snapshot_rows(self.viewer)
        with patch.object(sm, "handle_start") as start, patch.object(idle.idle_jobs, "submit") as submit:
            result = idle.handle_start({"viewer_id": self.viewer, "single_mode_start_request_common":
                                        {"start_chara": {"card_id": 100101}}})
            start.assert_not_called()
            submit.assert_not_called()
        self.assertNotEqual(result["data_headers"]["result_code"], 1)
        self.assertEqual(state.snapshot_rows(self.viewer), before)

    def test_veteran_identifier_monotonic_even_after_retirement(self):
        st = {}
        old = {"trained_chara_id": 100005, "card_id": 100101, "scenario_id": 1, "rank_score": 50}
        ad.retire(st, [old], [100005])
        st[ad.HIDDEN_KEY] = []
        self.assertEqual(tc.reserve_career_id(st, []), 100006)
        self.assertEqual(tc.reserve_career_id(st, []), 100007)
        st[tc.CAREER_ID_HIGH_WATER_KEY] = tc.INJECT_ID_BASE - 1
        with self.assertRaises(RuntimeError):
            tc.reserve_career_id(st, [])

    def test_snapshot_regional_isolation(self):
        st = state.get_state(self.viewer)
        st[sm.PARENT_SNAPSHOT_KEY] = self.parents
        state.save_state(self.viewer, st)
        with region.use_region("jp"):
            state.save_state(self.viewer, {tc.ROSTER_KEY: []})
            self.assertEqual(sm._roster_by_trained_id(self.viewer), {})
        self.assertEqual(set(sm._roster_by_trained_id(self.viewer)), {100001, 100002})


if __name__ == "__main__":
    unittest.main()
