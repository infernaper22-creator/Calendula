#!/usr/bin/env python3
"""Profile/Archive and temporary character-story campaign regression checks."""
import argparse
from contextlib import ExitStack, closing
import copy
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--master", type=Path, default=ROOT / "master.mdb")
parser.add_argument("--region", choices=("global", "jp"), default="global")
args, extra = parser.parse_known_args()
base = args.master.resolve()
if not base.is_file():
    parser.error(f"Missing master: {base}")
os.environ["MASTER_MDB_PATH"] = str(base)
os.environ["UMA_REGION"] = args.region

with tempfile.TemporaryDirectory(prefix="uma-profile-") as scratch, ExitStack() as cleanup:
    os.environ["UMA_DATA_ROOT"] = scratch
    from app import custom_support as C, config, master_data as M, state, event_gallery
    cleanup.callback(C.close_connections)
    cleanup.callback(M.close_connection)
    cleanup.callback(state.close)
    from app.handlers import directory, galleries, load, note_archive as N, trained_chara as T, user_profile as U, collection

    def snapshot(conn, table):
        return list(conn.execute(f"SELECT * FROM {table} ORDER BY rowid"))

    class ProfileTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            cls.base_hash = hashlib.sha256(base.read_bytes()).hexdigest()

        @classmethod
        def tearDownClass(cls):
            if hashlib.sha256(base.read_bytes()).hexdigest() != cls.base_hash:
                raise AssertionError("Original master changed")

        def fixture(self):
            cid = M.query_one("SELECT id FROM chara_data WHERE id=1009")["id"]
            card = M.query_one("SELECT id FROM card_data WHERE chara_id=? ORDER BY id", (cid,))["id"]
            roster = [{"trained_chara_id": T.PLAYER_CAREER_ID_BASE+i,
                       "card_id": card, "scenario_id": 1, "rank_score": 40000+i}
                      for i in range(1,4)]
            return {"load_index": {"data": {"user_info": {"name": "Regression",
                       "leader_chara_id": cid, "leader_chara_dress_id": 0, "rank_score": 0},
                       "chara_list": [{"chara_id": cid}]}},
                    collection.CHARA_LIST_KEY: [{"chara_id":cid}],
                    T.ROSTER_KEY: roster,
                    N.NOTE_STATE_KEY: {"level": 1, "granted_rank": 1},
                    "story_state": {"chara_cleared": [], "main_cleared": [], "read_info": {}}}

        def test_archive_score_consistent_without_awarding(self):
            st = self.fixture()
            before = copy.deepcopy(st)
            score = N.current_archive_score(st)
            self.assertGreater(N._rank_for(score),1)
            user = load.apply_derived_user_info(st, {"rank_score":0})
            self.assertEqual(user["rank_score"],score)
            self.assertEqual(directory.directory_level(st,st[T.ROSTER_KEY]),N._rank_for(score))
            with patch.object(directory.accounts,"get_account",return_value={}):
                card = directory.build_card(424242,st)
            self.assertEqual(card["rank_score"],score)
            self.assertEqual(card["directory_level"],N._rank_for(score))
            self.assertEqual(st,before)

        def test_good_ending_distinct_and_persistent(self):
            st = self.fixture()
            rows = M.query("SELECT DISTINCT story_id,card_chara_id FROM single_mode_story_data "
                           "WHERE ending_type=1 AND card_chara_id>0 ORDER BY card_chara_id")
            a,b = rows[0], next(r for r in rows if r["card_chara_id"]!=rows[0]["card_chara_id"])
            bad = M.query_one("SELECT story_id FROM single_mode_story_data WHERE ending_type=2")
            self.assertEqual(galleries.good_ending_chara_ids(st),set())
            for sid in (a["story_id"], a["story_id"], b["story_id"], bad["story_id"]):
                event_gallery.record(st,sid)
            expected={a["card_chara_id"],b["card_chara_id"]}
            self.assertEqual(galleries.good_ending_chara_ids(st),expected)
            with patch.object(T,"_get_or_seed_roster",return_value=st[T.ROSTER_KEY]), \
                 patch.object(galleries.state_store,"get_state",return_value=st), \
                 patch.object(galleries.state_store,"save_state"), \
                 patch.object(directory,"cards_for",return_value={}):
                response=galleries.handle_get_profile_info({"viewer_id":424242})["data"]
            self.assertEqual(response["good_end_num"],2)
            self.assertEqual(response["single_mode_play_count"],3)
            self.assertEqual(response["rank_score"],N.current_archive_score(st))
            st[T.ROSTER_KEY].clear()
            self.assertEqual(galleries.good_ending_chara_ids(st),expected)
            self.assertEqual(galleries.good_ending_chara_ids(self.fixture()),set())

        def test_legacy_trainer_card_and_custom_card(self):
            st=self.fixture()
            st[U.PROFILE_CARD_STATE_KEY]={"info":{"chara_id":1009,"support_card_id":0,
                "comment":"Keep me","image_file_hash":"",
                **{k:0 for k in U._PROFILE_CARD_INT_FIELDS},
                **{k:k=="show_trainer_id" for k in U._PROFILE_CARD_BOOL_FIELDS}},
                "trained_chara_id":0,"honor_id":0}
            with patch.object(U.state_store,"get_state",return_value=st), \
                 patch.object(U.state_store,"save_state") as save:
                r=U.handle_get_profile_card_info({"viewer_id":424242})["data"]
            save.assert_called_once()
            info=r["profile_card_info"]
            self.assertEqual(info["comment"],"Keep me")
            self.assertEqual(info["chara_id"],1009)
            self.assertTrue(U._profile_dress_valid(info["dress_id"],1009))
            self.assertTrue(M.query_one("SELECT id FROM name_card_bg WHERE id=?",(info["bg_id"],)))
            # Exact field set and types from supplied official Global GET.
            self.assertEqual(info, {"illustration_type":1,"chara_id":1009,
                "dress_id":2,"bg_id":2006,"card_bg_id":0,"theme_id":0,"comment":"Keep me",
                "image_offset_x":1073741824,"image_offset_y":1073741824,
                "is_trainer_info_aligned_right":True,"show_back_side":False,"show_trainer_id":True})
            for key in ("illustration_type","chara_id","dress_id","bg_id","card_bg_id",
                        "theme_id","image_offset_x","image_offset_y"):
                self.assertIs(type(info[key]),int)
            for key in ("is_trainer_info_aligned_right","show_back_side","show_trainer_id"):
                self.assertIs(type(info[key]),bool)
            self.assertIsNone(r["image_file_url"])
            self.assertIsNone(r["image_unique_id"])
            self.assertEqual(r["image_file_status"],0)
            self.assertEqual(U._profile_card_wire(U._profile_card_state(st,424242)["info"]),info)
            customized=copy.deepcopy(info)
            customized.update(dress_id=0,bg_id=0,image_scale=8300,card_bg_id=2,theme_id=3)
            st[U.PROFILE_CARD_STATE_KEY]["info"]=customized
            self.assertEqual(U._profile_card_state(st,424242)["info"],customized)
            fresh=U._profile_card_state(self.fixture(),424243)["info"]
            self.assertEqual(fresh["comment"],"")
            self.assertGreater(fresh["dress_id"],0)

        def test_character_story_campaigns_only_overwrite(self):
            with closing(sqlite3.connect(base.as_uri()+"?mode=ro",uri=True)) as src, \
                 closing(sqlite3.connect(":memory:")) as dst:
                src.backup(dst)
                dst.row_factory=sqlite3.Row
                required={"campaign_chara_story_schedule","campaign_data","chara_story_data"}
                tables={r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not required<=tables:
                    self.skipTest("Master lacks story campaign tables")
                q=("SELECT campaign_id,start_time,end_time FROM campaign_data WHERE "
                   "campaign_id IN (SELECT DISTINCT campaign_id FROM campaign_chara_story_schedule) ORDER BY campaign_id")
                before=src.execute(q).fetchall()
                self.assertTrue(before)
                C._apply_event_window_overrides(dst,[],overwrite_all=False)
                self.assertEqual([tuple(r) for r in dst.execute(q)],before)
                C._apply_event_window_overrides(dst,[],overwrite_all=True)
                self.assertEqual([tuple(r) for r in dst.execute(q)],[(r[0],1,2) for r in before])
                for table in ("campaign_chara_story_schedule","chara_story_data"):
                    self.assertEqual([tuple(r) for r in snapshot(dst,table)],snapshot(src,table))
                print(f"Expired {len(before)} character-story campaigns; permanent definitions preserved")

        def test_publish_and_restore(self):
            with patch.object(config,"load",return_value={"event_overwrite_all":True}):
                manifest=C.publish(allow_empty=True)
            self.assertEqual(manifest["event_window_schema"],7)
            pack=C.root()/"packs"/manifest["digest"]/"master.mdb"
            q=("SELECT count(*) FROM campaign_data WHERE (start_time<>1 OR end_time<>2) "
               "AND campaign_id IN (SELECT DISTINCT campaign_id FROM campaign_chara_story_schedule)")
            with closing(sqlite3.connect(pack.as_uri()+"?mode=ro",uri=True)) as db:
                if db.execute("SELECT count(*) FROM sqlite_master WHERE name='campaign_chara_story_schedule'").fetchone()[0]:
                    self.assertEqual(db.execute(q).fetchone()[0],0)
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0],"ok")
            with patch.object(config,"load",return_value={"event_overwrite_all":False}):
                restored=C.publish(allow_empty=True)
            if not restored.get("skipped"):
                self.assertNotEqual(manifest["digest"],restored["digest"])
                p=C.root()/"packs"/restored["digest"]/"master.mdb"
                with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True)) as db, \
                     closing(sqlite3.connect(base.as_uri()+"?mode=ro",uri=True)) as orig:
                    q=("SELECT * FROM campaign_data WHERE campaign_id IN "
                       "(SELECT DISTINCT campaign_id FROM campaign_chara_story_schedule) ORDER BY campaign_id")
                    self.assertEqual(db.execute(q).fetchall(),orig.execute(q).fetchall())

    if __name__=="__main__":
        result=unittest.main(argv=[sys.argv[0],*extra],verbosity=2,exit=False)
        raise SystemExit(0 if result.result.wasSuccessful() else 1)
