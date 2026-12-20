#!/usr/bin/env python3
"""Check daily Legend Trophy Room visibility in an isolated private-master pack."""
import argparse
from contextlib import ExitStack, closing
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

with tempfile.TemporaryDirectory(prefix="uma-daily-trophy-") as scratch, ExitStack() as cleanup:
    os.environ["UMA_DATA_ROOT"] = scratch
    from app import custom_support as C, config, master_data, state

    # ExitStack runs before TemporaryDirectory.__exit__, including on
    # SystemExit or a failing test. Windows cannot unlink open SQLite files.
    cleanup.callback(C.close_connections)
    cleanup.callback(master_data.close_connection)
    cleanup.callback(state.close)
    from app.handlers import daily_races, user_profile, trained_chara

    DIAGNOSTIC_NOW = 1797686805  # captured 2026-12-19, not a production clock override
    DIAGNOSTIC_FUTURE = 1797865200  # 2026-12-21 15:00 UTC

    def snapshot(conn, table):
        return list(conn.execute(f"SELECT * FROM {table} ORDER BY id"))

    class TrophyTests(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            cls.base_hash = hashlib.sha256(base.read_bytes()).hexdigest()
            with patch.object(config, "load", return_value={"event_overwrite_all": False, "servertime": DIAGNOSTIC_NOW}):
                cls.manifest = C.publish(allow_empty=True)
            cls.pack = C.root() / "packs" / cls.manifest["digest"] / "master.mdb"

        @classmethod
        def tearDownClass(cls):
            if hashlib.sha256(base.read_bytes()).hexdigest() != cls.base_hash:
                raise AssertionError("Original master changed")

        def test_all_daily_trophies_and_only_their_deadlines(self):
            with closing(sqlite3.connect(base.as_uri()+"?mode=ro", uri=True)) as src, \
                 closing(sqlite3.connect(self.pack.as_uri()+"?mode=ro", uri=True)) as dst:
                original = {r[0]: r for r in snapshot(src, "race_trophy")}
                published = {r[0]: r for r in snapshot(dst, "race_trophy")}
                self.assertEqual(original.keys(), published.keys())
                allowed = set(self.manifest["daily_legend_trophy_windows"])
                self.assertEqual(allowed, set(C._daily_legend_trophy_window_ids(src, C._daily_legend_race_rows(src))))
                instances = {r[0] for r in dst.execute("SELECT race_instance_id FROM daily_legend_race")}
                for rid, row in original.items():
                    if rid in allowed:
                        self.assertEqual(row[:-1], published[rid][:-1])
                        self.assertEqual(published[rid][-1], C._DAILY_LEGEND_TROPHY_END)
                        self.assertIn(row[2], instances)
                        self.assertEqual(row[6], 1)
                    else:
                        self.assertEqual(row, published[rid])
                self.assertEqual(C._daily_legend_trophy_window_ids(dst), [])
                self.assertEqual(snapshot(src, "legend_race"), snapshot(dst, "legend_race"))
                self.assertEqual(dst.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                native = src.execute("SELECT count(*) FROM daily_legend_race").fetchone()[0]
                print(f"Native {native}; total daily {len(instances)}; extended display dates {len(allowed)}")

        def test_native_only_and_non_daily_trophies(self):
            with closing(sqlite3.connect(":memory:")) as db:
                db.executescript("""
                    CREATE TABLE daily_legend_race(id INTEGER,race_instance_id INTEGER);
                    CREATE TABLE race_trophy(id INTEGER,race_instance_id INTEGER,event_type INTEGER,display_end_date TEXT);
                    INSERT INTO daily_legend_race VALUES(1,11);
                    INSERT INTO race_trophy VALUES(1,11,1,'2025/01/01 14:59:59'),
                      (2,22,1,'2025/01/01'), (3,11,0,'2025/01/01'),
                      (4,11,1,'2051/01/01');
                """)
                ids = C._daily_legend_trophy_window_ids(db)
                self.assertEqual(ids, [1])
                C._apply_daily_legend_trophy_windows(db, ids)
                self.assertEqual(db.execute("SELECT display_end_date FROM race_trophy ORDER BY id").fetchall(),
                                 [(C._DAILY_LEGEND_TROPHY_END,), ("2025/01/01",), ("2025/01/01",), ("2051/01/01",)])
                self.assertEqual(C._daily_legend_trophy_window_ids(db), [])

        def test_future_native_start_policy(self):
            with closing(sqlite3.connect(":memory:")) as db:
                db.executescript("""
                    CREATE TABLE daily_legend_race(id INTEGER,race_instance_id INTEGER,start_date INTEGER,reward INTEGER);
                    CREATE TABLE legend_race(id INTEGER,race_instance_id INTEGER,start_date INTEGER);
                    CREATE TABLE race_trophy(id INTEGER,race_instance_id INTEGER,event_type INTEGER);
                    INSERT INTO daily_legend_race VALUES(100,11,400,9),(101,12,100,9),
                        (102,13,400,9),(103,14,400,9),(104,15,400,9),(105,16,400,9);
                    INSERT INTO legend_race VALUES(1,11,50),(2,12,50),(3,13,250),
                        (4,14,50),(5,15,0),(6,16,500);
                    INSERT INTO race_trophy VALUES(1,11,1),(2,12,1),(3,13,1),
                        (4,14,0),(5,15,1),(6,16,1);
                """)
                overrides = C._daily_legend_start_overrides(db, 200)
                self.assertEqual([(r["id"],r["start_date"]) for r in overrides], [(100,50),(102,250)])
                C._apply_daily_legend_start_overrides(db, overrides)
                self.assertEqual(db.execute("SELECT id,start_date,reward FROM daily_legend_race ORDER BY id").fetchall(),
                    [(100,50,9),(101,100,9),(102,250,9),(103,400,9),(104,400,9),(105,400,9)])
                self.assertEqual(C._daily_legend_start_overrides(db,200),[])

        def test_diagnostic_11_native_migrations_in_real_publication(self):
            if args.region != "global":
                self.skipTest("Reproduction uses the supplied Global diagnostic")
            # These are actual pairs from the user's report, not production
            # hardcoded IDs. Reproduce the 40 native + 6 injection scenario
            # in an isolated copy even if the supplied master still has 29.
            event_ids=[37,38,39,41,42,43,45,46,47,48,49]
            fixture=Path(scratch)/"master_future_native.mdb"
            with closing(sqlite3.connect(base.as_uri()+"?mode=ro",uri=True)) as src, \
                 closing(sqlite3.connect(fixture)) as db:
                src.backup(db)
                projected={r["id"]-20000:r for r in C._daily_legend_race_rows(db)}
                for offset, event_id in enumerate(event_ids):
                    event=db.execute("SELECT race_instance_id FROM legend_race WHERE id=?",(event_id,)).fetchone()
                    if not event:
                        self.skipTest("Master does not contain all 11 diagnostic events")
                    instance=event[0]
                    daily=db.execute("SELECT id FROM daily_legend_race WHERE race_instance_id=?",(instance,)).fetchone()
                    if daily:
                        db.execute("UPDATE daily_legend_race SET start_date=? WHERE id=?",(DIAGNOSTIC_FUTURE,daily[0]))
                    else:
                        row=dict(projected[event_id],id=10030+offset,start_date=DIAGNOSTIC_FUTURE)
                        if db.execute("SELECT 1 FROM daily_legend_race WHERE id=?",(row["id"],)).fetchone():
                            self.skipTest("Current master uses diagnostic native IDs for other races")
                        C._insert(db,"daily_legend_race",row)
                db.commit()
                expected=C._daily_legend_start_overrides(db,DIAGNOSTIC_NOW)
                instances={db.execute("SELECT race_instance_id FROM legend_race WHERE id=?",(i,)).fetchone()[0] for i in event_ids}
                self.assertEqual(len(instances),11)
                self.assertTrue(instances <= {r["race_instance_id"] for r in expected})
                source_rows={r[0]:r for r in snapshot(db,"daily_legend_race")}
                start_col=[r[1] for r in db.execute("PRAGMA table_info(daily_legend_race)")].index("start_date")
            original_hash=hashlib.sha256(fixture.read_bytes()).hexdigest()
            master_data.close_connection()
            try:
                with patch.object(master_data,"MASTER_MDB_PATH",fixture), patch.object(config,"load",return_value={
                    "event_overwrite_all":False,"servertime":DIAGNOSTIC_NOW}):
                    m=C.publish(allow_empty=True)
            finally:
                master_data.close_connection()
            self.assertEqual(m["daily_legend_start_overrides"],expected)
            self.assertEqual(m["daily_legend_trophy_schema"],2)
            self.assertEqual(hashlib.sha256(fixture.read_bytes()).hexdigest(),original_hash)
            output=C.root()/"packs"/m["digest"]/"master.mdb"
            with closing(sqlite3.connect(output.as_uri()+"?mode=ro",uri=True)) as db:
                result={r[0]:r for r in snapshot(db,"daily_legend_race")}
                starts={r["id"]:r["start_date"] for r in expected}
                for rid,row in source_rows.items():
                    copyrow=list(row)
                    if rid in starts:
                        copyrow[start_col]=starts[rid]
                    self.assertEqual(tuple(copyrow),result[rid])
                for instance in instances:
                    row=db.execute("SELECT d.start_date,t.display_end_date FROM daily_legend_race d "
                        "JOIN race_trophy t ON t.race_instance_id=d.race_instance_id "
                        "WHERE d.race_instance_id=? AND t.event_type=1",(instance,)).fetchone()
                    self.assertLessEqual(row[0],DIAGNOSTIC_NOW)
                    self.assertGreaterEqual(row[1],"2050/01/01")
                print(f"11 diagnostic native races unblocked; {len(result)} total daily races")

        def test_already_earned_trophy_and_no_duplicate_reward(self):
            with closing(sqlite3.connect(self.pack.as_uri()+"?mode=ro", uri=True)) as dst:
                row = dst.execute("SELECT d.id,d.race_instance_id,t.trophy_id FROM daily_legend_race d "
                                  "JOIN race_trophy t ON t.race_instance_id=d.race_instance_id "
                                  "JOIN legend_race_boss_npc b ON b.id=d.legend_race_boss_npc_id "
                                  "WHERE b.chara_id=1058 AND t.event_type=1 ORDER BY d.id DESC LIMIT 1").fetchone()
                if not row:
                    row = dst.execute("SELECT d.id,d.race_instance_id,t.trophy_id FROM daily_legend_race d "
                                      "JOIN race_trophy t ON t.race_instance_id=d.race_instance_id "
                                      "WHERE t.event_type=1 LIMIT 1").fetchone()
                self.assertIsNotNone(row)
            race_id, instance_id, trophy_id = row
            viewer = 8675309
            fresh = {"trophy_state": {"trophies": {}, "last_checked_time": 0},
                     "coin_info_state": {"fcoin": 0, "coin": 0}}
            state.save_state(viewer, fresh)
            payload = {"viewer_id": viewer}
            with patch.object(trained_chara, "_get_or_seed_roster", return_value=[]):
                before = user_profile.handle_get_trophy_info(payload)
                self.assertEqual(before["data"]["user_trophy_info_array"], [])
                full = state.get_state(viewer)
                award, reward = daily_races._legend_trophy(full, viewer,
                    {"id": race_id, "race_instance_id": instance_id}, {"chara_id": 1001})
                self.assertEqual(award["trophy_id"], trophy_id)
                self.assertEqual(reward["item_num"], 100)
                state.save_state(viewer, full)
                after = user_profile.handle_get_trophy_info(payload)
                self.assertEqual([r["trophy_id"] for r in after["data"]["user_trophy_info_array"]], [trophy_id])
                detail = user_profile.handle_get_trophy_detail(dict(payload, trophy_id=trophy_id))
                self.assertEqual(detail["data"]["user_trophy_info"]["trophy_id"], trophy_id)
                persisted = state.get_state(viewer)
                self.assertEqual(daily_races._legend_trophy(persisted, viewer,
                    {"id": race_id, "race_instance_id": instance_id}, {"chara_id": 1001}), (None, None))
                self.assertEqual(persisted["coin_info_state"]["fcoin"], 100)
                print(f"Persisted and returned trophy {trophy_id}, instance {instance_id}")

        def test_old_pack_schema_forces_rebase(self):
            old = dict(self.manifest)
            old["daily_legend_trophy_schema"] = 1
            with patch.object(C, "manifest", return_value=old), \
                 patch.object(C, "publish", return_value=self.manifest) as publish:
                self.assertTrue(C.rebase_if_needed()["updated"])
                publish.assert_called_once_with(rebase=True)
            with patch.object(C, "manifest", return_value=self.manifest), \
                 patch.object(C, "publish") as publish:
                self.assertFalse(C.rebase_if_needed()["updated"])
                publish.assert_not_called()

    if __name__ == "__main__":
        result = unittest.main(argv=[sys.argv[0], *extra], verbosity=2, exit=False)
        raise SystemExit(0 if result.result.wasSuccessful() else 1)
