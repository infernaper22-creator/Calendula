#!/usr/bin/env python3
"""Offline comparison of two local simulation outputs, with identical inputs.

Each JSON file must contain {"input": {...}, "result": {...}}.
No database, native engine, network, or replay decoding is used.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def number(value, label):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{label}: expected finite number")
    return value


def inspect(sample):
    result = sample["result"]
    input_record = sample["input"]
    if not isinstance(input_record, dict) or not isinstance(result, dict):
        raise ValueError("input and result must be objects")
    canonical(input_record)
    rows = result["results"]
    n = len(rows)
    if not n:
        raise ValueError("empty results")
    ranks = [r["finishOrder"] for r in rows]
    if any(type(r) is not int for r in ranks) or sorted(ranks) not in (list(range(n)), list(range(1,n+1))):
        raise ValueError("finish orders must be a complete permutation")
    times = [number(r["finishTime"], "finishTime") for r in rows]
    frames = {}
    for frame in result["frames"]:
        t = number(frame["t"], "frame time")
        if frames and t <= next(reversed(frames)):
            raise ValueError("frame times must increase strictly")
        if len(frame["horses"]) != n:
            raise ValueError("frame runner count mismatch")
        # Optional observations may be absent in older exports. Missing is not zero.
        frames[t] = [tuple(number(h[k], k) if k in h or k in ("pos", "speed") else None
                           for k in ("pos", "speed", "hp", "lane")) for h in frame["horses"]]
        for h in frame["horses"]:
            if "block" in h and (type(h["block"]) is not int or not -1 <= h["block"] < n):
                raise ValueError("invalid block reference")
    if not frames:
        raise ValueError("empty frames")
    skills = Counter()
    for event in result["skillEvents"]:
        i = event["horseIndex"]
        if type(i) is not int or not 0 <= i < n:
            raise ValueError("invalid skill runner index")
        number(event["t"], "skill event time")
        if "duration" in event:
            duration = number(event["duration"], "event duration")
            if duration < 0 and duration != -1:
                raise ValueError("invalid event duration")
        if "targets" in event:
            targets = event["targets"]
            if (not isinstance(targets, list)
                    or any(type(j) is not int or not 0 <= j < n for j in targets)
                    or len(set(targets)) != len(targets)):
                raise ValueError("invalid skill target reference")
        # Preserve event contents rather than inferring activation rules.
        skills[canonical(event)] += 1
    for event in result.get("raceEvents", []):
        i = event["horseIndex"]
        if type(i) is not int or not 0 <= i < n:
            raise ValueError("invalid race event runner index")
        number(event["t"], "race event time")
    return result, ranks, times, frames, skills


def diagnostic_fields(result):
    """Missing diagnostics are unknown, not proof of no warnings."""
    if "engine_diagnostics" not in result:
        return None, None, None
    d = result["engine_diagnostics"]
    if not isinstance(d, dict):
        raise ValueError("engine diagnostics must be an object")
    labels = d.get("unsupported")
    if "unsupported" in d:
        if (not isinstance(labels, list) or any(not isinstance(x, str) or not x for x in labels)
                or len(set(labels)) != len(labels)):
            raise ValueError("unsupported diagnostic labels must be distinct nonempty strings")
    calls = d.get("rng_calls")
    if "rng_calls" in d and (type(calls) is not int or calls < 0):
        raise ValueError("rng_calls must be a nonnegative integer")
    canonical(d)
    return d, set(labels) if labels is not None else None, calls


def compare_diagnostics(a, b):
    da, la, ca = diagnostic_fields(a)
    db, lb, cb = diagnostic_fields(b)
    available = la is not None and lb is not None
    return {
        "engine_diagnostics_equal": canonical(da) == canonical(db) if da is not None and db is not None else None,
        "diagnostics_available": [da is not None, db is not None],
        "unsupported_comparable": available,
        "unsupported_added": sorted(lb-la) if available else None,
        "unsupported_removed": sorted(la-lb) if available else None,
        "rng_calls_delta": cb-ca if ca is not None and cb is not None else None,
    }


def compare(baseline, candidate):
    if canonical(baseline["input"]) != canonical(candidate["input"]):
        raise ValueError("local inputs differ")
    a, ar, at, af, ask = inspect(baseline)
    b, br, bt, bf, bsk = inspect(candidate)
    for field in ("seed", "course_set_id", "gate_assignment"):
        if field not in a or field not in b or a[field] != b[field]:
            raise ValueError(f"result {field} missing or differs")
    if len(ar) != len(br):
        raise ValueError("result runner counts differ")
    shared = af.keys() & bf.keys()
    deviations = [None] * 4
    samples = [0] * 4
    for t in shared:
        for x, y in zip(af[t], bf[t]):
            for k in range(4):
                if x[k] is None or y[k] is None:
                    continue
                delta = number(abs(x[k] - y[k]), "sample delta")
                samples[k] += 1
                deviations[k] = delta if deviations[k] is None else max(deviations[k], delta)
    return {
        "engines": [a.get("engine"), b.get("engine")],
        "runner_count": len(ar),
        "rank_changes": [{"runner": i, "before": x, "after": y}
                         for i, (x, y) in enumerate(zip(ar, br)) if x != y],
        "max_finish_time_delta": max(number(abs(x-y), "finish time delta") for x,y in zip(at,bt)),
        "shared_frame_times": len(shared),
        "baseline_only_frame_times": len(af.keys()-bf.keys()),
        "candidate_only_frame_times": len(bf.keys()-af.keys()),
        "max_position_delta_at_shared_times": deviations[0],
        "max_speed_delta_at_shared_times": deviations[1],
        "max_hp_delta_at_shared_times": deviations[2],
        "max_lane_delta_at_shared_times": deviations[3],
        "paired_samples": dict(zip(("position", "speed", "hp", "lane"), samples)),
        "telemetry_equal": all(canonical(a.get(k)) == canonical(b.get(k))
                               for k in ("frames", "results", "skillEvents", "raceEvents")),
        "skill_events_removed": sum((ask-bsk).values()),
        "skill_events_added": sum((bsk-ask).values()),
        **compare_diagnostics(a, b),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    try:
        samples = [json.loads(p.read_text(encoding="utf-8")) for p in (args.baseline, args.candidate)]
        print(json.dumps(compare(*samples), indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        parser.exit(2, f"Comparison failed: {exc}\n")


if __name__ == "__main__":
    main()
