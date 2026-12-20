"""Tests for the verbose wrapper. No native races or accounts required."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import calibrate_team_trials as cli


class VerboseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.cp=self.root/"checkpoint.json"
        self.log=self.root/"calibration.log"
        self.log.touch()
        self.time=0

    def snapshot(self, teams=None, matches=None, fingerprint="test"):
        self.cp.write_text(json.dumps({"fingerprint":fingerprint,"teams":teams or {},"matches":matches or {}}),encoding="utf-8")

    def progress(self):
        return cli.Progress(2, 8, self.cp, "test", self.log, clock=lambda:self.time)

    def test_partial_and_durable_careers_no_double_count(self):
        self.snapshot({"entry:0":{}})
        p=self.progress()
        self.assertEqual(p.counts(),(15,0))
        self.log.write_text("entry team 1: career 3/15 rating=1234\n",encoding="utf-8")
        p.read_log()
        self.assertEqual(p.counts(),(18,0))
        self.snapshot({"entry:0":{},"entry:1":{}})
        p.read_checkpoint()
        self.assertEqual(p.counts(),(30,0))
        with self.log.open("a",encoding="utf-8") as f:
            f.write("established team 2: career 1/15 rating=5678\n")
        p.read_log()
        self.assertEqual(p.counts(),(31,0))

    def test_same_timestamp_and_size_snapshot(self):
        # Force the exact Windows failure even on filesystems with higher
        # timestamp resolution; also defeat size-based shortcuts.
        first = {"fingerprint":"test","teams":{"entry:0":{}},"matches":{}}
        second = {"fingerprint":"test","teams":{"entry:0":{},"entry:1":{}},"matches":{}}
        self.cp.write_text(json.dumps(first).ljust(512),encoding="utf-8")
        p = self.progress()
        stamp = self.cp.stat()
        self.assertEqual(p.counts(),(15,0))
        self.cp.write_text(json.dumps(second).ljust(512),encoding="utf-8")
        os.utime(self.cp,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        self.assertEqual(self.cp.stat().st_mtime_ns,stamp.st_mtime_ns)
        self.assertEqual(self.cp.stat().st_size,stamp.st_size)
        p.read_checkpoint()
        self.assertEqual(p.counts(),(30,0))

    def test_unreadable_snapshot_retries(self):
        self.snapshot({"entry:0":{}})
        p = self.progress()
        self.cp.write_text("{",encoding="utf-8")
        p.read_checkpoint()
        self.assertEqual(p.counts(),(15,0))
        self.snapshot({"entry:0":{},"entry:1":{}})
        p.read_checkpoint()
        self.assertEqual(p.counts(),(30,0))

    def test_resume_and_career_eta(self):
        self.snapshot({"entry:0":{}})
        p=self.progress()
        self.log.write_text("entry team 1: career 2/15 rating=9999\n",encoding="utf-8")
        self.time=20
        out=io.StringIO()
        with redirect_stdout(out):
            p.update()
        self.assertIn("Careers 17/60",out.getvalue())
        self.assertIn("Career ETA 00:07:10",out.getvalue())

    def test_matches_eta_on_resume(self):
        teams={f"{c}:{i}":{} for c in ("entry","established") for i in range(2)}
        self.snapshot(teams,{"entry:0":[100]*4})
        p=self.progress()
        self.time=20
        self.snapshot(teams,{"entry:0":[100]*6})
        out=io.StringIO()
        with redirect_stdout(out):
            p.update()
        self.assertIn("Matches 6/32",out.getvalue())
        self.assertIn("Races 30/160",out.getvalue())
        self.assertIn("ETA 00:04:20",out.getvalue())

    def test_ignore_wrong_fingerprint_and_partial_line(self):
        self.snapshot({"entry:0":{}},fingerprint="old")
        p=self.progress()
        self.assertEqual(p.counts(),(0,0))
        self.log.write_text("entry team 0: career 1/15 rating=",encoding="utf-8")
        p.read_log()
        self.assertEqual(p.counts(),(0,0))
        with self.log.open("a",encoding="utf-8") as f: f.write("5678\n")
        p.read_log()
        self.assertEqual(p.counts(),(1,0))

    def test_final_progress_and_heartbeat(self):
        p=self.progress()
        out=io.StringIO()
        with redirect_stdout(out):
            p.update()
            p.update()
            self.time=16
            p.update()
        self.assertEqual(len(out.getvalue().splitlines()),2)
        teams={f"{c}:{i}":{} for c in ("entry","established") for i in range(2)}
        self.snapshot(teams,{key:[123]*8 for key in teams})
        with redirect_stdout(out):
            p.update()
        self.assertIn("Validation",out.getvalue())
        self.assertIn("Matches 32/32",out.getvalue())

    def command(self, code):
        return [sys.executable,"-c",code,"--scenario","5","--teams","2","--matches","8",
                "--checkpoint",str(self.cp),"--fingerprint","test"]

    def test_real_subprocess_log_and_failure(self):
        out=io.StringIO()
        with self.log.open("w",encoding="utf-8") as log, redirect_stdout(out):
            result=cli.verbose_run(self.command("print('entry team 0: career 1/15 rating=1234')"),
                stdout=log,stderr=subprocess.STDOUT,check=True,timeout=10)
        self.assertEqual(result.returncode,0)
        self.assertIn("career 1/15",self.log.read_text())
        self.assertIn("Careers 1/60",out.getvalue())
        with self.log.open("w",encoding="utf-8") as log, redirect_stdout(out), redirect_stderr(out):
            with self.assertRaises(subprocess.CalledProcessError):
                cli.verbose_run(self.command("import sys;print('failure');sys.exit(1)"),
                    stdout=log,stderr=subprocess.STDOUT,check=True,timeout=10)
        self.assertIn("failure",self.log.read_text())

    def test_worker_timeout(self):
        with self.log.open("w",encoding="utf-8") as log, redirect_stdout(io.StringIO()):
            with self.assertRaises(subprocess.TimeoutExpired):
                cli.verbose_run(self.command("import time;time.sleep(10)"),
                    stdout=log,stderr=subprocess.STDOUT,check=True,timeout=.1)


if __name__=="__main__":
    unittest.main(verbosity=2)
