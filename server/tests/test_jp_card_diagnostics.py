import copy
import json
import sqlite3
import unittest
from unittest.mock import patch

from app import region
from app.jp import card_diagnostics as diag, schema


class JPCardDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE card_data (id INTEGER, chara_id INTEGER, default_rarity INTEGER);
            INSERT INTO card_data VALUES (100701, 1007, 2), (114501, 1145, 3),
                                         (114601, 1146, 3);
            CREATE TABLE card_rarity_data (card_id INTEGER, rarity INTEGER,
                                          get_dress_id_1 INTEGER, get_dress_id_2 INTEGER);
            INSERT INTO card_rarity_data VALUES (100701, 2, 0, 0),
                (114501, 3, 114510, 0), (114501, 4, 114511, 0),
                (114601, 3, 114610, 0);
        """)
        self.response = {"data_headers": {"result_code": 1, "viewer_id": 12345,
                                         "sid": "DO_NOT_LOG"},
                         "data": {"res_version": "10021525:testJP",
                                  "card_list": [
                                      {"card_id": 100701, "rarity": 2, "talent_level": 1,
                                       "create_time": "2026-09-01 14:09:15", "skill_data_array": []},
                                      {"card_id": 114501, "rarity": 3, "talent_level": 1,
                                       "skill_data_array": []}],
                                  "chara_list": [{"chara_id": 1007, "dress_id": 2,
                                                  "dress_color_id": 0},
                                                 {"chara_id": 1145, "dress_id": 2}],
                                  "cloth_list": [{"cloth_id": 101}],
                                  "card_dress_array": [],
                                  "release_card_array": [100701, 114501, 114601],
                                  "user_info": {"name": "DO_NOT_LOG"}}}
        self.patches = [
            patch.object(diag.master_data, "query_one",
                         side_effect=lambda sql, p: self.db.execute(sql, p).fetchone()),
            patch.object(diag.master_data, "query",
                         side_effect=lambda sql, p: self.db.execute(sql, p).fetchall()),
            patch.object(diag.config, "get", return_value="10021525:testJP"),
        ]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_selected_owned_locked_and_dresses_read_only(self):
        before = copy.deepcopy(self.response)
        report = diag.summarize(self.response, "100701,114501,114601", "load/index")
        old, new, locked = report["cards"]
        self.assertEqual(old["owned_rows"][0]["rarity"], 2)
        self.assertEqual(new["master_card"]["default_rarity"], 3)
        self.assertNotIn("create_time", new["owned_rows"][0])
        self.assertEqual(new["rarity_dress_ids_not_in_cloth_list"], [114510])
        self.assertEqual(new["chara_rows"], [{"chara_id": 1145, "dress_id": 2}])
        self.assertEqual(locked["owned_rows"], [])
        self.assertTrue(locked["released"])
        self.assertEqual(self.response, before)
        self.assertNotIn("DO_NOT_LOG", json.dumps(report))
        self.assertNotIn("viewer_id", json.dumps(report))

    def test_actual_jp_schema_distinguishes_missing_fields(self):
        with region.use_region("jp"):
            before = diag.summarize(self.response, "114501", "load/index")
            after = schema.conform("load/index", copy.deepcopy(self.response), True)
            wire = diag.summarize(after, "114501", "load/index")
        self.assertNotIn("create_time", before["cards"][0]["owned_rows"][0])
        self.assertIn("create_time", wire["cards"][0]["owned_rows"][0])
        self.assertNotIn("dress_color_id", before["cards"][0]["chara_rows"][0])
        self.assertEqual(wire["cards"][0]["chara_rows"][0]["dress_color_id"], 0)

    def test_release_endpoint_without_inventory(self):
        report = diag.summarize({"data_headers": {"result_code": 1},
                                "data": {"release_card_array": [114501]}},
                               "114501,114601", "card/get_release_card_array")
        self.assertEqual(report["cards"], [{"card_id": 114501, "released": True},
                                          {"card_id": 114601, "released": False}])
        self.assertIsNone(report["counts"]["card_list"])

    def test_opt_in_and_global_isolation(self):
        with patch.object(diag, "summarize", wraps=diag.summarize) as fn:
            with region.use_region("jp"), patch.dict(diag.os.environ, {diag._ENV: ""}):
                diag.observe("wire", "load/index", self.response)
            with region.use_region("global"), patch.dict(diag.os.environ, {diag._ENV: "114501"}):
                diag.observe("wire", "load/index", self.response)
            fn.assert_not_called()
            with region.use_region("jp"), patch.dict(diag.os.environ, {diag._ENV: "114501"}):
                with self.assertLogs("uma-server", level="INFO") as logs:
                    diag.observe("wire", "load/index", self.response)
                self.assertIn("[JP CARD META] stage=wire", logs.output[0])
                self.assertNotIn("DO_NOT_LOG", logs.output[0])
                self.assertNotIn("viewer_id", logs.output[0])

    def test_invalid_selector_and_master_failure_are_safe(self):
        self.assertEqual(diag._selected("111,secret", []), [])
        self.assertEqual(diag._selected(",".join(str(i) for i in range(13)), []), [])
        self.assertEqual(diag._selected("recent", self.response["data"]["card_list"]),
                         [114501, 100701])
        with patch.object(diag.master_data, "query_one", side_effect=RuntimeError("secret")):
            report = diag.summarize(self.response, "114501", "load/index")
        self.assertFalse(report["cards"][0]["master_available"])
        self.assertNotIn("secret", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
