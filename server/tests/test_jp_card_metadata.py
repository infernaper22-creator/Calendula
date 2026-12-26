import copy
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import master_data, region, state
from app import card_metadata as meta
from app.jp import schema
from app.handlers import gacha, shop

NOW = "2026-12-26 22:34:22"


class JPCardMetadataTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE chara_data (id INTEGER, start_date TEXT);
            CREATE TABLE gacha_piece (rarity INTEGER, piece_num INTEGER);
            INSERT INTO gacha_piece VALUES (3,20);
            CREATE TABLE card_data (id INTEGER, chara_id INTEGER);
            INSERT INTO card_data VALUES (100701,1007),(107501,1075),
                (114901,1149),(114401,1144),(114402,1144),(114601,1146);
            CREATE TABLE card_rarity_data (card_id INTEGER, rarity INTEGER,
                    get_dress_id_1 INTEGER, get_dress_id_2 INTEGER);
            INSERT INTO card_rarity_data VALUES
                (100701,2,101,0),(100701,3,101,100701),
                (107501,3,101,107501),(107501,4,101,107501),(107501,5,101,107501),
                (114901,3,101,114901),(114901,5,101,114901),
                (114401,3,101,114401),(114401,5,101,114401),
                (114402,3,101,114440),(114402,4,114441,0),
                (114601,3,101,114601);
        """)
        query = patch.object(master_data, "query",
                             side_effect=lambda sql, p=(): self.db.execute(sql, p).fetchall())
        self.query = query.start()
        self.addCleanup(query.stop)
        query_one = patch.object(master_data, "query_one",
                                 side_effect=lambda sql, p=(): self.db.execute(sql, p).fetchone())
        query_one.start()
        self.addCleanup(query_one.stop)
        self.saved = {
            "card_collection": [
                meta.new_card(100701, 2, "2026-09-01 14:09:15"),
                *[{**meta.new_card(cid, 5, NOW), "talent_level": 7,
                   "skill_data_array": [{"skill_id": 123, "level": 5}]}
                  for cid in (107501, 114901, 114401)]],
            "chara_collection": [
                {"chara_id": 1007, "create_time": "2026-09-01 14:09:15",
                 "dress_color_id": 2, "mini_dress_color_id": 1},
                *[{"chara_id": cid, "fan": 20000, "love_point": 7, "dress_id": 2,
                   "mini_dress_id": 2, "training_num": 6, "max_grade": 9}
                  for cid in (1075, 1149, 1144)]],
            "cloth_list_state": [{"cloth_id": 101}],
            "card_dress_state": {"107501": {"cloth_id": 2}},
            "item_list_state": [{"item_id": 99, "number": 123}],
            "piece_list_state": [{"piece_id": 107501, "piece_num": 90}],
            "coin_info_state": {"coin": 3, "fcoin": 50},
            "single_mode_team": {"turn": 21},
            "support_card_collection": [{"support_card_id": 1, "exp": 55}],
        }

    def test_diagnostic_fixture_repair_and_repeat(self):
        before = copy.deepcopy(self.saved)
        with region.use_region("jp"):
            charas, clothes = meta.repair(self.saved, now=NOW)
            self.assertEqual(charas, [])
            self.assertEqual({x["cloth_id"] for x in clothes}, {107501, 114901, 114401})
            self.assertEqual(self.saved["card_collection"], before["card_collection"])
            self.assertEqual(self.saved["chara_collection"][0], before["chara_collection"][0])
            for old, new in zip(before["chara_collection"][1:], self.saved["chara_collection"][1:]):
                self.assertEqual(new, {**old, "create_time": NOW,
                                       "dress_color_id": 0, "mini_dress_color_id": 0})
            for k in before.keys() - {"chara_collection", "cloth_list_state"}:
                self.assertEqual(self.saved[k], before[k])
            repaired = copy.deepcopy(self.saved)
            self.assertEqual(meta.repair(self.saved, now="2027-01-01 00:00:00"), ([], []))
            self.assertEqual(self.saved, repaired)

    def test_unknown_cards_rarity_and_future_dress_not_granted(self):
        self.saved["card_collection"] += [meta.new_card(999999, 5, NOW),
                                           meta.new_card(114601, 5, NOW),
                                           meta.new_card(114402, 3, NOW)]
        with region.use_region("jp"):
            meta.repair(self.saved, now=NOW)
        ids = {x["cloth_id"] for x in self.saved["cloth_list_state"]}
        self.assertIn(114440, ids)
        self.assertNotIn(114402, ids)
        self.assertNotIn(114441, ids)
        self.assertNotIn(114601, ids)
        self.assertNotIn(999999, ids)

    def test_new_card_dates_and_missing_metadata(self):
        save = {"card_collection": [meta.new_card(114402, 3, NOW)]}
        with region.use_region("jp"):
            chars, clothes = meta.repair(save, [114402])
            self.assertEqual(chars[0]["create_time"], NOW)
            self.assertEqual(chars[0]["dress_color_id"], 0)
            self.assertEqual(clothes, [{"cloth_id": 114440}])
            save["card_collection"][0].pop("create_time")
            save["card_collection"][0].pop("skill_data_array")
            meta.repair(save, now="2027-01-01 00:00:00")
        self.assertEqual(save["card_collection"][0]["create_time"], NOW)
        self.assertEqual(save["card_collection"][0]["skill_data_array"], [])

    def test_missing_chara_date_uses_earliest_variant_and_keeps_colors(self):
        self.saved["card_collection"].append(meta.new_card(114402, 3, "2026-10-01 00:00:00"))
        self.saved["chara_collection"][-1]["dress_color_id"] = 6
        with region.use_region("jp"):
            meta.repair(self.saved)
        chara = self.saved["chara_collection"][-1]
        self.assertEqual(chara["create_time"], "2026-10-01 00:00:00")
        self.assertEqual(chara["dress_color_id"], 6)

    def test_global_no_query_no_mutation(self):
        before = copy.deepcopy(self.saved)
        data = {"card_list": []}
        with region.use_region("global"):
            self.assertEqual(meta.repair(self.saved), ([], []))
            meta.repair_login(self.saved, data)
        self.query.assert_not_called()
        self.assertEqual(self.saved, before)
        self.assertEqual(data, {"card_list": []})

    def test_unavailable_master_leaves_save_unchanged(self):
        before = copy.deepcopy(self.saved)
        with region.use_region("jp"), patch.object(master_data, "query",
                                                    side_effect=sqlite3.OperationalError):
            self.assertEqual(meta.repair(self.saved), ([], []))
        self.assertEqual(self.saved, before)

    def test_gacha_shop_new_and_duplicate(self):
        for reg in ("jp", "global"):
            with self.subTest(region=reg), region.use_region(reg):
                gacha_state, chars = {}, []
                result = gacha._grant(gacha_state, {"card_type": 1},
                                      {"card_id": 114402, "rarity": 3}, chars)
                self.assertEqual(result["new_flag"], 1)
                self.assertEqual(gacha_state["cloth_list_state"], [{"cloth_id": 114440}])
                self.assertEqual(gacha._card_dresses(114402, 3), [114440])
                card = gacha_state["card_collection"][0]
                self.assertTrue(card["create_time"])
                self.assertEqual("create_time" in chars[0], reg == "jp")
                old = copy.deepcopy(gacha_state["card_collection"])
                dupe = gacha._grant(gacha_state, {"card_type": 1},
                                    {"card_id": 114402, "rarity": 3}, chars)
                self.assertEqual(dupe["new_flag"], 0)
                self.assertEqual(gacha_state["card_collection"], old)
                self.assertEqual(len(chars), 1)
                shop_state, summary = {}, shop._empty_summary()
                row = {"change_item_category": 50, "change_item_id": 114402,
                       "change_item_num": 1, "additional_piece_num": 0}
                shop._grant(shop_state, row, 1, summary)
                entry = shop_state["card_collection"][0]
                self.assertEqual("create_time" in entry, reg == "jp")
                if reg == "jp":
                    self.assertEqual(entry["create_time"], summary["add_card_list"][0]["create_time"])
                    self.assertEqual(shop_state["cloth_list_state"], [{"cloth_id": 114440}])
                    self.assertEqual(summary["add_card_bonus_info"]["add_cloth_list"],
                                     shop_state["cloth_list_state"])
                    self.assertEqual(summary["add_chara_list"][0]["create_time"], entry["create_time"])
                else:
                    self.assertNotIn("cloth_list_state", shop_state)
                    self.assertEqual(summary["add_card_bonus_info"]["add_cloth_list"],
                                     [{"cloth_id": 114402}])
                old = copy.deepcopy(shop_state)
                shop._grant(shop_state, row, 1, shop._empty_summary())
                self.assertEqual(shop_state, old)

    def test_admin_give_and_edit_rarity(self):
        root = str(Path(__file__).resolve().parents[2])
        with patch.object(sys, "path", [root, *sys.path]):
            from admin_panel.ops import umas
        catalog = {"cards": [{"id": 114402, "chara_id": 1144, "default_rarity": 3,
                              "max_rarity": 4, "piece_id": 114402}], "max_talent": 7}
        for reg in ("jp", "global"):
            with self.subTest(region=reg), region.use_region(reg):
                saved = {}
                with patch.object(umas, "load", return_value=saved), patch.object(umas, "save"), \
                        patch.object(umas, "uma_catalog", return_value=catalog):
                    umas.apply("viewer", {"ids": [114402], "action": "give"})
                    initial = saved["card_collection"][0]["create_time"]
                    umas.save_one("viewer", {"card_id": 114402, "rarity": 4})
                    self.assertEqual(saved["card_collection"][0]["rarity"], 4)
                    self.assertEqual(saved["card_collection"][0]["create_time"], initial)
                    if reg == "jp":
                        self.assertEqual(saved["chara_collection"][0]["create_time"], initial)
                        self.assertEqual(saved["cloth_list_state"],
                                         [{"cloth_id": 114440}, {"cloth_id": 114441}])
                    else:
                        self.assertNotIn("cloth_list_state", saved)
                        self.assertNotIn("create_time", saved["chara_collection"][0])
                    before = copy.deepcopy(saved)
                    umas.save_one("viewer", {"card_id": 114402, "rarity": 4})
                    self.assertEqual(saved, before)

    def test_persistence_restart_region_and_response_schema(self):
        original = copy.deepcopy(self.saved)
        # Real state SQLite, isolated directory and identical viewer ID in both regions.
        state.close()
        with tempfile.TemporaryDirectory() as tmp, patch.object(region, "_DATA_ROOT", Path(tmp)):
            try:
                for reg in ("global", "jp"):
                    with region.use_region(reg):
                        state.save_state("metadata-test", copy.deepcopy(original))
                with region.use_region("jp"):
                    loaded = state.get_state("metadata-test")
                    data = {k: [] for k in ("card_list", "chara_list", "cloth_list")}
                    meta.repair_login(loaded, data)
                    expected = copy.deepcopy(data)
                    state.save_state("metadata-test", loaded)
                    wire = schema.conform("load/index", {"data_headers": {"result_code": 1},
                                                          "data": data}, True)["data"]
                    self.assertEqual(wire["chara_list"][-1]["create_time"], NOW)
                    self.assertEqual({x["cloth_id"] for x in wire["cloth_list"]},
                                     {101, 107501, 114901, 114401})
                state.close()
                with region.use_region("jp"):
                    loaded = state.get_state("metadata-test")
                    data = {k: [] for k in expected}
                    meta.repair_login(loaded, data)
                    self.assertEqual(data, expected)
                    self.assertEqual(loaded["piece_list_state"], original["piece_list_state"])
                with region.use_region("global"):
                    self.assertEqual(dict(state.get_state("metadata-test").items()), original)
            finally:
                state.close()


if __name__ == "__main__":
    unittest.main()
