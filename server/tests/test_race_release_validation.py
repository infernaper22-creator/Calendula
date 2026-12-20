import copy
import unittest
from tools import validate_race_release as release
from tools import race_benchmark as bench
from test_fidelity_phase4_benchmark import fixture_case, fixture_result, INFO

class ReleaseValidationTests(unittest.TestCase):
    def test_exact_subset_requires_matching_inputs_and_hashes(self):
        cases=[fixture_case(),fixture_case(43)]
        large=bench.run_benchmark(cases,fixture_result,2,INFO)
        small=bench.run_benchmark(cases[:1],fixture_result,2,INFO)
        self.assertTrue(release.covers(large,small))
        different=copy.deepcopy(small)
        different["cases"][0]["input"]["seed"]+=1
        self.assertFalse(release.covers(large,different))
        different=copy.deepcopy(small)
        different["runs"][cases[0]["name"]]["result_sha256"]="wrong"
        self.assertFalse(release.covers(large,different))
        different=copy.deepcopy(small)
        different["environment"]["executable_sha256"]="wrong"
        self.assertFalse(release.covers(large,different))

    def test_summary_retains_differences_and_failure(self):
        case=fixture_case()
        base=bench.run_benchmark([case],fixture_result,2,INFO)
        candidate=bench.run_benchmark([case],fixture_result,2,INFO,baseline=base)
        self.assertEqual(release.compact(candidate)["changed_or_missing"],[])
        candidate["runs"][case["name"]]["baseline_equal"]=False
        candidate["runs"][case["name"]]["attempts"][1]["status"]="error"
        s=release.compact(candidate)
        self.assertEqual(s["changed_or_missing"],[case["name"]])
        self.assertEqual(s["attempts"],{"ok":1,"error":1})
