import copy
import os
import unittest
from unittest.mock import patch

from app import home_notice_diagnostics as diag


class HomeNoticeDiagnosticsTests(unittest.TestCase):
    def test_selective_read_only_and_preserves_availability(self):
        response = {
            "data_headers": {"result_code": 1, "viewer_id": 987654321,
                             "sid": "SECRET", "servertime": 200},
            "data": {"user_last_checked_time_list": [{"type": 4, "last_checked_time": 100,
                                                     "viewer_id": 987654321}],
                     "music_list": [{"music_id": 90, "acquisition_time": "2026-12-20 10:00:00",
                                     "name": "SECRET"}],
                     "menu_badge_info": {"new_gacha_flag": 0, "present_num": 55},
                     "campaign_walking_load_info": {"walking_gauge": 50, "show_tips": False},
                     "transfer_event_info": {"transfer_event_id": 14,
                                             "transfer_event_home_detail_info": [
                                                 {"transfer_detail_id": 100, "exists_trained_chara": True,
                                                  "remaining_num": 3, "trained_chara_id": 987654321}]},
                     "user_info": {"name": "SECRET"}}}
        before = copy.deepcopy(response)
        with patch.dict(os.environ, {"UMA_HOME_NOTICE_DIAGNOSTICS": "1"}), \
             patch.object(diag.state, "load_lazy_key", return_value=200) as read, \
             self.assertLogs("uma-server", "INFO") as logs:
            diag.observe("umamusume/load/index", response)
        read.assert_called_once_with(987654321, "live_theater_last_checked_time")
        line = logs.output[0]
        self.assertIn("'local_concert_last_checked_time': 200", line)
        self.assertIn("'remaining_num': 3", line)
        self.assertIn("'new_gacha_flag': 0", line)
        for secret in ("SECRET", "987654321", "trained_chara_id", "present_num", "'music_id'"):
            self.assertNotIn(secret, line)
        self.assertEqual(response, before)

    def test_disabled_unrelated_and_refusal(self):
        response = {"data_headers": {"result_code": 1, "viewer_id": 1}, "data": {}}
        with patch.dict(os.environ, {"UMA_HOME_NOTICE_DIAGNOSTICS": "0"}), \
             patch.object(diag, "summarize") as summarize:
            diag.observe("load/index", response)
            summarize.assert_not_called()
        with patch.dict(os.environ, {"UMA_HOME_NOTICE_DIAGNOSTICS": "1"}), \
             patch.object(diag.state, "load_lazy_key") as read, \
             patch.object(diag.log, "info") as info:
            diag.observe("unrelated/index", response)
            info.assert_not_called()
            diag.observe("load/index", {"data_headers": {"result_code": 205, "viewer_id": 1}})
            read.assert_not_called()
            info.assert_called_once()

    def test_bounded_and_no_raw_strings(self):
        rows = [{"type": "PRIVATE", "last_checked_time": 10}] * 400
        summary = diag.summarize("load/index", {"data_headers": {"result_code": 1},
                                                  "data": {"user_last_checked_time_list": rows,
                                                           "transfer_event_info": None}})
        self.assertEqual(summary["user_last_checked_time_list"]["count"], 400)
        self.assertEqual(len(summary["user_last_checked_time_list"]["rows"]), 128)
        self.assertTrue(summary["user_last_checked_time_list"]["truncated"])
        self.assertNotIn("PRIVATE", str(summary))
        self.assertIsNone(summary["transfer_event_info"])
        self.assertNotIn("campaign_walking_load_info", summary)

    def test_diagnostic_failure_does_not_escape(self):
        with patch.dict(os.environ, {"UMA_HOME_NOTICE_DIAGNOSTICS": "1"}), \
             patch.object(diag, "summarize", side_effect=ValueError("SECRET")), \
             self.assertLogs("uma-server", "WARNING") as logs:
            diag.observe("load/index", {})
        self.assertNotIn("SECRET", logs.output[0])

    def test_existing_sqlite_state_is_read_only_and_region_isolated(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        from app import region, state
        from app.handlers import live_theater

        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(state, "_conns", {}), patch.object(state, "_text_cache", {}), \
             patch.object(state, "_data_versions", {}), \
             patch.object(state, "_db_path", side_effect=lambda: Path(tmp) / (region.CURRENT_REGION.get() + ".sqlite3")), \
             patch.dict(os.environ, {"UMA_HOME_NOTICE_DIAGNOSTICS": "1"}):
            connections = []
            try:
                for name, previous, now in (("global", 100, 200), ("jp", 300, 400)):
                    token = region.CURRENT_REGION.set(name)
                    try:
                        viewer = 901
                        state.save_state(viewer, {live_theater.CHECK_KEY: previous})
                        with patch.object(live_theater, "_servertime", return_value=now):
                            response = live_theater.handle_index({"viewer_id": viewer})
                        response["data_headers"]["viewer_id"] = viewer
                        before = state.snapshot_rows(viewer)
                        conn = state._conns[name]
                        connections.append(conn)
                        with self.assertLogs("uma-server", "INFO") as logs:
                            diag.observe("live_theater/index", response)
                        self.assertIn(f"'live_theater_last_checked_time': {previous}", logs.output[0])
                        self.assertIn(f"'local_concert_last_checked_time': {now}", logs.output[0])
                        self.assertEqual(state.snapshot_rows(viewer), before)
                        self.assertIs(state._conns[name], conn)
                    finally:
                        region.CURRENT_REGION.reset(token)
            finally:
                state.close()
            for conn in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    conn.execute("SELECT 1")
            for path in Path(tmp).glob("*.sqlite3"):
                path.unlink()
