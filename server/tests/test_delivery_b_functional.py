"""Maintenance regressions: no external service, no player files."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import activity_receipts, concerts, region, state
from app.handlers import gacha, live_theater, missions, note_archive, practice_race_lobby, stories, transfer


class ArchiveRules(unittest.TestCase):
    def test_duplicates_and_config(self):
        full = {"card_collection": [{"card_id": 1}, {"card_id": 1}],
                "support_card_collection": [{"support_card_id": 2}],
                "cloth_list_state": [{"cloth_id": 3}, {"cloth_id": 3}],
                "story_state": {"chara_cleared": [1, 1, True], "main_cleared": [1]}}
        with patch.object(note_archive.config, "get", return_value={"album": 123, "act": -1, "story": True}), \
             patch.object(note_archive.archive_directory, "card_score", return_value=0):
            summary = note_archive._score_summary(full, {}, [])
        self.assertEqual(summary["album"], {"score": 123, "number": 1})
        self.assertEqual(summary["act"], {"score": 750, "number": 1})
        self.assertEqual(summary["story"], {"score": 800, "number": 2})
        self.assertEqual(summary["gallery"], {"score": 250, "number": 1})

    def test_invalid_sync_no_score(self):
        note = {}
        note_archive._absorb_sync(note, {"add_voice_data_array": [
            {"chara_id": 1, "data_id": True}, {"chara_id": "1", "data_id": 2},
            {"chara_id": 1, "data_id": 2}, {"chara_id": 1, "data_id": 2}]})
        self.assertEqual(set(note["voices"]), {"1:2"})


class SocialReceipts(unittest.TestCase):
    def test_real_receipts_isolated_and_staged(self):
        with tempfile.TemporaryDirectory() as d, patch.object(region, "_DATA_ROOT", Path(d)), \
                patch.object(state, "_conns", {}), patch.object(state, "_text_cache", {}), \
                patch.object(state, "_data_versions", {}):
            try:
                with region.use_region("global"):
                    baseline = state.snapshot_rows(10)
                    with state.isolated(10, baseline) as staged:
                        actor = {}
                        activity_receipts.record(actor, 10, 20, "loan")
                        activity_receipts.record(actor, 10, 20, "loan")
                        activity_receipts.record(actor, 10, 20, "invitation", 12)
                        activity_receipts.record(actor, 10, 20, "invitation", 12)
                        activity_receipts.record(actor, 10, 10, "loan")
                        state.save_state(10, actor)
                    self.assertEqual(activity_receipts.count(20, "loan"), 0)
                    self.assertFalse(state.commit_rows(10, baseline, staged))
                    for cond, expected in ((600018, 2), (600025, 1)):
                        self.assertEqual(missions._exec_count_for(20, {},
                            {"condition_type": cond, "condition_value_1": 0}), expected)
                    self.assertEqual(activity_receipts.count(10, "loan"), 0)
                with region.use_region("jp"):
                    self.assertEqual(activity_receipts.count(20, "loan"), 0)
            finally:
                state.close()

    def test_invitation_saves_once_and_self_refused(self):
        lobby = {"partners": []}
        full = {}
        chara = {"trained_chara_id": 12}
        with patch.object(practice_race_lobby, "_load", return_value=(10, full, lobby)), \
             patch.object(state, "all_states_for_key", return_value={"20": [chara]}), \
             patch.object(practice_race_lobby.directory, "cards_for", return_value={}), \
             patch.object(practice_race_lobby, "_owner_info", return_value={}), \
             patch.object(state, "save_state") as save:
            for _ in range(2):
                result = practice_race_lobby.handle_save_partner(
                    {"viewer_id": 10, "target_viewer_id": 20, "target_trained_chara_id": 12})
                self.assertEqual(result["data_headers"]["result_code"], 1)
            self.assertEqual(full[activity_receipts.KEY]["20"]["invitations"], ["12"])
            self.assertNotEqual(practice_race_lobby.handle_save_partner(
                {"viewer_id": 10, "target_viewer_id": 10, "target_trained_chara_id": 12}
            )["data_headers"]["result_code"], 1)
            self.assertEqual(save.call_count, 2)


class EconomyRules(unittest.TestCase):
    def test_zero_weight_and_nonfinite(self):
        pool = [{"card_id": 1, "rarity": 1, "odds": 0},
                {"card_id": 2, "rarity": 2, "odds": 100}]
        with patch.object(gacha, "forced_ssr_rate", return_value=None), \
                patch.object(gacha.random, "random", return_value=0):
            self.assertEqual(gacha._draw_one(pool)["card_id"], 2)
            self.assertEqual(gacha._pick_tier(pool, {"1": 0, "2": 1})[0]["card_id"], 2)
        for val in ("nan", float("inf"), "xinf"):
            self.assertIsNone(gacha._resolve_weight(val, 1, 2, {}))

    def test_invalid_dedicated_ticket_before_payment(self):
        full = {"coin_info_state": {"coin": 0, "fcoin": 1000}}
        original = copy.deepcopy(full)
        banner = {"pool": [{"card_id": 1, "odds": 1, "rarity": 1}]}
        with patch.object(state, "get_state", return_value=full), \
             patch.object(state, "save_state") as save, \
             patch.object(gacha, "_visible_gacha_ids", return_value=None), \
             patch.object(gacha, "_banner", return_value=banner), \
             patch.object(gacha, "_player_pool", return_value=banner["pool"]), \
             patch.object(gacha, "_once_only_banners", return_value=set()), \
             patch.object(gacha, "_ticket_gated_banners", return_value={123: 113}):
            for item in (0, 111, True):
                result = gacha.handle_exec({"viewer_id": 1, "gacha_id": 123, "item_id": item})
                self.assertNotEqual(result["data_headers"]["result_code"], 1)
            self.assertEqual(full, original)
            save.assert_not_called()


class ContentRules(unittest.TestCase):
    def test_transfer_secondary_operand_refuses(self):
        row = {f"condition{i}_{k}": 0 for i in range(1, 6) for k in ("type", "value1", "value2")}
        ctype, field = next(iter(transfer._STAT_FIELD.items()))
        row.update(condition1_type=ctype, condition1_value1=20, condition1_value2=0)
        self.assertTrue(transfer._is_eligible(row, {field: 40}))
        row["condition1_value2"] = 10
        self.assertFalse(transfer._is_eligible(row, {field: 40}))

    def test_custom_rule_only_when_explicit_and_rank_consistent(self):
        row = {f"condition{i}_{k}": 0 for i in range(1, 6) for k in ("type", "value1", "value2")}
        row.update(condition1_type=99999, condition1_value1=20, condition1_value2=30)
        with patch.object(transfer.config, "get", return_value={"99999": {"field": "score", "op": "range"}}):
            self.assertTrue(transfer._is_eligible(row, {"score": 25}))
            self.assertEqual(transfer._achieved_rank(row, {"score": 25}), 1)
            self.assertFalse(transfer._is_eligible(row, {"score": 31}))
        with patch.object(transfer.config, "get", return_value={}):
            self.assertFalse(transfer._is_eligible(row, {"score": 25}))

    def test_story_ids_refuse_without_query(self):
        with patch.object(stories.master_data, "query_one") as query:
            for f in (stories.handle_first_clear, stories.handle_story_event_story_clear,
                      stories.handle_extra_story_first_clear):
                self.assertNotEqual(f({"viewer_id": 1, "episode_id": True})["data_headers"]["result_code"], 1)
            self.assertEqual(stories.clear_main_story({}, "1", {}), (False, []))
            query.assert_not_called()
        self.assertEqual(stories._extract_ids([True, 1, -3, {"id": 2}]), [1, 2])

    def test_formation_validates_ownership_and_preserves_old(self):
        full = {"music_list_state": [{"music_id": 10}],
                live_theater.SAVE_KEY: [{"music_id": 20, "members": []}]}
        with patch.object(state, "get_state", return_value=full), \
             patch.object(state, "save_state") as save, \
             patch.object(live_theater.master_data, "query_one", return_value={"music_id": 10}):
            self.assertNotEqual(live_theater.handle_live_start(
                {"viewer_id": 1, "live_theater_save_info": {"music_id": 99}})["data_headers"]["result_code"], 1)
            save.assert_not_called()
            self.assertEqual(live_theater.handle_live_start(
                {"viewer_id": 1, "live_theater_save_info": {"music_id": 10}})["data_headers"]["result_code"], 1)
            self.assertEqual([x["music_id"] for x in full[live_theater.SAVE_KEY]], [20, 10])

    def test_concert_respects_server_time(self):
        from app import patch as server_patch
        with patch.object(concerts, "_release", return_value=200), \
             patch.object(server_patch, "_servertime", return_value=199):
            self.assertFalse(concerts._available(1))
        with patch.object(concerts, "_release", return_value=200), \
             patch.object(server_patch, "_servertime", return_value=200):
            self.assertTrue(concerts._available(1))
