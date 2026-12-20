"""Regression tests for local target attribution and diagnostic reporting."""
import copy
import unittest
from unittest.mock import patch

from app.simulation import race_exact_engine as exact
from tools import audit_race_diagnostics as audit
from tools import race_benchmark as bench
from tools.compare_local_races import compare_diagnostics, diagnostic_fields
from test_fidelity_phase4_final import snapshot
from test_fidelity_phase4_benchmark import fixture_case, fixture_result, INFO


def decode_targets(n, mask):
    s = snapshot()
    s["frames"][0]["horses"] = [dict(s["frames"][0]["horses"][0], block=-1) for _ in range(n)]
    s["results"] = [dict(s["results"][0], order=i) for i in range(n)]
    s["events"] = [{"type":3, "t":1., "params":[0,123,10000,0,mask,0]}]
    s["rushing_events"] = []
    order = list(reversed(range(n)))
    with patch.object(exact, "encode_snapshot", return_value="opaque"), patch.object(exact,"_is_unique",return_value=False):
        result = exact.adapt_result(s, 42, 17, list(reversed(range(1,n+1))), order, [{}]*n)
    return result["skillEvents"][0]["targets"]


class TargetMaskTests(unittest.TestCase):
    def test_signed_high_bit_does_not_alias_later_runners(self):
        # A signed integer carrying only bit 31 previously selected 31, 32, 33...
        self.assertEqual(decode_targets(34, -(1<<31)), [2])

    def test_all_bits_set_respects_native_width(self):
        self.assertEqual(decode_targets(35, -1), list(range(34,2,-1)))

    def test_existing_small_roster_unchanged(self):
        self.assertEqual(decode_targets(4, 0b0101), [3,1])
        self.assertEqual(decode_targets(4, 0), [])
        self.assertEqual(decode_targets(4, -1), [3,2,1,0])


class DiagnosticTests(unittest.TestCase):
    def test_change_in_diagnostics_is_not_physics_difference(self):
        a = {"engine_diagnostics":{"unsupported":["static","old"],"rng_calls":5}}
        b = {"engine_diagnostics":{"unsupported":["static","new"],"rng_calls":7}}
        r = compare_diagnostics(a,b)
        self.assertEqual(r["unsupported_removed"], ["old"])
        self.assertEqual(r["unsupported_added"], ["new"])
        self.assertEqual(r["rng_calls_delta"], 2)
        self.assertFalse(r["engine_diagnostics_equal"])

    def test_missing_diagnostic_field_not_empty_set(self):
        r = compare_diagnostics({}, {"engine_diagnostics":{"unsupported":[]}})
        self.assertIsNone(r["unsupported_removed"])
        self.assertIsNone(r["engine_diagnostics_equal"])
        self.assertFalse(r["unsupported_comparable"])
        self.assertTrue(compare_diagnostics({"engine_diagnostics":{"unsupported":[]}},
                                            {"engine_diagnostics":{"unsupported":[]}})["unsupported_comparable"])

    def test_malformed_diagnostic_fields(self):
        for d in ([], {"unsupported":[1]}, {"unsupported":["x","x"]},
                  {"unsupported":None}, {"rng_calls":-1}, {"rng_calls":True}):
            with self.subTest(d=d), self.assertRaises(ValueError):
                diagnostic_fields({"engine_diagnostics":d})

    def test_audit_preserves_static_and_unknown_labels(self):
        c = fixture_case()
        def execute(c):
            r = fixture_result(c)
            r["engine_diagnostics"] = {"unsupported":["server:CompeteFight","future:unknown"],"rng_calls":5}
            return r
        report = bench.run_benchmark([c], execute, 2, INFO)
        result = audit.audit(report, {"matches_audited_source":True})
        rows = {r["label"]:r for r in result["labels"]}
        self.assertEqual(rows["server:CompeteFight"]["cases_reporting"], 1)
        self.assertEqual(rows["server:CompeteFight"]["implementation_status"], "partial_connected")
        self.assertEqual(rows["future:unknown"]["implementation_status"], "unclassified")
        self.assertEqual(rows["events:score"]["cases_reporting"], 0)
        changed = audit.audit(report, {"matches_audited_source":False})
        self.assertTrue(all(r["implementation_status"]=="unclassified" for r in changed["labels"]))

    def test_audit_does_not_treat_missing_as_support(self):
        c = fixture_case()
        report = bench.run_benchmark([c], fixture_result, 2, INFO)
        r = audit.audit(report, {"matches_audited_source":True})
        self.assertEqual(r["cases_without_unsupported_field"], [c["name"]])
        self.assertEqual(r["case_count"], 1)

    def test_audit_rejects_modified_baseline(self):
        c = fixture_case()
        report = bench.run_benchmark([c], fixture_result, 2, INFO)
        report["runs"][c["name"]]["result"]["seed"] = 99
        with self.assertRaisesRegex(ValueError, "damaged"):
            audit.audit(report, {"matches_audited_source":True})
