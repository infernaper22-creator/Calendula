#!/usr/bin/env python3
"""Verify Champions Meeting suppression against a read-only local master."""
import argparse
from contextlib import closing
import copy
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch as mock_patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"server"))
OPTIONS=argparse.ArgumentParser(description=__doc__)
OPTIONS.add_argument("--master",type=Path,default=ROOT/"master.mdb")
OPTIONS.add_argument("--region",choices=("global","jp"),default="global")
ARGS, UNTESTED=OPTIONS.parse_known_args()
BASE=ARGS.master.resolve()
if not BASE.is_file():
    OPTIONS.error(f"master not found: {BASE}")
os.environ["MASTER_MDB_PATH"]=str(BASE)
os.environ["UMA_REGION"]=ARGS.region

# Test publication only in an empty regional scratch directory.
with tempfile.TemporaryDirectory(prefix="uma-cm-test-") as scratch:
    os.environ["UMA_DATA_ROOT"]=scratch
    from app import custom_support as C, patch, config

    def snapshot(conn,table):
        return [tuple(row) for row in conn.execute(f'SELECT * FROM "{table}"')]

    MAIN="champions_schedule"
    ROUNDS="champions_round_schedule"
    DATES={MAIN:{"notice_date":1,"start_date":1,"end_date":2},
           ROUNDS:{"start_date":1,"end_date":2,"interval_start_time":1,"interval_end_time":2}}

    class ChampionsTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            cls.base_hash=hashlib.sha256(BASE.read_bytes()).hexdigest()

        @classmethod
        def tearDownClass(cls):
            if hashlib.sha256(BASE.read_bytes()).hexdigest()!=cls.base_hash:
                raise AssertionError("source master changed")

        def setUp(self):
            self.src=sqlite3.connect(BASE.as_uri()+"?mode=ro",uri=True)
            self.dst=sqlite3.connect(":memory:")
            self.addCleanup(self.src.close)
            self.addCleanup(self.dst.close)
            self.src.backup(self.dst)
            self.dst.row_factory=sqlite3.Row
            self.tables={r[0] for r in self.dst.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {MAIN,ROUNDS}<=self.tables:
                self.skipTest("Master does not contain both Champions Meeting schedule tables")

        def check_expired(self,db):
            for table, dates in DATES.items():
                cols={r[1] for r in db.execute(f'PRAGMA table_info("{table}")')}
                for field,value in dates.items():
                    if field in cols:
                        self.assertEqual(db.execute(f'SELECT COUNT(*) FROM "{table}" WHERE "{field}"<>?',(value,)).fetchone()[0],0,
                                         f"{table}.{field} not expired")

        def test_overwrite_expires_both_schedules_only_dates(self):
            before={table:snapshot(self.dst,table) for table in (MAIN,ROUNDS)}
            protected=[t for t in ("team_stadium","team_stadium_class","champions_reward_rate","champions_round_detail","champions_race_condition","race_instance") if t in self.tables]
            unchanged={table:snapshot(self.dst,table) for table in protected}
            C._apply_event_window_overrides(self.dst,[],overwrite_all=True)
            self.check_expired(self.dst)
            for table, dates in DATES.items():
                columns=[r[1] for r in self.dst.execute(f'PRAGMA table_info("{table}")')]
                keep=[i for i,name in enumerate(columns) if name not in dates]
                project=lambda rows: [tuple(r[i] for i in keep) for r in rows]
                self.assertEqual(project(before[table]),project(snapshot(self.dst,table)))
            for table in protected:
                self.assertEqual(snapshot(self.dst,table),unchanged[table],table)
            self.assertEqual(self.dst.execute("PRAGMA quick_check").fetchone()[0],"ok")

        def test_automatic_schedule_and_manual_misc_do_not_expire_champions(self):
            before={t:snapshot(self.dst,t) for t in DATES}
            C._apply_event_window_overrides(self.dst,[],overwrite_all=False,misc_manual=True)
            for t in DATES:
                self.assertEqual(snapshot(self.dst,t),before[t])

        def test_selected_story_still_available(self):
            if "story_event_data" not in self.tables:
                self.skipTest("No Story Event table")
            cols={r[1] for r in self.dst.execute("PRAGMA table_info(story_event_data)")}
            if not {"notice_date","start_date","middle_date_01","middle_date_02","ending_date","end_date"}<=cols:
                self.skipTest("Different Story Event schema")
            eid=self.dst.execute("SELECT story_event_id FROM story_event_data ORDER BY start_date LIMIT 1").fetchone()[0]
            dates={"kind":"story","id":eid,"start_date":"2026-12-19","end_date":"2026-12-31"}
            C._apply_event_window_overrides(self.dst,[dates],overwrite_all=True)
            self.check_expired(self.dst)
            row=self.dst.execute("SELECT start_date,end_date FROM story_event_data WHERE story_event_id=?",(eid,)).fetchone()
            self.assertEqual(tuple(row),(C._date_epoch("2026-12-19","start"),C._date_epoch("2026-12-31","end",True)))
            self.assertEqual(self.dst.execute("SELECT count(*) FROM story_event_data WHERE story_event_id<>? AND end_date<>2",(eid,)).fetchone()[0],0)

        def test_existing_login_response_is_neutralized_without_persisting(self):
            raw={"data":{"champions_info":{"champions_id":16,"round_id":4,"state":9,"entry_times":2,
                     "entry_trained_chara_id_array":[11,12,13],"is_entry_ticket_receivable":1,
                     "last_ticket_received_time":1234,"future_field":"preserved"},
                     "menu_badge_info":{"champions_mission_array":[{"id":7}],"mission_num":4},
                     "challenge_match_load_info":{"challenge_match_id":123},
                     "team_stadium_info":{"team_class":5}}}
            old=copy.deepcopy(raw)
            with mock_patch.object(config,"get",side_effect=lambda key,default=None: True if key=="event_overwrite_all" else default):
                r=patch.patch_response(raw,{},"test")
            self.assertEqual(raw,old)
            info=r["data"]["champions_info"]
            self.assertEqual(info,{"champions_id":0,"round_id":0,"state":0,"entry_times":0,
                "entry_trained_chara_id_array":[],"is_entry_ticket_receivable":0,
                "last_ticket_received_time":0,"future_field":"preserved"})
            self.assertEqual(r["data"]["menu_badge_info"],{"champions_mission_array":[],"mission_num":4})
            self.assertEqual(r["data"]["challenge_match_load_info"],old["data"]["challenge_match_load_info"])
            self.assertEqual(r["data"]["team_stadium_info"],old["data"]["team_stadium_info"])
            with mock_patch.object(config,"get",return_value=False):
                self.assertEqual(patch.patch_response(raw,{},"test"),old)

        def test_publish_revision_and_restore(self):
            # Real publication in scratch: source remains untouched, new
            # revision is generated even without selected historical events.
            with mock_patch.object(config,"load",return_value={"event_overwrite_all":True}):
                m=C.publish(allow_empty=True)
            self.assertEqual(m["event_window_schema"],C.EVENT_WINDOW_SCHEMA)
            self.assertTrue(m["event_overwrite_all"])
            self.assertEqual(C.manifest()["digest"],m["digest"])
            with closing(sqlite3.connect((C.root()/"packs"/m["digest"]/"master.mdb").as_uri()+"?mode=ro",uri=True)) as db:
                self.check_expired(db)
                self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0],"ok")
            with mock_patch.object(config,"load",return_value={"event_overwrite_all":False}):
                restored=C.publish(allow_empty=True)
            if not restored.get("skipped"):
                self.assertNotEqual(restored["digest"],m["digest"])
                with closing(sqlite3.connect((C.root()/"packs"/restored["digest"]/"master.mdb").as_uri()+"?mode=ro",uri=True)) as db:
                    for table in DATES:
                        self.assertEqual(snapshot(db,table),snapshot(self.src,table))
            else:
                self.assertIsNone(C.manifest())

    if __name__=="__main__":
        result=unittest.main(argv=[sys.argv[0],*UNTESTED],verbosity=2,exit=False)
        raise SystemExit(0 if result.result.wasSuccessful() else 1)
