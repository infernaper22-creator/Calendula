"""Transport and isolation regressions; no changes to simulation rules."""
import concurrent.futures
import io
import json
import multiprocessing
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from app import custom_support, master_data, region
from app import patch as response_patch
from app.simulation import race_exact_engine as exact, race_simulator as sim


def _context_probe():
    return region.CURRENT_REGION.get(), custom_support.CURRENT_PACK.get()


def _spawn_context_probe(current_region, pack):
    # Executed in a fresh interpreter, not relying on the parent's mocks.
    with patch.object(sim, "_simulate_job", side_effect=lambda job: _context_probe()):
        result = sim._simulate_job_in_context({}, current_region, pack)
        return result, _context_probe()


class RaceStability42(unittest.TestCase):
    def setUp(self):
        self.input = {"horses": [{}], "seed": 17, "region": "global"}
        self.reply = {"runner_count": 1, "frames": [{"horses": [{}]}],
                      "results": [{}], "events": [], "version": 100000002,
                      "distance_diff_max": 1, "diagnostics": {},
                      "provenance": {"seed": 17, "region": "global"}}

    @staticmethod
    def worker(line):
        proc = Mock()
        proc.stdin = io.StringIO()
        proc.stdout = io.StringIO(line)
        return proc

    def test_bad_reply_restarted_with_identical_input(self):
        for line in ('', 'not json\n', '[]\n', json.dumps({"runner_count": 99}),
                     json.dumps({**self.reply, "frames": [{"horses": []}]}),
                     json.dumps({**self.reply, "provenance": {"seed": 18, "region": "global"}})):
            with self.subTest(line=line):
                bad, good = self.worker(line), self.worker(json.dumps(self.reply))
                with patch.object(exact, "_worker", side_effect=[bad, good]), patch.object(exact, "_close_worker") as close:
                    self.assertEqual(exact.run_input(self.input), self.reply)
                    close.assert_called_once()
                    self.assertEqual(bad.stdin.getvalue(), good.stdin.getvalue())
                    self.assertEqual(json.loads(good.stdin.getvalue()), self.input)

    def test_double_failure_and_explicit_engine_error(self):
        with patch.object(exact, "_worker", side_effect=[self.worker('invalid'), self.worker('null')]) as worker, patch.object(exact, "_close_worker") as close:
            with self.assertRaisesRegex(RuntimeError, "failed twice"):
                exact.run_input(self.input)
            self.assertEqual(worker.call_count, 2)
            self.assertEqual(close.call_count, 2)
        with patch.object(exact, "_worker", return_value=self.worker('{"error":"application failure"}')) as worker, patch.object(exact, "_close_worker") as close:
            with self.assertRaisesRegex(RuntimeError, "application failure"):
                exact.run_input(self.input)
            worker.assert_called_once()
            close.assert_not_called()

    def test_worker_launch_failure_removes_export_directory(self):
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / "export"
            work.mkdir()
            with patch.object(exact, "_proc", None), patch.object(exact, "_work_dir", None), patch.object(exact.tempfile, "mkdtemp", return_value=str(work)), patch.object(master_data, "query", return_value=[]), patch.object(exact.subprocess, "Popen", side_effect=FileNotFoundError("missing")):
                with self.assertRaises(FileNotFoundError):
                    exact._worker()
                self.assertFalse(work.exists())
                self.assertIsNone(exact._proc)
                self.assertIsNone(exact._work_dir)

    def test_close_releases_resources_even_when_wait_times_out(self):
        with tempfile.TemporaryDirectory() as root:
            work = Path(root) / "export"
            work.mkdir()
            proc = self.worker("")
            proc.poll.return_value = None
            proc.wait.side_effect = subprocess.TimeoutExpired("worker", 2)
            with patch.object(exact, "_proc", proc), patch.object(exact, "_work_dir", str(work)):
                exact._close_worker()
                self.assertTrue(proc.stdin.closed and proc.stdout.closed)
                self.assertFalse(work.exists())
                self.assertIsNone(exact._proc)
                self.assertIsNone(exact._work_dir)

    def test_skill_metadata_cache_uses_region_and_revision(self):
        exact._is_unique.cache_clear()
        sim._unique_skill_ids.cache_clear()
        def rarity(*args):
            return {"rarity": 3 if _context_probe() == ("global", "a") else 1}
        def ids(*args):
            return [{"id": 42}] if rarity()["rarity"] == 3 else []
        try:
            with patch.object(master_data, "query_one", side_effect=rarity) as q, patch.object(master_data, "query", side_effect=ids) as many:
                for r, p, expected in [("global", "a", True), ("global", "b", False),
                                       ("jp", "a", False), ("global", "a", True)]:
                    with region.use_region(r), custom_support.use_pack(p):
                        self.assertEqual(exact._is_unique(42), expected)
                        self.assertEqual("42" in sim._unique_skill_ids(), expected)
                self.assertEqual(q.call_count, 3)
                self.assertEqual(many.call_count, 3)
        finally:
            exact._is_unique.cache_clear()
            sim._unique_skill_ids.cache_clear()

    def test_parallel_dispatch_forwards_context_without_mutating_jobs(self):
        jobs = [{"horses": [{"skill_array": [1] * 200}]} for _ in range(2)]
        fake_pool = Mock()
        fake_pool.__enter__ = Mock(return_value=fake_pool)
        fake_pool.__exit__ = Mock(return_value=False)
        fake_pool.map.side_effect = lambda fn, *args: map(fn, *args)
        with region.use_region("jp"), custom_support.use_pack("revision"):
            with patch.object(concurrent.futures, "ProcessPoolExecutor", return_value=fake_pool) as factory, patch.object(sim, "_simulate_job", side_effect=lambda job: _context_probe()):
                self.assertEqual(sim.run_races(jobs), [("jp", "revision")] * 2)
                self.assertEqual(factory.call_args.kwargs["mp_context"].get_start_method(), "spawn")
        self.assertEqual(set(jobs[0]), {"horses"})

    def test_spawned_interpreter_receives_and_restores_context(self):
        with concurrent.futures.ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn")) as pool:
            result, after = pool.submit(_spawn_context_probe, "jp", "revision").result(timeout=15)
        self.assertEqual(result, ("jp", "revision"))
        self.assertEqual(after, (region.PROCESS_REGION, ""))

    def test_existing_disabled_competition_does_not_touch_other_systems(self):
        data = {"data": {"champions_info": {"champions_id": 42, "state": 1},
                         "champions_mission_array": [1],
                         "menu_badge_info": {"champions_mission_array": [2], "other": 5},
                         "challenge_match": {"state": 1}}}
        response_patch._hide_champions_meeting(data)
        self.assertEqual(data["data"]["champions_info"], {"champions_id": 0, "state": 0})
        self.assertEqual(data["data"]["champions_mission_array"], [])
        self.assertEqual(data["data"]["menu_badge_info"], {"champions_mission_array": [], "other": 5})
        self.assertEqual(data["data"]["challenge_match"], {"state": 1})
