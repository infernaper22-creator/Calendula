"""Regression of the local Concert Theater Home notification."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import region, state
from app.handlers import live_theater, load


class ConcertHomeNoticeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for key in ("_conns", "_text_cache", "_data_versions"):
            p = patch.object(state, key, {})
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(region, "_DATA_ROOT", Path(self.temp.name))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(state.close)

    def home(self, viewer, rows=None):
        response = {"data": {"user_last_checked_time_list": copy.deepcopy(rows or []),
                             "music_list": [{"music_id": 1, "acquisition_time": "2026-12-20 00:00:00"}]}}
        load._overlay_concert_check(response, viewer)
        return response["data"]

    def visit(self, viewer, now):
        with patch.object(live_theater, "_servertime", return_value=now):
            return live_theater.handle_index({"viewer_id": viewer})["data"]

    def test_before_after_matches_captured_sequence(self):
        with region.use_region("global"):
            viewer = 901
            old, now = 1797786375, 1797786407
            other = {"type": 15, "last_checked_time": 1797368664}
            state.save_state(viewer, {live_theater.CHECK_KEY: old})
            self.assertEqual(self.home(viewer, [other])["user_last_checked_time_list"],
                             [other, {"type": 20, "last_checked_time": old}])
            self.assertEqual(self.visit(viewer, now)[live_theater.CHECK_KEY], old)
            before = state.snapshot_rows(viewer)
            for _ in range(3):
                self.assertEqual(self.home(viewer, [other])["user_last_checked_time_list"],
                                 [other, {"type": 20, "last_checked_time": now}])
            self.assertEqual(state.snapshot_rows(viewer), before)

    def test_unvisited_and_new_song_not_marked_by_home(self):
        with region.use_region("global"):
            viewer = 902
            state.save_state(viewer, {"music_list_state": [{"music_id": 1}]})
            self.assertEqual(self.home(viewer)["user_last_checked_time_list"], [])
            self.assertIsNone(state.load_lazy_key(viewer, live_theater.CHECK_KEY))
            self.visit(viewer, 100)
            current = state.get_state(viewer)
            current["music_list_state"].append({"music_id": 2})
            state.save_state(viewer, current)
            self.assertEqual(self.home(viewer)["user_last_checked_time_list"],
                             [{"type": 20, "last_checked_time": 100}])
            self.assertEqual(len(state.get_state(viewer)["music_list_state"]), 2)
            self.assertEqual(self.home(viewer)["music_list"][0]["music_id"], 1)

    def test_existing_rows_duplicate_prevention_and_clock_rollback(self):
        with region.use_region("global"):
            viewer = 903
            self.visit(viewer, 200)
            self.visit(viewer, 150)
            rows = [{"type": 15, "last_checked_time": 99},
                    {"type": 20, "last_checked_time": 1},
                    {"type": 30, "last_checked_time": 50},
                    {"type": 20, "last_checked_time": 2}]
            self.assertEqual(self.home(viewer, rows)["user_last_checked_time_list"],
                             [rows[0], {"type": 20, "last_checked_time": 200}, rows[2]])
            self.assertEqual(rows[1]["last_checked_time"], 1)

    def test_profile_and_region_isolation_and_restart(self):
        with region.use_region("global"):
            self.visit(904, 100)
            self.visit(905, 200)
        with region.use_region("jp"):
            self.assertEqual(self.home(904)["user_last_checked_time_list"], [])
            self.visit(904, 300)
        state.close()
        for reg, viewer, expected in (("global", 904, 100), ("global", 905, 200), ("jp", 904, 300)):
            with region.use_region(reg):
                self.assertEqual(self.home(viewer)["user_last_checked_time_list"],
                                 [{"type": 20, "last_checked_time": expected}])

    def test_invalid_stored_timestamp_does_not_overwrite_other_rows(self):
        with region.use_region("global"):
            for value in (None, 0, -1, True, "100"):
                state.save_state(906, {live_theater.CHECK_KEY: value})
                other = [{"type": 15, "last_checked_time": 50}]
                self.assertEqual(self.home(906, other)["user_last_checked_time_list"], other)

    def test_load_index_calls_overlay(self):
        # Exercise the actual load handler with a minimal local response,
        # avoiding unrelated career, social and master catalog side effects.
        with region.use_region("global"):
            viewer = 907
            state.save_state(viewer, {load.STATE_KEY: {"data": {"user_last_checked_time_list": []}},
                                      live_theater.CHECK_KEY: 100})
            from app import concerts, social, player_profiles
            from app.handlers import directory
            with patch.object(concerts, "on_login"), patch.object(load, "_overlay_live_data"), \
                 patch.object(social, "member_row", return_value=None), \
                 patch.object(directory, "publish", return_value=False), \
                 patch.object(player_profiles, "prepare"):
                response = load.handle_load_index({"viewer_id": viewer})
            self.assertEqual(response["data"]["user_last_checked_time_list"],
                             [{"type": 20, "last_checked_time": 100}])
            self.assertEqual(state.load_lazy_key(viewer, load.STATE_KEY)["data"]["user_last_checked_time_list"], [])


if __name__ == "__main__":
    unittest.main()
