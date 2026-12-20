"""Regression tests for the user's existing local functionality."""
import copy
from contextlib import closing
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app import event_engine
from app.handlers import campaign_walking as walking, gacha, live_theater, story_event
from app.handlers import single_mode_events as duel, single_mode_team as sm
from tools.validate_outing_catalog import inspect


class OutfitTests(unittest.TestCase):
    def test_explicit_tag_and_unlock(self):
        title = "Synthetic outfit event"
        key = event_engine.title_key(title)
        source = {key: {"section": "costume_events"}}
        with patch.object(event_engine, "_load"), patch.object(event_engine, "_CHARA_INDEX", {"100": source}), \
             patch.object(event_engine.gametora, "load_cached", return_value={key: {"choices": []}}):
            for rarity in (None, 1, 2):
                self.assertFalse(event_engine.costume_event_eligible({}, title, 100, rarity))
            for rarity in (3, 4, 5):
                self.assertTrue(event_engine.costume_event_eligible({}, title, 100, rarity))

    def test_ordinary_events_and_other_outfit(self):
        with patch.object(event_engine, "_load"), patch.object(event_engine, "_CHARA_INDEX", {}), \
             patch.object(event_engine.gametora, "load_cached", return_value={}):
            self.assertTrue(event_engine.costume_event_eligible({"section": "wchoice"}, "Synthetic common", 100, 1))
            self.assertFalse(event_engine.costume_event_eligible({"section": "version"}, "Synthetic other", 100, 5))


    def test_locked_event_not_queued_or_marked_fired(self):
        state = {}
        career = {"data": {"chara_info": {"card_id": 100101, "rarity": 2, "turn": 10}}}
        event = {"section": "costume_events", "choices": [{"label": "choice"}]}
        with patch.object(sm, "_chara_random_stories", return_value=((1, "synthetic"),)), \
             patch.object(event_engine, "resolve", return_value=event), \
             patch.object(event_engine, "costume_event_eligible", return_value=False) as eligible, \
             patch.object(sm, "_queue_turn_event") as queue:
            self.assertFalse(sm._maybe_fire_chara_random_event(state, career, {"data": {}}, force=True))
        eligible.assert_called_once_with(event, "synthetic", 100101, 2)
        queue.assert_not_called()
        self.assertNotIn(event_engine.FIRED_EVENTS_KEY, state)


class NoveltyTests(unittest.TestCase):
    def test_scout_acknowledges_only_returned_catalog_per_viewer(self):
        db = {"a": {}, "b": {}}
        offered = [10, 11]
        def get(viewer):
            return copy.deepcopy(db[viewer])
        def save(viewer, state):
            db[viewer] = copy.deepcopy(state)
        with patch.object(gacha, "visible_banner_ids", side_effect=lambda state: list(offered)), \
             patch.object(gacha.state_store, "get_state", side_effect=get), \
             patch.object(gacha.state_store, "save_state", side_effect=save):
            self.assertTrue(gacha.has_unseen_banners(db["a"]))
            self.assertTrue(gacha.has_unseen_banners(db["a"]))  # login is read-only
            self.assertEqual([x["id"] for x in gacha.handle_index({"viewer_id": "a"})["data"]["gacha_info_list"]], offered)
            self.assertFalse(gacha.has_unseen_banners(db["a"]))
            self.assertTrue(gacha.has_unseen_banners(db["b"]))
            offered[:] = [11, 12]
            self.assertTrue(gacha.has_unseen_banners(db["a"]))
            gacha.handle_index({"viewer_id": "a"})
            self.assertFalse(gacha.has_unseen_banners(db["a"]))
            offered[:] = []
            self.assertFalse(gacha.has_unseen_banners(db["b"]))

    def test_concert_visit_persists_despite_clock_rollback(self):
        state = {}
        def save(viewer, updated):
            state.clear()
            state.update(copy.deepcopy(updated))
        with patch.object(live_theater.state_store, "get_state", side_effect=lambda viewer: copy.deepcopy(state)), \
             patch.object(live_theater.state_store, "save_state", side_effect=save), \
             patch.object(live_theater, "_servertime", side_effect=[100, 200, 150, 300]):
            self.assertEqual(live_theater.handle_index({"viewer_id": 1})["data"][live_theater.CHECK_KEY], 100)
            self.assertEqual(live_theater.handle_index({"viewer_id": 1})["data"][live_theater.CHECK_KEY], 100)
            self.assertEqual(live_theater.handle_index({"viewer_id": 1})["data"][live_theater.CHECK_KEY], 200)
            self.assertEqual(state[live_theater.CHECK_KEY], 200)
            self.assertEqual(live_theater.handle_index({"viewer_id": 1})["data"][live_theater.CHECK_KEY], 200)

    def test_existing_story_event_visit_is_per_event(self):
        state = {}
        self.assertTrue(story_event._event_state(state, 10)[1])
        self.assertFalse(story_event._event_state(state, 10)[1])
        self.assertTrue(story_event._event_state(state, 11)[1])


class OutingTests(unittest.TestCase):
    def test_invalid_or_missing_locations_not_eligible(self):
        with patch.object(walking, "_chara_row", return_value={"location_1": 10, "location_2": 0, "location_3": 11}), \
             patch.object(walking, "_location_row", side_effect=lambda lid: {} if lid == 10 else None):
            self.assertEqual(walking.eligible_location_ids(1, 2), (10,))
        with patch.object(walking, "_chara_row", return_value=None):
            self.assertEqual(walking.eligible_location_ids(1, 2), ())

    def test_jp_uses_same_local_availability(self):
        from app.jp.features import const_walking
        with patch.object(const_walking, "_campaign_ids", return_value=[1, 2]), \
             patch.object(walking, "eligible_location_ids", side_effect=[(10,), ()]):
            self.assertEqual(const_walking._pairs(5), [(1, 10)])

    def test_readonly_inventory_and_explicit_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "catalog.sqlite"
            with closing(sqlite3.connect(p)) as db, db:
                db.execute("CREATE TABLE campaign_walking_location(id INTEGER)")
                db.execute("CREATE TABLE campaign_walking_chara(campaign_id, chara_id, location_1, location_2, location_3)")
                db.execute("INSERT INTO campaign_walking_location VALUES (10)")
                db.executemany("INSERT INTO campaign_walking_chara VALUES (?,?,?,?,?)",
                               [(1, 10, 10, 0, 0), (1, 20, 99, 0, 0), (2, 30, 10, 0, 0)])
            before = p.read_bytes()
            report = inspect(p, 1)
            self.assertEqual(report["eligible_character_ids"], [10])
            self.assertEqual(report["rows_without_valid_locations"], [20])
            self.assertEqual(p.read_bytes(), before)
            p.unlink()  # Windows requires all SQLite connections to be closed.


class DuelTests(unittest.TestCase):
    def test_two_preview_routes_use_pending_context_not_current_level(self):
        state = {sm.STATE_KEY: {"data": {"chara_info": {}}}, duel.VERSUS_LEVEL_KEY: 5}
        before = copy.deepcopy(state)
        pending = SimpleNamespace(payload={"stat_options": [2, 4, 5], "versus_level": 2})
        want = duel.duel_preview([2,4,5], 2)
        with patch.object(sm.state_store, "get_state", return_value=state), \
             patch.object(sm.career_events, "find", return_value=pending), \
             patch.object(sm.scenarios, "for_chara") as scenario:
            scenario.return_value.choice_reward_preview.return_value = None
            payload = {"viewer_id": 1, "event_id": duel.DUEL_EVENT_ID}
            self.assertEqual(sm.handle_get_choice_reward(payload)["data"]["choice_reward_array"], want)
            self.assertEqual(sm.handle_exec_command(payload)["data"]["choice_reward_array"], want)
        self.assertEqual(state, before)

    def test_existing_win_roll_uses_selected_stat_and_level(self):
        npc = duel.happy_meek_stats(2)
        key = "speed"
        equal = {key: npc[key]}
        self.assertAlmostEqual(duel.duel_win_probability(equal, 1, 2), .5)
        self.assertGreater(duel.duel_win_probability(equal, 1, 1), .5)
        stronger = {key: npc[key] + 100}
        weaker = {key: npc[key] - 100}
        with patch.object(duel.random, "random", return_value=.5):
            self.assertTrue(duel._duel_won(stronger, 1, 2))
            self.assertFalse(duel._duel_won(weaker, 1, 2))
