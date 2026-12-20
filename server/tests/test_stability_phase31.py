"""Regression cases for data ownership and terminal/turn state transitions."""
import copy
import unittest
from unittest.mock import patch
from app import career_events as ce, region, training_formula as tf
from app.handlers import single_mode_team as sm, single_mode_events as se

class Stability31(unittest.TestCase):
    def setUp(self):
        self.own = {30001: {"exp": 7335, "limit_break_count": 1},
                    30002: {"exp": 0, "limit_break_count": 0}}
        self.loan = {"exp": 118185, "limit_break_count": 4}
        self.start = {"support_card_ids": [30001, 30002],
                      "friend_support_card_info": {"support_card_id": 30137, "viewer_id": 45}}

    def test_owned_and_loan_snapshots(self):
        with patch.object(sm, "_owned_support", return_value=self.own), patch.object(sm, "_lent_card", return_value=self.loan) as lender:
            deck = sm._career_support_array(42, self.start)
            self.assertEqual([(x["exp"], x["limit_break_count"]) for x in deck],
                             [(7335, 1), (0, 0), (118185, 4)])
            lender.assert_called_once_with(42, self.start["friend_support_card_info"], 30137)

    def test_without_friend(self):
        with patch.object(sm, "_owned_support", return_value=self.own), patch.object(sm, "_lent_card") as lender:
            deck = sm._career_support_array(42, {"support_card_ids": [30001,30002]})
            self.assertEqual(deck[0]["exp"], 7335)
            lender.assert_not_called()

    def test_training_effect_with_real_levels(self):
        with region.use_region("global"), patch.object(sm, "_owned_support", return_value=self.own), patch.object(sm, "_lent_card", return_value=self.loan):
            ci = {"support_card_array": sm._career_support_array(42,self.start)}
            levels = sm._deck_support_card_levels(ci)
            self.assertEqual(levels[30001], 20)
            self.assertEqual(levels[30137], 50)
            def gains(lv):
                return tf.calculate_training_gain(card_id=100101, in_facility_cards=[(30001,80)], command_id=101,
                    scenario_id=1, facility_level=1, motivation=3, current_stats={s:100 for s in tf.STAT_NAMES},
                    max_stats={s:1200 for s in tf.STAT_NAMES}, support_card_levels={30001:lv},
                    current_vital=80, max_vital=100)
            self.assertGreater(gains(levels[30001])["speed"], gains(1)["speed"])

    def legacy(self):
        return {sm.START_CHARA_STATE_KEY: copy.deepcopy(self.start),
                sm.STATE_KEY: {"data": {"chara_info": {"turn": 49, "state": 0, "playing_state": 1,
                "speed": 400, "skill_point": 50, "evaluation_info_array": [{"target_id":1,"evaluation":70}],
                "support_card_array": [{"position":i+1, "support_card_id":sid,"exp":0,"limit_break_count":0}
                    for i,sid in enumerate([30001,30002,30137])]},
                "home_info": {}}}}

    def test_legacy_repair_once_preserves_progress(self):
        st = self.legacy()
        with patch.object(sm, "_owned_support", return_value=self.own), patch.object(sm, "_lent_card", return_value=self.loan), patch.object(sm, "_refresh_command_info") as refresh:
            self.assertTrue(sm._repair_saved_deck(42, st))
            ci=st[sm.STATE_KEY]["data"]["chara_info"]
            self.assertEqual(ci["speed"],400)
            self.assertEqual(ci["skill_point"],50)
            self.assertEqual(ci["evaluation_info_array"][0]["evaluation"],70)
            self.assertEqual(ci["support_card_array"][2]["exp"],118185)
            refresh.assert_called_once()
            self.assertFalse(sm._repair_saved_deck(42,st))

    def test_repair_does_not_invent_missing_loan_or_mutate_race(self):
        st=self.legacy(); old=copy.deepcopy(st)
        with patch.object(sm,"_owned_support",return_value=self.own),patch.object(sm,"_lent_card",return_value={}):
            self.assertFalse(sm._repair_saved_deck(42,st))
            self.assertEqual(st,old)
            st[sm.RACE_CTX_KEY]={"turn":49}
            self.assertFalse(sm._repair_saved_deck(42,st))

    def test_goal_waiting_behind_turn_start_does_not_release_hold(self):
        st={sm.GOAL_EVENT_KEY:{"event_id":90,"play_timing":6}}
        data={"chara_info":{"turn":49,"start_time":1},"unchecked_event_array":[{"event_id":91,"play_timing":1}]}
        self.assertEqual(sm._turn_end_hold(data,st),48)
        self.assertEqual(sm._served_turn(st,data["chara_info"],48)[0],48)
        data["unchecked_event_array"]=[st.pop(sm.GOAL_EVENT_KEY)]
        self.assertEqual(sm._turn_end_hold(data,st),48)
        data["unchecked_event_array"]=[]
        self.assertEqual(sm._turn_end_hold(data,st),0)
        self.assertEqual(sm._served_turn(st,data["chara_info"],49)[0],49)
        with region.use_region("global"):
            _, route = sm._career_route(1,1052)
            goals = sm._route_all_goals(tuple(route))
            fan_goal = next(g for g in goals if g[2]==3 and g[4]==12000)
            next_goal = min(g[0] for g in goals if g[0]>fan_goal[0])
            self.assertEqual(fan_goal[0],48)
            self.assertEqual(next_goal - data["chara_info"]["turn"],1)

    def test_purge_both_queues_preserves_history(self):
        st={sm.GOAL_EVENT_KEY:{"event_id":17},sm.CAREER_CTX_QUEUE_KEY:[{}],
            ce.STATE_KEY:{"queue":[{}],"active":{},"fired":["once"],"salt":12}}
        response={"data":{"unchecked_event_array":[{}]}}
        sm._purge_queued_events(response,st)
        self.assertNotIn(sm.GOAL_EVENT_KEY,st)
        self.assertNotIn(sm.CAREER_CTX_QUEUE_KEY,st)
        self.assertEqual(ce.state(st)["queue"],[])
        self.assertIsNone(ce.state(st)["active"])
        self.assertEqual(ce.state(st)["fired"],["once"])
        self.assertEqual(ce.state(st)["salt"],12)
        self.assertFalse(ce.emit(st,ce.Event(event_id=91,story_id=99)))

    def test_failure_notification_cannot_be_replaced_by_success(self):
        response={"data":{"unchecked_event_array":[sm._career_fail_event()]}}
        ci={"state":2}
        sm._mark_goal_progress(response,ci,[],sort_id=1)
        self.assertEqual(response["data"]["unchecked_event_array"][0]["event_contents_info"]["show_clear"],2)

    def test_terminal_acknowledgement_ignores_stale_events_and_retries(self):
        ci={"state":2,"playing_state":5,"card_id":100101,"turn":49,"speed":400}
        career={"data":{"chara_info":ci,"home_info":{}}}
        ending=sm._career_fail_event()
        st={sm.STATE_KEY:career,sm.DISPLAY_EVENT_KEY:[ending],
            sm.GOAL_EVENT_KEY:{"story_id":9},se.EXTRA_EVENTS_KEY:[{"story_id":999}],
            ce.STATE_KEY:{"queue":[{}],"active":{},"fired":[]}}
        with patch.object(sm,"_load_ura_race_seed",side_effect=lambda *_:{"data":{}}),patch.object(sm.state_store,"save_state"):
            result=sm._resolve_failed_chain(42,st,career,{"event_id":777})
            self.assertEqual(result["data"]["unchecked_event_array"],[ending])
            result=sm._resolve_failed_chain(42,st,career,{"event_id":ending["event_id"]})
            self.assertEqual(result["data"]["unchecked_event_array"],[])
            result=sm._resolve_failed_chain(42,st,career,{"event_id":ending["event_id"]})
            self.assertEqual(result["data"]["unchecked_event_array"],[])
            self.assertEqual(ci["playing_state"],1)
            self.assertEqual(ci["speed"],400)
            self.assertNotIn(sm.GOAL_EVENT_KEY,st)
            self.assertFalse(ce.state(st)["queue"])

    def test_terminal_legacy_race_cannot_restart_on_load(self):
        ci={"state":2,"playing_state":4,"turn":49}
        data={"chara_info":dict(ci),"single_mode_load_common":{"chara_info":dict(ci)}}
        sm._resume_race_on_load("single_mode/load",data,{sm.RACE_CTX_KEY:{"turn":49,"race_start_info":{"foo":1}}})
        for row in (data["chara_info"],data["single_mode_load_common"]["chara_info"]):
            self.assertEqual(row["state"],2)
            self.assertEqual(row["playing_state"],1)

    def test_terminal_reaction_then_end_then_empty(self):
        ci={"state":2,"playing_state":1,"card_id":100101,"turn":49}
        career={"data":{"chara_info":ci,"home_info":{}}}
        ending=sm._career_fail_event()
        st={sm.STATE_KEY:career}
        response={"data":{"unchecked_event_array":[]}}
        sm._purge_queued_events(response,st)
        # Reuse the production reaction builder; if this master lacks the
        # story, use the same normalized story ID for the synthetic queue.
        sm._queue_fail_reaction(response,st,ci)
        if not response["data"]["unchecked_event_array"]:
            reaction=sm._scenario_event_entry(12345,501001601,6,[sm._ack_choice()])
            sm._queue_turn_event(response,st,reaction,fail_chain=True)
        reaction=response["data"]["unchecked_event_array"][0]
        sm._queue_turn_event(response,st,ending,fail_chain=True)
        sm._remember_display(st,response)
        with patch.object(sm,"_load_ura_race_seed",side_effect=lambda *_:{"data":{}}),patch.object(sm.state_store,"save_state"):
            r=sm._resolve_failed_chain(42,st,career,{"event_id":reaction["event_id"]})
            self.assertEqual(r["data"]["unchecked_event_array"],[ending])
            r=sm._resolve_failed_chain(42,st,career,{"event_id":ending["event_id"]})
            self.assertEqual(r["data"]["unchecked_event_array"],[])

if __name__ == "__main__":
    unittest.main()
