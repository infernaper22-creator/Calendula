"""Real SQLite / executor concurrency, with a controllable simulator for faults."""
import asyncio
import json
import subprocess
import sys
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from app import accounts, idle_jobs as jobs, master_data, region, state
from app.handlers import idle_single_mode as idle


class IdleJobsTests(unittest.TestCase):
    def setUp(self):
        self.vid = str(int(uuid.uuid4().hex[:12], 16))
        self.vid2 = str(int(uuid.uuid4().hex[:12], 16))
        self.release = threading.Event()
        self.entered = threading.Event()
        self.patches = [patch.object(idle, "_account_reward_snapshot", return_value={})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        self.release.set()
        jobs.shutdown()
        for p in self.patches:
            p.stop()
        for r in region.REGIONS:
            with region.use_region(r):
                for v in (self.vid, self.vid2):
                    state.delete_state(v)

    def seed(self, vid):
        job = uuid.uuid4().hex
        st = master_data.MASTER_MDB_PATH.stat()
        state.save_state(vid, {jobs.KEY: {"job_id":job, "job_viewer":str(vid), "job_region":region.CURRENT_REGION.get(), "master_pack":"",
            "base_master":[st.st_size,st.st_mtime_ns], "simulation_active":True,
            "ready_at":time.time()-1, "start_info":{}, "start_chara_info":{"fans":0}},
            "single_mode_team":{"data":{"chara_info":{"turn":1,"fans":0}}},
            "test_reward":0,"other":0})
        return job

    def simulate(self, vid, info, *, progress_callback=None):
        self.entered.set()
        full = state.get_state(vid)
        full["test_reward"] += 1
        full["single_mode_team"]["data"]["chara_info"]["turn"] = 78
        state.save_state(vid, full)
        if progress_callback:
            progress_callback(22, 30)
        if not self.release.wait(5):
            raise RuntimeError("test timed out")
        return {"completed":True,"turn":78,"actions":100}

    def wait_done(self, vid):
        for _ in range(150):
            run = state.load_lazy_key(vid, jobs.KEY)
            if not jobs.active(run):
                return run
            time.sleep(.025)
        self.fail("job did not finish")

    def test_start_checkpoint_and_tp_charge_are_atomic_and_idempotent(self):
        state.save_state(self.vid,{"tp_test":100})
        def start(payload):
            f=state.get_state(self.vid)
            f["single_mode_team"]={"data":{"chara_info":{"turn":1,"fans":0}}}
            state.save_state(self.vid,f)
            return {"data_headers":{"result_code":1}}
        def spend(viewer,full,start_chara,claimed):
            full["tp_test"]-=15
            return True
        payload={"viewer_id":self.vid,"single_mode_start_request_common":{"start_chara":{"scenario_id":1}}}
        with patch.object(idle.single_mode_team,"handle_start",start), \
             patch.object(idle.stamina,"spend_career_tp",spend), \
             patch.object(idle.stamina.TP,"read",return_value={"current_tp":85}), \
             patch.object(jobs,"submit"):
            self.assertEqual(idle.handle_start(payload)["data_headers"]["result_code"],1)
            first=state.load_lazy_key(self.vid,jobs.KEY)["job_id"]
            self.assertEqual(idle.handle_start(payload)["data_headers"]["result_code"],1)
        self.assertEqual(state.get_state(self.vid)["tp_test"],85)
        self.assertEqual(state.load_lazy_key(self.vid,jobs.KEY)["job_id"],first)

    def test_refused_tp_rolls_back_seeded_career(self):
        state.save_state(self.vid,{"tp_test":0})
        def start(payload):
            f=state.get_state(self.vid)
            f["single_mode_team"]={"data":{"chara_info":{"turn":1}}}
            state.save_state(self.vid,f)
            return {"data_headers":{"result_code":1}}
        payload={"viewer_id":self.vid,"single_mode_start_request_common":{"start_chara":{"scenario_id":1}}}
        with patch.object(idle.single_mode_team,"handle_start",start), \
             patch.object(idle.stamina,"spend_career_tp",return_value=False), \
             patch.object(jobs,"submit") as submit:
            self.assertEqual(idle.handle_start(payload)["data_headers"]["result_code"],205)
            submit.assert_not_called()
        self.assertEqual(state.get_state(self.vid).copy(),{"tp_test":0})

    def test_isolation_lock_latency_and_merge(self):
        job = self.seed(self.vid)
        with patch.object(idle.independent_training_controller, "simulate", self.simulate):
            jobs.submit(self.vid, job)
            self.assertTrue(self.entered.wait(3))
            begin = time.monotonic()
            with accounts.viewer_lock(self.vid):
                full = state.get_state(self.vid)
                self.assertEqual(full["test_reward"],0)
                self.assertEqual(full["single_mode_team"]["data"]["chara_info"]["turn"],1)
                full["other"] = 5
                state.save_state(self.vid,full)
            self.assertLess(time.monotonic()-begin,.5)
            self.release.set()
            self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
            self.assertEqual(state.get_state(self.vid)["test_reward"],1)
            self.assertEqual(state.get_state(self.vid)["other"],5)
            jobs.submit(self.vid, job)
            jobs.shutdown()
            self.assertEqual(state.get_state(self.vid)["test_reward"],1)

    def test_stale_admin_snapshot_cannot_undo_committed_rewards(self):
        job=self.seed(self.vid)
        stale=state.get_state(self.vid)
        self.assertEqual(stale["test_reward"],0)
        stale["other"]=20
        self.release.set()
        with patch.object(idle.independent_training_controller,"simulate",self.simulate):
            jobs.submit(self.vid,job)
            self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
        state.save_state(self.vid,stale)
        self.assertEqual(state.get_state(self.vid)["test_reward"],1)
        self.assertEqual(state.get_state(self.vid)["other"],20)

    def test_two_profiles_and_regions(self):
        a = self.seed(self.vid)
        with region.use_region("jp"):
            b = self.seed(self.vid)
        c = self.seed(self.vid2)
        observed = set()
        lock = threading.Lock()
        both = threading.Event()
        def sim(vid, info, **kw):
            with lock:
                observed.add((region.CURRENT_REGION.get(),vid))
                if len(observed)>=2:
                    both.set()
            return self.simulate(vid,info,**kw)
        with patch.object(idle.independent_training_controller,"simulate",sim):
            jobs.submit(self.vid,a)
            with region.use_region("jp"):
                jobs.submit(self.vid,b)
            jobs.submit(self.vid2,c)
            self.assertTrue(both.wait(3))
            self.release.set()
            self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
            self.assertTrue(self.wait_done(self.vid2)["simulation_complete"])
            with region.use_region("jp"):
                self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
            self.assertEqual(len(observed),3)

    def test_failure_discards_every_staged_write(self):
        job = self.seed(self.vid)
        def failure(vid, info, **kw):
            full = state.get_state(vid)
            full["test_reward"] = 99
            state.save_state(vid,full)
            raise RuntimeError("injected crash")
        with patch.object(idle.independent_training_controller,"simulate",failure):
            jobs.submit(self.vid,job)
            self.assertTrue(self.wait_done(self.vid)["simulation_failed"])
        self.assertEqual(state.get_state(self.vid)["test_reward"],0)

    def test_restart_replays_persisted_checkpoint(self):
        self.seed(self.vid)
        # Simulated interrupted process: no executor future, only durable
        # marker and initial rows are present. Discard its private overlay.
        before = state.snapshot_rows(self.vid)
        with state.isolated(self.vid,before):
            f=state.get_state(self.vid);f["test_reward"]=99;state.save_state(self.vid,f)
        state.close()
        self.release.set()
        with patch.object(idle.independent_training_controller,"simulate",self.simulate):
            jobs.resume()
            self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
        self.assertEqual(state.get_state(self.vid)["test_reward"],1)

    def test_process_crash_leaves_checkpoint_recoverable(self):
        self.seed(self.vid)
        code = """
import os, sys
from app import state
vid=sys.argv[1]
with state.isolated(vid,state.snapshot_rows(vid)):
    f=state.get_state(vid)
    f["test_reward"]=99
    state.save_state(vid,f)
    os._exit(17)
"""
        result=subprocess.run([sys.executable,"-c",code,self.vid],timeout=10)
        self.assertEqual(result.returncode,17)
        self.assertEqual(state.get_state(self.vid)["test_reward"],0)
        self.release.set()
        with patch.object(idle.independent_training_controller,"simulate",self.simulate):
            jobs.resume()
            self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
        self.assertEqual(state.get_state(self.vid)["test_reward"],1)

    def test_conflict_replays_without_losing_reward(self):
        job = self.seed(self.vid)
        with patch.object(idle.independent_training_controller,"simulate",self.simulate):
            jobs.submit(self.vid,job)
            self.assertTrue(self.entered.wait(3))
            full=state.get_state(self.vid);full["test_reward"]=10;state.save_state(self.vid,full)
            self.release.set()
            self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
        self.assertEqual(state.get_state(self.vid)["test_reward"],11)

    def test_timer_wait_does_not_block_loop_and_disconnect_does_not_cancel_job(self):
        job = self.seed(self.vid)
        from app import profile_sessions
        async def run():
            t=asyncio.create_task(jobs.wait_for_result("idle_single_mode/end",{},None))
            await asyncio.sleep(.15)
            self.assertFalse(t.done())
            t.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await t
            self.assertTrue(jobs.active(state.load_lazy_key(self.vid,jobs.KEY)))
            self.release.set()
            await jobs.wait_for_result("idle_single_mode/end",{},None)
        with patch.object(idle.independent_training_controller,"simulate",self.simulate), \
             patch.object(profile_sessions,"waiting_target",return_value=self.vid):
            jobs.submit(self.vid,job)
            self.assertTrue(self.entered.wait(3))
            asyncio.run(run())
            self.assertTrue(self.wait_done(self.vid)["simulation_complete"])
