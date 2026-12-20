#!/usr/bin/env python3
"""Audit diagnostic coverage in a successful local benchmark, without running a race."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

if __package__:
    from .race_benchmark import check_baseline, file_digest, ROOT
    from .compare_local_races import diagnostic_fields
else:
    from race_benchmark import check_baseline, file_digest, ROOT
    from compare_local_races import diagnostic_fields

# The annotations describe this exact source revision, not every future binary.
SOURCE_HASHES = {
    "simulator.rs": "e8c922b2e597cee9574a967cf01b569fbb42b52476a726e909194141a3d3b936",
    "compete.rs": "f2620fb365c67876afa664b6af6c8f5ff4e9f0e6fd9fab1a593fe1241b32fb1c",
    "pacemaker.rs": "15ea3c7ea52960d8c2e5a1386773fc8c51e0f9882551e5f59de95a6e71265b03",
}

STATIC = {
    "client:overtake_lane_search": ("partial_connected", "update_overtake / move_lane"),
    "client:post_goal_targets": ("partial_connected", "update_horse: finished branch"),
    "events:score": ("producer_not_found_in_native_source", "course_events / run; no native score producer located"),
    "results:defeat": ("partial_connected", "defeats called by run"),
    "server:CompeteFight": ("partial_connected", "compete_step / compete_effects"),
    "server:CompeteTop": ("partial_connected", "compete_step / compete_effects"),
    "server:ConservePower": ("partial_connected", "update_horse: conditional state update"),
    "server:PaseMaker": ("partial_connected", "initialize / tick / pacemaker::recalculate_with"),
    "skills:additional_activation": ("partial_connected", "skills_pass / take_additional_count"),
    "skills:event_target_flags": ("partial_connected", "skills_pass: existing mask producer"),
    "skills:random_reservations": ("partial_connected", "skills_pass / reserve_random"),
}


def source_status(root):
    base = root / "server" / "race_exact_rs" / "src"
    observed = {}
    for name in SOURCE_HASHES:
        path = base / name
        observed[name] = file_digest(path) if path.is_file() else None
    # The maintenance revision changes only generic modifier ownership and
    # candidate deduplication; the initialization labels and traced call paths
    # remain unchanged. Accept the exact audited follow-up source as well.
    maintenance = dict(SOURCE_HASHES)
    maintenance["simulator.rs"] = "a5cdbde030b34900fa605f5b58b5451b10802dca85048ad91476a4ebb4e53923"
    integrity = dict(maintenance)
    integrity["simulator.rs"] = "3cc2bf9a8f682bf2d6c725d69b1c64dcd40b3e3942e872841038e85638ecaae0"
    input_fix = dict(integrity)
    input_fix["simulator.rs"] = "9c9b6cc995c84c9c545f49dc6bf05ea8a50e5d6835a86de60f36bc4f2c6389c5"
    return {"matches_audited_source": observed in (SOURCE_HASHES, maintenance, integrity, input_fix),
            "observed_sha256": observed}


def audit(report, sources):
    # This first checks corpus/result integrity and does not touch the real engine.
    check_baseline(report, report["environment"])
    counts, race_events, defeats = Counter(), Counter(), Counter()
    missing = []
    targeted_events = 0
    frames = 0
    for case in report["cases"]:
        name = case["name"]
        result = report["runs"][name]["result"]
        _, labels, _ = diagnostic_fields(result)
        if labels is None:
            missing.append(name)
        else:
            counts.update(labels)
        race_events.update(e["type"] for e in result.get("raceEvents", []))
        defeats.update(r["defeat"] for r in result["results"] if "defeat" in r)
        targeted_events += sum(bool(e.get("targets")) for e in result["skillEvents"])
        frames += len(result["frames"])
    n = len(report["cases"])
    rows = []
    for label in sorted(set(counts) | set(STATIC)):
        known = label in STATIC and sources["matches_audited_source"]
        state, anchor = STATIC[label] if known else ("unclassified", None)
        # This audit traces the Global path. The static initializer is common
        # but presence/behavior of a JP branch is not established by Global evidence.
        if known and report["environment"]["region"] != "global":
            state, anchor = "unclassified_region", None
        rows.append({"label": label, "cases_reporting": counts[label],
                     "initialization_warning_in_audited_source": True if known else None,
                     "implementation_status": state, "source_anchor": anchor})
    return {
        "region": report["environment"]["region"],
        "executable_sha256": report["environment"]["executable_sha256"],
        "corpus_sha256": report["corpus_sha256"],
        "source": sources,
        "case_count": n,
        "attempt_count": sum(len(v["attempts"]) for v in report["runs"].values()),
        "frames_in_first_results": frames,
        "cases_without_unsupported_field": missing,
        "labels": rows,
        "local_observations": {"race_events_by_type": dict(race_events), "defeat_values": dict(defeats),
                               "skill_events_with_targets": targeted_events},
        "scope": "Source annotations are not proof of binary provenance or complete implementation; "
                 "counts concern first retained results, not all repeats. Missing is unknown.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        print(json.dumps(audit(report, source_status(ROOT)), indent=2, allow_nan=False))
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        parser.exit(2, f"Diagnostic audit failed: {exc}\n")


if __name__ == "__main__":
    main()
