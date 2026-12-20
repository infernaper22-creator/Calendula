"""Regression tooling tests; no native binary or user state required."""
import copy
import unittest
from unittest.mock import patch

from tools import race_benchmark as bench
from tools.compare_local_races import compare
from app import master_data as md, region
from app.simulation import race_exact_engine as exact
from test_fidelity_phase4_final import adapt, snapshot


def fixture_case(seed=42):
    return {"name": f"case-{seed}", "input": {"seed": seed, "region": "global",
            "course_set": 17, "horses": [{}, {}]}, "gates": [2, 1], "order": [1, 0]}


def fixture_result(case):
    r = adapt(snapshot())
    r.pop("race_scenario")
    r["seed"] = case["input"]["seed"]
    frame = copy.deepcopy(r["frames"][0])
    frame["t"] = 0.5
    frame["horses"][0]["pos"] += 1
    frame["horses"][0]["speed"] += 1
    frame["horses"][0]["hp"] -= 1
    r["frames"].append(frame)
    return r


INFO = {"region": "global", "master_sha256": "master", "assets_sha256": "assets",
        "executable_sha256": "engine"}


class BenchmarkTests(unittest.TestCase):
    def test_select_representative_courses(self):
        rows = [{"distance": d, "id": i} for i,d in enumerate([8, 3, 5, 5, 10], 1)]
        self.assertEqual(bench.choose_courses(rows), [2, 1, 5])

    def test_real_master_corpus_is_repeatable(self):
        first = bench.build_cases(md, exact)
        second = bench.build_cases(md, exact)
        self.assertEqual(first, second)
        self.assertTrue(first)
        self.assertEqual(len(first), 12)
        bench.check_cases(first, region.CURRENT_REGION.get())
        self.assertEqual({len(c["input"]["horses"]) for c in first}, {4})
        self.assertEqual({c["input"]["seed"] for c in first}, set(bench.SEEDS))
        self.assertTrue(any(c["input"]["horses"][0]["skill_array"] for c in first))

    def test_expanded_corpus_preserves_default_and_validates_sizes(self):
        default = bench.build_cases(md, exact)
        expanded = bench.build_cases(md, exact, runner_counts=[1, 4, 9, 18], mixed=True)
        self.assertEqual(len(expanded), 72)
        bench.check_cases(expanded, region.CURRENT_REGION.get())
        self.assertEqual({len(c["input"]["horses"]) for c in expanded}, {1,4,9,18})
        matched = [c for c in expanded if c["name"] in {x["name"] for x in default}]
        self.assertEqual(matched, default)
        mixed = next(c for c in expanded if len(c["input"]["horses"]) == 18 and c["name"].endswith("-mixed"))
        self.assertTrue(any(h["skill_array"] for h in mixed["input"]["horses"]))
        self.assertTrue(any(not h["skill_array"] for h in mixed["input"]["horses"]))
        for sizes in ([], [0], [19], [4,4], [True]):
            with self.assertRaises(ValueError):
                bench.build_cases(md, exact, runner_counts=sizes)

    def test_permutation_and_region_preflight(self):
        c = fixture_case()
        with self.assertRaisesRegex(ValueError, "region"):
            bench.check_cases([c], "jp")
        c["order"] = [0, 1]
        with self.assertRaisesRegex(ValueError, "mapping"):
            bench.check_cases([c], "global")

    def test_adapter_path_keeps_correct_runner_order(self):
        c = fixture_case()
        snap = snapshot()
        with patch.object(exact, "run_input", return_value=snap) as run, \
                patch.object(exact,"encode_snapshot",return_value="opaque"), \
                patch.object(exact,"_is_unique",return_value=False):
            r = bench.execute_case(c, exact)
        run.assert_called_once_with(c["input"])
        self.assertEqual([x["finishOrder"] for x in r["results"]], [1, 0])
        self.assertNotIn("race_scenario",r)

    def test_identical_repeated_runs_interleaved(self):
        cases = [fixture_case(), fixture_case(43)]
        order = []
        def execute(c):
            order.append(c["name"])
            return fixture_result(c)
        r = bench.run_benchmark(cases, execute, 2, INFO)
        self.assertEqual(order, [c["name"] for c in cases]*2)
        self.assertEqual(r["status"], "passed")
        summary = r["runs"][cases[0]["name"]]["summary"]
        self.assertEqual(summary["sampled_acceleration_range"], [0, 2])
        self.assertEqual(summary["skill_event_count"], 2)

    def test_changed_hp_is_failure_and_detected_in_metrics(self):
        c = fixture_case()
        results = [fixture_result(c), fixture_result(c)]
        results[1]["frames"][0]["horses"][0]["hp"] += 7
        r = bench.run_benchmark([c], lambda _:results.pop(0), 2, INFO)
        self.assertEqual(r["status"], "differences_or_errors")
        diff = r["runs"][c["name"]]["comparisons"][0]
        self.assertEqual(diff["max_hp_delta_at_shared_times"], 7)
        self.assertFalse(diff["telemetry_equal"])

    def test_failed_attempt_not_erased_by_later_success(self):
        c = fixture_case()
        attempts = 0
        def execute(c):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("native error")
            return fixture_result(c)
        r = bench.run_benchmark([c], execute, 2, INFO)
        self.assertEqual(r["status"], "differences_or_errors")
        self.assertEqual([a["status"] for a in r["runs"][c["name"]]["attempts"]], ["error", "ok"])

    def test_baseline_requires_same_context_and_integrity(self):
        c = fixture_case()
        base = bench.run_benchmark([c], fixture_result, 2, INFO)
        bench.check_baseline(base, dict(INFO, executable_sha256="changed"))
        with self.assertRaisesRegex(ValueError, "assets"):
            bench.check_baseline(base, dict(INFO, assets_sha256="changed"))
        damaged = copy.deepcopy(base)
        damaged["runs"][c["name"]]["result"]["frames"][0]["t"] = -100
        with self.assertRaisesRegex(ValueError, "damaged"):
            bench.check_baseline(damaged, INFO)
        damaged = copy.deepcopy(base)
        damaged["cases"][0]["input"]["seed"] = 999
        with self.assertRaisesRegex(ValueError, "corpus"):
            bench.check_baseline(damaged, INFO)

    def test_baseline_detects_otherwise_repeatable_revision(self):
        c = fixture_case()
        base = bench.run_benchmark([c], fixture_result, 2, INFO)
        def new(c):
            r = fixture_result(c)
            r["frames"][0]["horses"][0]["lane"] += 0.5
            return r
        candidate = bench.run_benchmark([c], new, 2, INFO, baseline=base)
        self.assertEqual(candidate["status"], "differences_or_errors")
        record = candidate["runs"][c["name"]]
        self.assertEqual([a["status"] for a in record["attempts"]], ["ok", "ok"])
        self.assertEqual(record["baseline_comparison"]["max_lane_delta_at_shared_times"], 0.5)


class ComparatorTests(unittest.TestCase):
    def test_missing_optional_samples_not_equality(self):
        c = fixture_case()
        a, b = fixture_result(c), fixture_result(c)
        for f in b["frames"]:
            for h in f["horses"]:
                h.pop("hp")
        diff = compare({"input":c,"result":a},{"input":c,"result":b})
        self.assertIsNone(diff["max_hp_delta_at_shared_times"])
        self.assertEqual(diff["paired_samples"]["hp"], 0)
        self.assertFalse(diff["telemetry_equal"])

    def test_skill_reference_duration_and_rank_validation(self):
        c = fixture_case()
        for field in ("rank", "target", "duration", "race_event"):
            r = fixture_result(c)
            if field == "rank":
                r["results"][0]["finishOrder"] = 42
            elif field == "target":
                r["skillEvents"][0]["targets"] = [-1]
            elif field == "duration":
                r["skillEvents"][0]["duration"] = -3
            else:
                r["raceEvents"][0]["horseIndex"] = 2
            with self.subTest(field=field), self.assertRaises(ValueError):
                bench.measure(c, r)
