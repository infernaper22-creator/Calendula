"""Focused offline tests of the JP panel's regional policy."""
import copy
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import card_potential, master_data, region, card_metadata
from app.handlers import gacha

ROOT = Path(__file__).resolve().parents[2]


class JPPanelTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE card_data (id INT, talent_group_id INT);
            INSERT INTO card_data VALUES (107501, 1075), (114901,1149), (114401,1144);
            CREATE TABLE card_talent_level_upgrade_item (talent_group_id INT,
                upgrade_talent_level INT, start_date INT);
            INSERT INTO card_talent_level_upgrade_item VALUES (1075,5,0),(1075,7,9999999999),
                (1149,5,0),(1149,6,0),(1144,7,0);
            CREATE TABLE gacha_data (id INT, gacha_odds_id INT, start_date INT, end_date INT);
            INSERT INTO gacha_data VALUES (30101,0,1,2),(30102,0,1,9999999999),
                (50240,30101,1,2),(50241,30101,1,2),(30103,0,1,2);
            CREATE TABLE gacha_available (gacha_id INT, card_id INT);
            INSERT INTO gacha_available VALUES (30101,107501),(30102,114901);
            CREATE TABLE gacha_stepup (stepup_id INT, target_gacha_id INT);
            INSERT INTO gacha_stepup VALUES (50240,50240),(50240,50241);
            CREATE TABLE banner_data (transition INT, type INT, banner_image_id INT,
                banner_id INT, priority INT);
            INSERT INTO banner_data VALUES (30101,1,12345,0,10),(30102,1,12346,0,10);
            CREATE TABLE chara_data (id INT,start_date INT);
        """)
        for name, effect in (("query", lambda sql, params=(): self.db.execute(sql, params).fetchall()),
                             ("query_one", lambda sql, params=(): self.db.execute(sql, params).fetchone()),
                             ("has_table", lambda table: bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone())),
                             ("has_column", lambda table, col: col in {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")})):
            p = patch.object(master_data, name, side_effect=effect)
            p.start()
            self.addCleanup(p.stop)

    def test_per_card_date_and_repair(self):
        saved = {"card_collection": [{"card_id": cid, "talent_level": 7,
                  "rarity": 5, "skill_data_array": [{"skill_id": 321, "level": 5}]}
                 for cid in (107501,114901,114401,999999)], "coins": 200}
        with region.use_region("jp"):
            self.assertEqual(card_potential.limits(now=1), {107501:5,114901:6,114401:7})
            self.assertEqual(card_potential.limits(now=9999999999)[107501],7)
            self.assertEqual(card_potential.repair(saved), 2)
            self.assertEqual([x["talent_level"] for x in saved["card_collection"]], [5,6,7,7])
            self.assertEqual([x["skill_data_array"][0]["level"] for x in saved["card_collection"]], [3,4,5,5])
            self.assertEqual(card_potential.repair(saved),0)
        self.assertEqual(saved["coins"],200)
        with region.use_region("global"):
            self.assertEqual(card_potential.repair(saved),0)
            self.assertIsNone(card_potential.limits())
        with region.use_region("jp"), patch.object(master_data,"query",side_effect=sqlite3.OperationalError):
            before = copy.deepcopy(saved)
            self.assertEqual(card_potential.repair(saved),0)
            self.assertEqual(saved,before)

    def test_admin_multiple_card_caps(self):
        sys.path.insert(0,str(ROOT))
        self.addCleanup(sys.path.remove,str(ROOT))
        from admin_panel.ops import umas
        cards = [{"id":cid,"chara_id":cid//100,"default_rarity":3,"max_rarity":5,"piece_id":cid}
                 for cid in (107501,114901,114401)]
        save = {}
        with region.use_region("jp"), patch.object(umas,"region_name",return_value="jp"), \
                patch.object(umas,"uma_catalog",return_value={"cards":cards,"max_talent":7}), \
                patch.object(umas,"load",return_value=save), patch.object(umas,"save"), \
                patch.object(card_metadata,"repair"), patch.object(umas,"max_hint_level",return_value=3):
            umas.apply("viewer",{"action":"give","ids":[c["id"] for c in cards],"talent":"max"})
            self.assertEqual([c["talent_level"] for c in save["card_collection"]],[5,6,7])
            umas.save_one("viewer",{"card_id":107501,"talent_level":99})
            self.assertEqual(save["card_collection"][0]["talent_level"],5)

    def test_explicit_banner_selection_and_ladder(self):
        with patch.object(gacha,"_banner_config",return_value={}), \
             patch.object(gacha,"_ticket_gated_banners",return_value={}), \
             patch.object(gacha,"_once_only_banners",return_value=frozenset()), \
             patch.object(gacha.config,"get",side_effect=lambda key,*a: {"visible_gacha_ids":[30101,50240],"banner_max_age_days":0}.get(key)), \
             patch.object(gacha,"_odds_config",side_effect=AssertionError("explicit selection must bypass date filter")):
            with region.use_region("jp"):
                self.assertEqual(gacha._visible_gacha_ids(), {30101,50240,50241})
                self.assertEqual(gacha.visible_banner_ids({}),[30101,50240,50241])
            with region.use_region("global"):
                self.assertEqual(gacha.visible_banner_ids({}),[30101])

    def test_jp_master_banner_art_and_translation(self):
        spec = importlib.util.spec_from_file_location("importer",ROOT/"tools/import_gacha_banner_art.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        sys.path.insert(0,str(ROOT))
        self.addCleanup(sys.path.remove,str(ROOT))
        from admin_panel.ops import jp_labels
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp)/"master.mdb"
            with sqlite3.connect(db_path) as db:
                self.db.backup(db)
            rows = module.jp_master_rows(db_path)
            self.assertEqual([(r["id"],r["image_ids"]) for r in rows],[(30101,[12345]),(30102,[12346])])
            path = Path(tmp)/"text_data_dict.json"
            path.write_text(json.dumps({"6":{"1075":"Test English","1149":"日本語"},"76":{"1":"Test Title"}}),encoding="utf-8")
            jp_labels.labels.cache_clear()
            self.addCleanup(jp_labels.labels.cache_clear)
            with patch.object(jp_labels,"dictionary_paths",return_value=[path]):
                self.assertEqual(jp_labels.labels()[6],{1075:"Test English"})
                self.assertEqual(jp_labels.labels()[76],{1:"Test Title"})


if __name__ == "__main__":
    unittest.main()
