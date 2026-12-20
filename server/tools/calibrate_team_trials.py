#!/usr/bin/env python3
"""Team Trials calibration CLI, with optional read-only live progress monitor.

The V3 manager lives byte-for-byte unchanged in calibrate_team_trials_core.py.
Its fingerprint and checkpoint compatibility are intentionally preserved.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import calibrate_team_trials_core as core

CAREER_LINE = re.compile(r"(entry|established) team (\d+): career (\d+)/15 rating=(\d+)")
POLL_SECONDS = 2
HEARTBEAT_SECONDS = 15


def _duration(seconds):
    if seconds is None:
        return "--:--:--"
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _read_checkpoint_text(path):
    """Read one snapshot without keeping the writer's destination locked.

    On Windows allow delete sharing as well as read/write sharing, since the
    worker publishes with os.replace. On other platforms an open file can
    already be replaced atomically.
    """
    if os.name != "nt":
        return path.read_text(encoding="utf-8")
    import ctypes
    from ctypes import wintypes
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                       wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD,
                       wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    handle = create(str(path), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            fd = None  # stream owns the descriptor and OS handle now
            return stream.read()
    finally:
        if fd is not None:
            os.close(fd)


class Progress:
    """Combine durable checkpoint counts and in-flight Career log messages."""
    def __init__(self, teams, matches, checkpoint, fingerprint, log_path, clock=time.monotonic):
        self.teams = teams
        self.matches = matches
        self.expected = {f"{c}:{i}" for c in ("entry", "established") for i in range(teams)}
        self.checkpoint = Path(checkpoint)
        self.fingerprint = fingerprint
        self.log_path = Path(log_path)
        self.clock = clock
        self.started = clock()
        self.completed_teams = set()
        self.career_counts = {}
        self.match_counts = {}
        self.offset = 0
        self.pending = b""
        self.latest = None
        self.last_print = None
        self.last_counts = None
        self.read_checkpoint()
        self.base_careers, self.base_matches = self.counts()
        self.match_started = self.started if self.base_careers == self.career_total else None

    @property
    def career_total(self):
        return 2*self.teams*15

    @property
    def match_total(self):
        return 2*self.teams*self.matches

    def read_checkpoint(self):
        try:
            # Never skip a checkpoint based on its file timestamp: rapid
            # writes on Windows can share the same mtime, even on replacement.
            # Poll the actual content; the worker's atomic snapshot is the
            # authority, not filesystem metadata.
            doc = json.loads(_read_checkpoint_text(self.checkpoint))
            if not isinstance(doc, dict):
                return
            if doc.get("fingerprint") != self.fingerprint:
                return
            teams = doc.get("teams") or {}
            matches = doc.get("matches") or {}
            self.completed_teams.update(self.expected.intersection(teams))
            for key, partial in (doc.get("partial_teams") or {}).items():
                if key in self.expected and isinstance(partial, dict):
                    count = len(partial.get("roster") or [])
                    self.career_counts[key] = max(self.career_counts.get(key, 0), min(15, count))
            for key, scores in matches.items():
                if key in self.expected and isinstance(scores, list):
                    self.match_counts[key] = max(self.match_counts.get(key, 0), min(self.matches, len(scores)))
        except (OSError, ValueError, TypeError, AttributeError):
            # Atomic replace may race this read, especially on Windows.
            # Observe the next successful snapshot; don't affect calibration.
            return

    def read_log(self):
        try:
            with self.log_path.open("rb") as stream:
                stream.seek(self.offset)
                while True:
                    chunk = stream.read(65536)
                    if not chunk:
                        break
                    self.offset += len(chunk)
                    lines = (self.pending + chunk).split(b"\n")
                    self.pending = lines.pop()
                    for raw in lines:
                        found = CAREER_LINE.search(raw.decode("utf-8", errors="replace"))
                        if not found:
                            continue
                        cohort, index, done, rating = found.groups()
                        local_index = int(index) - (self.teams if cohort == "established" else 0)
                        key = f"{cohort}:{local_index}"
                        if key not in self.expected or not 1 <= int(done) <= 15:
                            continue
                        self.career_counts[key] = max(self.career_counts.get(key, 0), int(done))
                        self.latest = f"{cohort} team {local_index+1}/{self.teams}, Career {done}/15 (rating {rating})"
        except OSError:
            pass

    def counts(self):
        careers = sum(15 if k in self.completed_teams else self.career_counts.get(k, 0) for k in self.expected)
        matches = sum(self.match_counts.values())
        return careers, matches

    def update(self, force=False):
        self.read_log()
        self.read_checkpoint()
        now = self.clock()
        careers, matches = self.counts()
        if careers == self.career_total and self.match_started is None:
            self.match_started = now
        if not force and self.last_counts == (careers, matches) and self.last_print is not None and now-self.last_print < HEARTBEAT_SECONDS:
            return
        self.last_counts = careers, matches
        self.last_print = now
        elapsed = now-self.started
        career_eta = match_eta = None
        if careers < self.career_total:
            measured = careers-self.base_careers
            if measured:
                career_eta = (self.career_total-careers)*elapsed/measured
            phase = "Career"
            detail = ("Last completed: "+self.latest) if self.latest else "Preparing / training first Career"
            eta = f"Career ETA {_duration(career_eta)}; total ETA pending race timing"
        elif matches < self.match_total:
            measured = matches-self.base_matches
            if measured:
                match_eta = (self.match_total-matches)*(now-self.match_started)/measured
            phase = "Matches"
            detail = "Simulating five-race encounters"
            eta = f"Race/remaining ETA {_duration(match_eta)}"
        else:
            phase = "Validation"
            detail = "All recorded encounters complete; validating results"
            eta = "Final validation pending"
        print(f"[{_duration(elapsed)}] {phase} | "
              f"Careers {careers}/{self.career_total} ({100*careers/self.career_total:.1f}%) | "
              f"Matches {matches}/{self.match_total} ({100*matches/self.match_total:.1f}%) | "
              f"Races {matches*5}/{self.match_total*5} | {eta} | {detail}", flush=True)


def _arg(cmd, name):
    return cmd[cmd.index(name)+1]


def verbose_run(cmd, *, stdout, stderr, check, timeout, **kwargs):
    """Same worker invocation, same disk log, plus a bounded live observer."""
    env = dict(kwargs.get("env") or {})
    env.update(PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    kwargs["env"] = env
    progress = Progress(int(_arg(cmd,"--teams")), int(_arg(cmd,"--matches")),
                        _arg(cmd,"--checkpoint"), _arg(cmd,"--fingerprint"), stdout.name)
    print(f"Calibration: scenario {_arg(cmd,'--scenario')} | {env.get('UMA_REGION','global')} | "
          f"log: {stdout.name}", flush=True)
    print(f"Resuming {progress.base_careers} saved Careers, {progress.base_matches} saved matches.", flush=True)
    with subprocess.Popen(cmd, stdout=stdout, stderr=stderr, **kwargs) as proc:
        deadline = time.monotonic()+timeout
        try:
            while proc.poll() is None:
                progress.update()
                remaining=deadline-time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                try:
                    proc.wait(timeout=min(POLL_SECONDS, remaining))
                except subprocess.TimeoutExpired:
                    pass
            progress.update(force=True)
        except BaseException:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            raise
        if check and proc.returncode:
            print(f"Worker failed (exit {proc.returncode}); see {stdout.name}", file=sys.stderr, flush=True)
            raise subprocess.CalledProcessError(proc.returncode, cmd)
        return subprocess.CompletedProcess(cmd, proc.returncode)


class _SubprocessProxy:
    # Only the existing manager's worker launch is replaced; the core and its
    # fingerprint remain untouched. Don't monkeypatch the stdlib for other code.
    run = staticmethod(verbose_run)
    def __getattr__(self, name):
        return getattr(subprocess, name)


def main():
    if "--help" in sys.argv or "-h" in sys.argv:
        print("Additional option: --verbose   Display progress and estimated remaining time; preserve full log.")
    if "--verbose" in sys.argv[1:]:
        sys.argv = [arg for arg in sys.argv if arg != "--verbose"]
        if "--worker" not in sys.argv:
            core.subprocess = _SubprocessProxy()
            if not any(flag in sys.argv for flag in ("--status", "--check", "--help", "-h")):
                print("Checking calibration inputs and compatible checkpoints...", flush=True)
    return core.main()


if __name__ == "__main__":
    raise SystemExit(main())
