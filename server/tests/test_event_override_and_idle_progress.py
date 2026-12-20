"""Regression tests against the supplied Global master, with mock account writes."""
import sqlite3
import unittest
from unittest.mock import patch

from app import custom_support as C, epithets, event_gallery, master_data as M
from app import config, event_schedule, region
from app.handlers import limited_shop, single_mode_team as smt


class EventOverrideTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        M.get_connection().backup(self.db)

    def tearDown(self):
        self.db.close()

    def test_selected_limited_replaces_official_campaign(self):
        # The attached Global master has overlapping official/campaign dates
        # on this date; after a private override only the chosen one is active.
        selected = {"kind": "limited", "id": 3,
                    "start_date": "2026-12-18", "end_date": "2026-12-25"}
        now = C._date_epoch("2026-12-19", "test")
        C._apply_event_window_overrides(self.db, [selected])
        active = [r[0] for r in self.db.execute(
            "SELECT id FROM limited_exchange WHERE start_date<=? AND end_date>=?", (now, now))]
        self.assertEqual(active, [3])
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertNotEqual(M.get_connection().execute(
            "SELECT start_date FROM limited_exchange WHERE id=3").fetchone()[0], C._date_epoch("2026-12-18", "test"))

    def test_overwrite_all_disables_unselected_but_not_unmanaged(self):
        selected = {"kind": "limited", "id": 3,
                    "start_date": "2026-12-18", "end_date": "2026-12-25"}
        official = list(self.db.execute("SELECT campaign_id,start_time,end_time FROM campaign_data WHERE effect_type_1=8"))
        C._apply_event_window_overrides(self.db, [selected], overwrite_all=True)
        for table, end in (("story_event_data", "end_date"), ("transfer_event_data", "end_date")):
            self.assertEqual(self.db.execute(f"SELECT MAX({end}) FROM {table}").fetchone()[0], 2)
        self.assertEqual(list(self.db.execute(
            "SELECT campaign_id,start_time,end_time FROM campaign_data WHERE effect_type_1=8")), official)

    def test_unselected_without_overwrite_keeps_official_dates(self):
        before = self.db.execute("SELECT MAX(end_date) FROM story_event_data").fetchone()[0]
        C._apply_event_window_overrides(self.db, [], overwrite_all=False)
        self.assertEqual(self.db.execute("SELECT MAX(end_date) FROM story_event_data").fetchone()[0], before)

    def test_forced_historical_shop_uses_selected_pool_and_resets_stale_goods(self):
        values = {"limited_exchange_id": 3, "limited_exchange_force": True}
        now = C._date_epoch("2026-12-19", "test")
        with patch.object(config, "get", side_effect=lambda k,d=None: values.get(k,d)), \
             patch.object(C, "manifest", return_value={"event_window_overrides": [
                 {"kind":"limited", "id":3, "end_date":"2026-12-25"}]}):
            camp = limited_shop._campaign(now)
            self.assertEqual(camp["id"], 3)
            self.assertGreater(camp["end_date"], now)
            self.assertEqual(len(camp["slots"]), 7)
            state = {limited_shop.STATE_KEY: {"limited_exchange_id":6, "day":0,
                     "open_count":2, "goods":[{"reward_id":1}]}, "unrelated":"keep"}
            shop = limited_shop._state(state, 3)
            self.assertEqual(shop["goods"], [])
            self.assertEqual(shop["open_count"], 0)
            self.assertEqual(state["unrelated"], "keep")

    def test_selected_misc_effect_overrides_natural_schedule(self):
        row = M.get_connection().execute("SELECT campaign_id FROM campaign_data WHERE effect_type_1=2 ORDER BY campaign_id LIMIT 1").fetchone()
        selected = int(row[0])
        values = {"misc_campaign_ids":[selected], "misc_campaign_force":True, "event_overwrite_all":True}
        with patch.object(config, "get", side_effect=lambda k,d=None: values.get(k,d)):
            self.assertEqual([r["campaign_id"] for r in event_schedule.active_campaign_rows(2, 1)], [selected])
            self.assertEqual(event_schedule.active_campaign_rows(4, 1), [])


class IndependentProgressTests(unittest.TestCase):
    def test_only_independent_epithet_available_at_finish(self):
        facts = {"career_complete": True, "independent_training": True, "fans": 99999999}
        self.assertEqual(epithets.earned_ids(facts), [394])
        full = {"idle_single_mode_run": {"simulation_complete": True},
                epithets.EPITHET_STATE_KEY: {"1011": [123]}}
        self.assertEqual(epithets.award_for_career(full, {}, {"card_id":101101}, facts), [394])
        self.assertEqual(full[epithets.EPITHET_STATE_KEY]["1011"], [123,394])
        self.assertEqual(epithets.award_for_career(full, {}, {"card_id":101101}, facts), [])
        self.assertNotIn(394, epithets.earned_ids({"career_complete": True, "independent_training":False}))

    def test_gallery_skips_independent_even_after_simulation_and_manual_still_adds(self):
        story = M.get_connection().execute("SELECT story_id FROM single_mode_story_data LIMIT 1").fetchone()[0]
        full = {event_gallery.STATE_KEY: {"999": [1,"previous",0]},
                "idle_single_mode_run": {"simulation_complete":True, "simulation_active":False}}
        response = {"data": {"unchecked_event_array":[{"story_id":story}],
                             "chara_info":{"card_id":101101}}}
        with patch.object(event_gallery.state_store,"get_state", return_value=full), \
             patch.object(event_gallery.state_store,"save_state") as save:
            event_gallery.record_served(100, response)
            self.assertEqual(full[event_gallery.STATE_KEY], {"999":[1,"previous",0]})
            save.assert_not_called()
            del full["idle_single_mode_run"]
            event_gallery.record_served(100, response)
            self.assertIn(str(story), full[event_gallery.STATE_KEY])
            save.assert_called_once()

    def test_trackblazer_does_not_award_midrun_epithet(self):
        full = {"idle_single_mode_run":{"simulation_active":True}}
        career = {"data":{"chara_info":{"scenario_id":4}}}
        with patch.object(epithets,"newly_completed_in_run") as evaluate:
            self.assertEqual(smt._maybe_fire_epithet_events(full, career, {}), 0)
            evaluate.assert_not_called()

    def test_fast_skip_setting_persists_and_is_mirrored_on_global(self):
        full = {smt.STATE_KEY: {"data": {"chara_info":{"turn":5}}}}
        with patch.object(region,"PROCESS_REGION","global"), \
             patch.object(smt.state_store,"get_state",return_value=full), \
             patch.object(smt.state_store,"save_state") as save, \
             patch.object(smt,"_load_ura_race_seed",return_value={"data":{}}):
            response = smt.handle_change_short_cut({"viewer_id":123,"short_cut_state":2})
            self.assertEqual(full[smt.SHORT_CUT_KEY], 2)
            self.assertEqual(response["data"]["chara_info"]["short_cut_state"],2)
            save.assert_called_once()
            load = {"data":{"chara_info":{}, "single_mode_load_common":{"chara_info":{}}}}
            smt._stamp_short_cut(123,load)
            self.assertEqual(load["data"]["chara_info"]["short_cut_state"],2)
            self.assertEqual(load["data"]["single_mode_load_common"]["chara_info"]["short_cut_state"],2)
            self.assertIn(smt.SHORT_CUT_KEY, smt._CAREER_STATE_KEYS())


if __name__ == "__main__":
    unittest.main()
