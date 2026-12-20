"""Regression tests for the V3 event-chain guard; no player DB or native races."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.handlers import independent_training_controller as ctl


def event(eid=6000, story=501013801, owner=1013, support=0, timing=13):
    return {"event_id": eid, "story_id": story, "chara_id": owner,
            "play_timing": timing, "event_contents_info": {
                "support_card_id": support, "choice_array": []}}


def response(*events, code=1):
    return {"response_code": code, "data": {"unchecked_event_array": list(events)}}


class EventChainTests(unittest.TestCase):
    def setUp(self):
        self.ci = {"turn": 24, "playing_state": 1, "card_id": 101301}
        self.career = patch.object(ctl, "_career", side_effect=lambda *args: ({}, {}, self.ci))
        self.career.start()
        self.addCleanup(self.career.stop)
        # No import or call of live handler: check the controller's request sequence.
        self.handler = patch.dict(ctl.__dict__, {"smt": SimpleNamespace(handle_ura_check_event=object())})
        self.handler.start()
        self.addCleanup(self.handler.stop)

    def test_sequential_outings_share_6000(self):
        with patch.object(ctl, "_invoke", side_effect=[response(event(story=501013802)),
                                                      response()]) as invoke:
            result = ctl._drain_events("test", response(event()), 23)
            self.assertEqual(result, response())
            self.assertEqual(invoke.call_count, 2)
            self.assertEqual([x.args[3]["event_id"] for x in invoke.call_args_list], [6000, 6000])
            self.assertEqual([x.args[3]["current_turn"] for x in invoke.call_args_list], [24, 24])

    def test_support_card_shared_story_different_owner(self):
        a = event(eid=10002, story=400000001, support=30001)
        b = event(eid=10002, story=400000001, support=30002)
        with patch.object(ctl, "_invoke", side_effect=[response(b), response()]) as invoke:
            ctl._drain_events("test", response(a), 24)
            self.assertEqual(invoke.call_count, 2)

    def test_actual_stall_even_if_presentation_changes(self):
        a = event(timing=13)
        b = event(timing=1)
        with patch.object(ctl, "_invoke", return_value=response(b)) as invoke:
            with self.assertRaisesRegex(ctl.IndependentTrainingError, r"story_id=501013801.*turn=24"):
                ctl._drain_events("test", response(a), 23)
            self.assertEqual(invoke.call_count, 1)

    def test_cycle_a_b_a(self):
        a = event()
        b = event(story=501013802)
        with patch.object(ctl, "_invoke", side_effect=[response(b), response(a)]) as invoke:
            with self.assertRaisesRegex(ctl.IndependentTrainingError, "Event chain stalled"):
                ctl._drain_events("test", response(a), 24)
            self.assertEqual(invoke.call_count, 2)

    def test_refused_event(self):
        with patch.object(ctl, "_invoke", return_value=response(code=205)):
            with self.assertRaisesRegex(ctl.IndependentTrainingError, "check_event refused"):
                ctl._drain_events("test", response(event()), 24)

    def test_missing_event_id(self):
        with patch.object(ctl, "_invoke") as invoke:
            with self.assertRaisesRegex(ctl.IndependentTrainingError, "stalled on event 0"):
                ctl._drain_events("test", response(event(eid=0)), 24)
            invoke.assert_not_called()

    def test_maximum_chain_still_bounded(self):
        responses = [response(event(story=501013802+i)) for i in range(ctl._MAX_EVENT_CHAIN)]
        with patch.object(ctl, "_invoke", side_effect=responses) as invoke:
            with self.assertRaisesRegex(ctl.IndependentTrainingError, "safety limit"):
                ctl._drain_events("test", response(event()), 24)
            self.assertEqual(invoke.call_count, ctl._MAX_EVENT_CHAIN)


if __name__ == "__main__":
    unittest.main(verbosity=2)
