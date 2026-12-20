#!/usr/bin/env python3
"""Read-only local race regression benchmark. No official-server data or network."""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

if __package__:
    from .compare_local_races import canonical, compare, inspect, number
else:
    from compare_local_races import canonical, compare, inspect, number

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
SCHEMA = 1
SEEDS = (12345, 82721)


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def file_digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def choose_courses(rows):
    # Choose representatives from the local catalog, not official benchmarks.
    by_distance = {}
    for row in sorted(rows, key=lambda x: (x["distance"], x["id"])):
        by_distance.setdefault(row["distance"], row["id"])
    vals = list(by_distance.values())
    if not vals:
        raise ValueError("no locally available courses")
    return list(dict.fromkeys(vals[i] for i in (0, len(vals)//2, len(vals)-1)))


def build_cases(md, exact, selected=None, skill_ids=None, runner_counts=None, mixed=False):
    runner_counts = [4] if runner_counts is None else list(runner_counts)
    if (not runner_counts or len(set(runner_counts)) != len(runner_counts)
            or any(type(n) is not int or not 1 <= n <= 18 for n in runner_counts)):
        raise ValueError("runner counts must be distinct integers in 1..18")
    rows = md.query("""SELECT DISTINCT c.id,c.distance FROM race_course_set c
        JOIN race r ON r.course_set=c.id JOIN race_instance i ON i.race_id=r.id
        WHERE c.distance>0 ORDER BY c.distance,c.id""")
    available = {r["id"] for r in rows}
    courses = selected if selected else choose_courses(rows)
    if not set(courses) <= available:
        raise ValueError("requested course not in local catalog")
    if len(set(courses)) != len(courses):
        raise ValueError("duplicate course selection")
    if skill_ids is None:
        # Sampling only; no assumptions about activation probability or effects.
        skill_ids = [r["id"] for r in md.query(
            "SELECT id FROM skill_data WHERE rarity=1 AND condition_1<>'' ORDER BY id LIMIT 3")]
    if len(set(skill_ids)) != len(skill_ids):
        raise ValueError("duplicate skill selection")
    for sid in skill_ids:
        if not md.query_one("SELECT id FROM skill_data WHERE id=?", (sid,)):
            raise ValueError(f"unknown local skill ID {sid}")
    result = []
    for course in courses:
        instance = md.query_one("""SELECT i.id FROM race_instance i JOIN race r ON i.race_id=r.id
            WHERE r.course_set=? ORDER BY r.id,i.id LIMIT 1""", (course,))
        if instance is None:
            raise ValueError(f"course {course} has no local instance")
        for seed in SEEDS:
            for count in runner_counts:
                variants = ["empty", "equipped"] if skill_ids else ["empty"]
                if mixed and skill_ids:
                    variants.append("mixed")
                for variant in variants:
                    horses = []
                    for i in range(count):
                        # Keep the original four-runner inputs byte-compatible.
                        j = i % 4
                        ids = skill_ids if variant == "equipped" else (
                            skill_ids[:1 + i % len(skill_ids)] if variant == "mixed" and i % 2 == 0 else [])
                        horses.append({"speed": 600+100*j, "stamina": 300+200*j, "power": 600+50*j,
                            "guts": 450, "wisdom": 500, "running_style": j+1, "motivation": 3,
                            "viewer_id": int(i == 0),
                            "skill_array": [{"skill_id": sid, "level": 1} for sid in ids]})
                    gates = [3, 1, 4, 2] if count == 4 else list(range(count, 0, -1))
                    raw, order = exact.build_input(horses, course, 1, 1, 1, seed, gates,
                                                   race_context={"race_instance_id": instance["id"]})
                    suffix = variant if count == 4 else f"{count}r-{variant}"
                    result.append({"name": f"{course}-{seed}-{suffix}",
                                   "input": raw, "gates": gates, "order": order})
    return result


def check_cases(cases, region):
    if not isinstance(cases, list) or not cases:
        raise ValueError("empty corpus")
    names = set()
    for c in cases:
        name, raw = c["name"], c["input"]
        if not isinstance(name, str) or not name or name in names:
            raise ValueError("invalid or duplicate case name")
        names.add(name)
        if raw["region"] != region or type(raw["seed"]) is not int:
            raise ValueError(f"{name}: input region/seed mismatch")
        if not isinstance(raw["horses"], list) or not raw["horses"]:
            raise ValueError(f"{name}: empty roster")
        n = len(raw["horses"])
        for key, start in (("order", 0), ("gates", 1)):
            values = c[key]
            if (not isinstance(values, list) or any(type(i) is not int for i in values)
                    or sorted(values) != list(range(start, start+n))):
                raise ValueError(f"{name}: invalid {key}")
        if sorted(range(n), key=c["gates"].__getitem__) != c["order"]:
            raise ValueError(f"{name}: inconsistent gate mapping")
        canonical(c)


def execute_case(case, exact):
    raw = case["input"]
    snapshot = exact.run_input(raw)
    result = exact.adapt_result(snapshot, raw["seed"], raw["course_set"], case["gates"],
                                case["order"], raw["horses"])
    # Do not store compressed replay blobs or nondeterministic logging metadata.
    observed = {k: result[k] for k in ("seed", "engine", "course_set_id", "gate_assignment",
                                       "frames", "results", "skillEvents", "raceEvents", "distanceDiffMax")}
    diagnostics = result["diagnostics"]
    if isinstance(diagnostics, dict):
        observed["engine_diagnostics"] = {k: diagnostics[k] for k in ("rng_calls", "unsupported")
                                           if k in diagnostics}
    return observed


def measure(case, result):
    raw = case["input"]
    if (result["seed"] != raw["seed"] or result["course_set_id"] != raw["course_set"]
            or result["gate_assignment"] != case["gates"]):
        raise ValueError("result identity does not match case")
    _, ranks, times, _, _ = inspect({"input": raw, "result": result})
    n = len(raw["horses"])
    if len(ranks) != n or any(t <= 0 for t in times):
        raise ValueError("invalid result count or finish time")
    # Report observations; do not infer universal physical bounds or skill rules.
    prev = None
    acc_min = acc_max = None
    backwards = negative_speed = 0
    limits = {}
    for f in result["frames"]:
        for i, h in enumerate(f["horses"]):
            for key in ("pos", "speed", "hp", "lane"):
                x = number(h[key], key)
                bound = limits.setdefault(key, [x, x])
                bound[0], bound[1] = min(bound[0], x), max(bound[1], x)
            negative_speed += h["speed"] < 0
            if prev is not None:
                p = prev["horses"][i]
                backwards += h["pos"] < p["pos"]
                a = number((h["speed"] - p["speed"])/(f["t"]-prev["t"]), "sampled acceleration")
                acc_min = a if acc_min is None else min(acc_min, a)
                acc_max = a if acc_max is None else max(acc_max, a)
        prev = f
    groups = defaultdict(list)
    for e in result["skillEvents"]:
        groups[(e["horseIndex"], str(e["skillId"]))].append(e)
    events = []
    for (runner, sid), group in sorted(groups.items()):
        ts = sorted(e["t"] for e in group)
        durations = [e["duration"] for e in group if e.get("duration", -1) >= 0]
        events.append({"runner": runner, "skill_id": sid, "count": len(group),
                       "min_observed_interval": min((b-a for a,b in zip(ts, ts[1:])), default=None),
                       "finite_duration_range": [min(durations), max(durations)] if durations else None,
                       "targeted_events": sum(bool(e.get("targets")) for e in group)})
    equipped = {str(s["skill_id"]) for h in raw["horses"] for s in h.get("skill_array", [])}
    observed = {str(e["skillId"]) for e in result["skillEvents"]}
    return {"runners": n, "frames": len(result["frames"]),
            "finish_time_range": [min(times), max(times)], "sampled_ranges": limits,
            "sampled_acceleration_range": [acc_min, acc_max] if acc_min is not None else None,
            "backwards_position_samples": backwards, "negative_speed_samples": negative_speed,
            "skill_observations": events, "skill_event_count": len(result["skillEvents"]),
            "equipped_skill_ids": sorted(equipped),
            "observed_equipped_skill_ids": sorted(equipped & observed),
            "engine_diagnostics": result.get("engine_diagnostics", {})}


def check_baseline(baseline, info):
    if baseline.get("schema") != SCHEMA or baseline.get("status") != "passed":
        raise ValueError("baseline must be a successful benchmark of the same schema")
    for k in ("region", "master_sha256", "assets_sha256"):
        if baseline["environment"][k] != info[k]:
            raise ValueError(f"baseline context differs: {k}")
    check_cases(baseline["cases"], info["region"])
    if baseline.get("corpus_sha256") != digest(baseline["cases"]):
        raise ValueError("baseline corpus changed")
    if set(baseline["runs"]) != {c["name"] for c in baseline["cases"]}:
        raise ValueError("baseline result set is incomplete")
    for case in baseline["cases"]:
        record = baseline["runs"][case["name"]]
        if (len(record.get("attempts", [])) != baseline["repeats"]
                or baseline["repeats"] < 2
                or any(a["status"] != "ok" or a.get("sha256") != record["result_sha256"]
                       for a in record["attempts"])
                or record["result_sha256"] != digest(record["result"])):
            raise ValueError("baseline observations damaged or unsuccessful")
        measure(case, record["result"])


def run_benchmark(cases, call, repeats, info, baseline=None, progress=lambda x: None):
    check_cases(cases, info["region"])
    if type(repeats) is not int or repeats < 2:
        raise ValueError("at least two repetitions required")
    runs = {c["name"]: {"attempts": [], "comparisons": []} for c in cases}
    bad = False
    for repeat in range(repeats):
        for case in cases:
            name = case["name"]
            record = runs[name]
            start = time.monotonic()
            try:
                result = call(case)
                summary = measure(case, result)
                h = digest(result)
                if "result" not in record:
                    record.update(result=result, summary=summary, result_sha256=h)
                else:
                    ref = {"input": case["input"], "result": record["result"]}
                    candidate = {"input": case["input"], "result": result}
                    record["comparisons"].append({"repeat": repeat+1, **compare(ref, candidate)})
                same = h == record["result_sha256"]
                bad |= not same
                attempt = {"status": "ok" if same else "different", "sha256": h}
            except Exception as exc:
                bad = True
                attempt = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            attempt["seconds"] = round(time.monotonic()-start, 3)
            record["attempts"].append(attempt)
            progress(f"{repeat+1}/{repeats} {name}: {attempt['status']} ({attempt['seconds']}s)")
    if baseline is not None:
        for case in cases:
            name = case["name"]
            record = runs[name]
            if "result" not in record:
                continue
            try:
                old = baseline["runs"][name]["result"]
                new = record["result"]
                ref = {"input": case["input"], "result": old}
                candidate = {"input": case["input"], "result": new}
                record["baseline_comparison"] = compare(ref, candidate)
                record["baseline_equal"] = digest(old) == digest(new)
                bad |= not record["baseline_equal"]
            except Exception as exc:
                bad = True
                record["baseline_error"] = f"{type(exc).__name__}: {exc}"
    return {"schema": SCHEMA, "status": "differences_or_errors" if bad else "passed",
            "environment": info, "repeats": repeats, "corpus_sha256": digest(cases), "cases": cases, "runs": runs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", choices=("global", "jp"), default="global")
    parser.add_argument("--master", type=Path, help="Local master; required for JP")
    parser.add_argument("--assets", type=Path, help="Local native engine resources for selected region")
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--course", type=int, action="append")
    parser.add_argument("--skill", type=int, action="append")
    parser.add_argument("--runners", type=int, action="append", help="Synthetic roster size 1..18; repeat for more sizes")
    parser.add_argument("--mixed-skills", action="store_true", help="Add mixed equipped/unequipped roster cases")
    parser.add_argument("--repeats", type=int, default=2, choices=range(2, 6))
    parser.add_argument("--baseline", type=Path, help="Replay exact corpus of successful prior report")
    parser.add_argument("--output", type=Path, required=True, help="New JSON report; never overwrites")
    args = parser.parse_args()
    try:
        if args.output.exists() or not args.output.parent.is_dir():
            raise ValueError("output must be a new file in an existing directory")
        if args.region == "jp" and args.master is None:
            raise ValueError("JP requires explicit --master; never substitutes Global master")
        if args.baseline and (args.course or args.skill or args.runners or args.mixed_skills):
            raise ValueError("baseline already defines inputs; cannot combine with corpus options")
        master = (args.master or ROOT / "master.mdb").resolve(strict=True)
        assets = (args.assets or SERVER / "data" /
                  ("race_param_define_global.json" if args.region == "global" else "race_param_define.json")).resolve(strict=True)
        exe = (args.exe or SERVER / "race_exact_rs" / "target" / "release" /
               ("race_exact_rs.exe" if os.name == "nt" else "race_exact_rs")).resolve(strict=True)
        info = {"region": args.region, "master_sha256": file_digest(master),
                "assets_sha256": file_digest(assets), "executable_sha256": file_digest(exe),
                "adapter_sha256": file_digest(SERVER / "app" / "simulation" / "race_exact_engine.py")}
        baseline = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline else None
        if baseline is not None:
            check_baseline(baseline, info)
        with tempfile.TemporaryDirectory(prefix="local-race-benchmark-") as scratch:
            # Fresh CLI process; isolate all region-specific writes and force explicit resources.
            os.environ.update(UMA_REGION=args.region, UMA_DATA_ROOT=scratch,
                              MASTER_MDB_PATH=str(master), UMA_RACE_EXACT_RS_EXE=str(exe),
                              UMA_RACE_EXACT_ASSETS=str(assets))
            sys.path.insert(0, str(SERVER))
            from app import master_data as md
            from app import custom_support
            from app.simulation import race_exact_engine as exact
            try:
                with custom_support.use_pack(""):
                    cases = baseline["cases"] if baseline is not None else build_cases(md, exact, args.course, args.skill, args.runners, args.mixed_skills)
                    report = run_benchmark(cases, lambda c: execute_case(c, exact), args.repeats,
                                           info, baseline, lambda x: print(x, flush=True))
            finally:
                exact._close_worker()
                md.close_connection()
        for path, key in ((master, "master_sha256"), (assets, "assets_sha256"), (exe, "executable_sha256")):
            if file_digest(path) != info[key]:
                report["status"] = "differences_or_errors"
                report.setdefault("environment_errors", []).append(f"resource changed during run: {key}")
        payload = json.dumps(report, indent=2, allow_nan=False)
        with args.output.open("x", encoding="utf-8") as f:
            f.write(payload+"\n")
        print(f"{report['status']}: {args.output}")
        return 0 if report["status"] == "passed" else 1
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        print(f"Benchmark setup failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
