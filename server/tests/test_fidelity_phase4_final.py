"""Local result association and offline regression diagnostics."""
import copy
import unittest
from unittest.mock import patch

from app.simulation import race_exact_engine as exact
from tools.compare_local_races import compare


def snapshot():
    return {
        "frames": [{"t": 0.0, "horses": [
            {"distance": 1.0, "speed": 100, "lane": 0, "hp": 1, "tempt": 0, "block": 1},
            {"distance": 2.0, "speed": 200, "lane": 0, "hp": 2, "tempt": 0, "block": -1}]}],
        "results": [dict(order=i, time=10+i, raw_time=10+i, diff=0, delay=0,
                         guts_order=i, wiz_order=i, last_spurt=2, style=1, defeat=0) for i in range(2)],
        "events": [{"type": 3, "t": 1.0, "params": [0, 123, 10000, 0, 2, 0]},
                   {"type": 4, "t": 2.0, "params": [1]}],
        "rushing_events": [{"horse": 0, "t": 3.0, "duration": 1.0}],
        "distance_diff_max": 1.0, "diagnostics": {},
    }


def adapt(s, order=(1, 0)):
    with patch.object(exact, "encode_snapshot", return_value="opaque"), patch.object(exact, "_is_unique", return_value=False):
        return exact.adapt_result(s, 42, 17, [2, 1], order, [{}, {}])


class LocalAssociation(unittest.TestCase):
    def test_permutation_maps_all_local_observations(self):
        r = adapt(snapshot())
        self.assertEqual([x["finishOrder"] for x in r["results"]], [1, 0])
        self.assertEqual([x["pos"] for x in r["frames"][0]["horses"]], [2, 1])
        self.assertEqual([x["block"] for x in r["frames"][0]["horses"]], [-1, 0])
        self.assertEqual(r["skillEvents"][0]["horseIndex"], 1)
        self.assertEqual(r["skillEvents"][0]["targets"], [0])
        self.assertEqual(r["raceEvents"][0]["horseIndex"], 0)
        self.assertEqual(r["skillEvents"][1]["horseIndex"], 1)
        self.assertEqual(r["race_scenario"], "opaque")

    def test_invalid_permutation(self):
        for order in [(0, 0), (-1, 0), (0, 2), (False, 1), (0,)]:
            with self.subTest(order=order), self.assertRaisesRegex(ValueError, "permutation"):
                adapt(snapshot(), order)

    def test_bad_runner_references_are_not_attributed_to_another_runner(self):
        for index in (-1, 2, True, 0.5):
            for event in ("skill", "normal", "rushing"):
                s = snapshot()
                if event == "rushing":
                    s["rushing_events"][0]["horse"] = index
                else:
                    s["events"][int(event == "normal")]["params"][0] = index
                with self.subTest(index=index,event=event), self.assertRaisesRegex(ValueError, "runner reference"):
                    adapt(s)

    def test_invalid_nonnegative_block_reference(self):
        s = snapshot()
        s["frames"][0]["horses"][0]["block"] = 2
        with self.assertRaisesRegex(ValueError, "runner reference"):
            adapt(s)


class LocalComparison(unittest.TestCase):
    def setUp(self):
        self.a = {"input": {"seed": 42}, "result": adapt(snapshot())}
        self.b = copy.deepcopy(self.a)

    def test_equal_then_changed(self):
        same = compare(self.a, self.b)
        self.assertEqual(same["max_position_delta_at_shared_times"], 0)
        self.assertEqual(same["rank_changes"], [])
        r = self.b["result"]
        r["frames"][0]["horses"][0]["pos"] += 5
        r["results"][0]["finishTime"] += 1.5
        r["skillEvents"].pop()
        r["results"][0]["finishOrder"], r["results"][1]["finishOrder"] = 0, 1
        changed = compare(self.a, self.b)
        self.assertEqual(changed["max_position_delta_at_shared_times"], 5)
        self.assertEqual(changed["max_finish_time_delta"], 1.5)
        self.assertEqual(changed["skill_events_removed"], 1)
        self.assertEqual(len(changed["rank_changes"]), 2)

    def test_no_shared_frames_not_zero_error(self):
        self.b["result"]["frames"][0]["t"] = 0.25
        r = compare(self.a, self.b)
        self.assertIsNone(r["max_position_delta_at_shared_times"])
        self.assertEqual(r["shared_frame_times"], 0)

    def test_reject_incomparable_and_invalid_data(self):
        self.b["input"]["seed"] = 43
        with self.assertRaisesRegex(ValueError, "inputs differ"):
            compare(self.a, self.b)
        self.b = copy.deepcopy(self.a)
        self.b["result"]["frames"][0]["horses"][0]["pos"] = float("nan")
        with self.assertRaisesRegex(ValueError, "finite"):
            compare(self.a, self.b)
        self.b = copy.deepcopy(self.a)
        self.b["result"]["frames"].append(copy.deepcopy(self.b["result"]["frames"][0]))
        with self.assertRaisesRegex(ValueError, "increase"):
            compare(self.a, self.b)
