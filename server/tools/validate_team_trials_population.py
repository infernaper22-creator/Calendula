"""Run from server: python tools/validate_team_trials_population.py"""
from pathlib import Path
import copy
from datetime import datetime, timezone
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("MASTER_MDB_PATH", str(Path(__file__).resolve().parents[2] / "master.mdb"))
from app import trials_population as pop
from app.handlers import team_stadium as ts

TERM = 20261214
VID = 123456
def good(resp):
    return resp["data_headers"]["result_code"] == 1

class PopulationTests(unittest.TestCase):
    def test_population_names(self):
        for region in ("global", "jp"):
            names = [pop.name(i, region) for i in range(pop.BASE, pop.BASE + pop.TOTAL)]
            self.assertEqual(len(set(names)), pop.TOTAL)
            self.assertLessEqual(max(map(len, names)), 16)
        self.assertNotEqual(pop.name(pop.BASE, "global"), pop.name(pop.BASE, "jp"))

    def test_monotonic_and_persisted(self):
        for region in ("global", "jp"):
            with tempfile.TemporaryDirectory() as d:
                profile = pop.term_profile(d, region, TERM)
                self.assertEqual(profile, pop.term_profile(d, region, TERM, 2.0))
                earlier = {e["viewer_id"]: e["best_point"] for e in pop.entries(region, TERM, profile, range(1,7), .4)}
                later = {e["viewer_id"]: e["best_point"] for e in pop.entries(region, TERM, profile, range(1,7), .9)}
                final = {e["viewer_id"]: e["best_point"] for e in pop.entries(region, TERM, profile, range(1,7), 1)}
                self.assertEqual(len(final), 10000)
                self.assertTrue(all(later[i] >= v for i,v in earlier.items()))
                self.assertTrue(all(final[i] >= v for i,v in later.items()))
                self.assertEqual(final, {e["viewer_id"]:e["best_point"] for e in pop.entries(region, TERM, profile, range(1,7), 1)})
                self.assertNotEqual(pop.entries(region, TERM+7, profile, (6,), 1),pop.entries(region, TERM, profile, (6,), 1))

    def test_reference_calibration(self):
        with tempfile.TemporaryDirectory() as d:
            profile = pop.term_profile(d,"global",TERM,reference=(650000,950000,.30,.40))
            self.assertAlmostEqual(pop._curve(profile[4],.30),650000,delta=1)
            self.assertAlmostEqual(pop._curve(profile[5],.40),950000,delta=1)
            self.assertEqual(profile,pop.term_profile(d,"global",TERM,reference=(800000,1300000,.30,.40)))
            self.assertGreater(pop._curve(profile[4],.30),pop._curve(profile[3],.60))
            self.assertGreater(pop._curve(profile[5],.40),pop._curve(profile[4],.30))
            with self.assertRaises(ValueError):
                pop.calibrated_profile(profile,950000,650000)


class ScheduleTests(unittest.TestCase):
    def test_standard_timezones_without_zone_database(self):
        stamp = 1797638400
        with patch("zoneinfo.ZoneInfo", side_effect=AssertionError("zone database unavailable")), patch.object(ts.patch,"_servertime",return_value=stamp):
            for region, offset in (("global",0),("jp",9)):
                with patch.object(ts.region,"PROCESS_REGION",region), patch.object(ts.config,"get",side_effect=lambda key,default=None:default):
                    now = ts._schedule_now()
                    self.assertEqual(now.utcoffset().total_seconds(),offset*3600)
                    self.assertEqual(now.timestamp(),stamp)


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = datetime(2026,12,20,23,59,tzinfo=timezone.utc)
        self.team = [{"distance_type": d,"member_id":1,"trained_chara_id":d,"running_style":1} for d in range(1,6)]
        self.state = {ts.TEAM_STADIUM_STATE_KEY: {"team_data_array":self.team,"team_class":1,"best_team_class":1,
                      "best_point":20000,"term_id":TERM,"consecutive_win_count":5,"current_match":None},
                      "load_index":{"data":{"user_info":{"name":"RealUser","honor_id":100101}}}}
        self.saves = []
        def save(viewer,state):
            self.assertEqual(viewer, VID)
            self.state = copy.deepcopy(state)
            self.saves.append(viewer)
        self.mockers = [
            patch.object(ts, "_schedule_now", side_effect=lambda:self.now),
            patch.object(ts.region, "data_dir", return_value=Path(self.temp.name)),
            patch.object(ts.state_store, "get_state", side_effect=lambda v: copy.deepcopy(self.state) if int(v)==VID else None),
            patch.object(ts.state_store, "save_state", side_effect=save),
            patch.object(ts.state_store, "all_states_for_key", side_effect=lambda k, *args: {str(VID):copy.deepcopy(self.state[k])} if k in self.state else {}),
            patch.object(ts, "_grant_rank_rewards", return_value=[]),
            patch.object(ts, "_roster_by_id", return_value={}),
            patch.object(ts, "_team_evaluation_point", return_value=2000),
            patch.object(ts.config, "get", side_effect=lambda k,default=None: default),
        ]
        for m in self.mockers:
            m.start()
            self.addCleanup(m.stop)

    def test_consultation_and_explicit_selection(self):
        response = ts.handle_opponent_list({"viewer_id":VID})
        self.assertTrue(good(response))
        offers=response["data"]["opponent_info_array"]
        self.assertEqual(len(offers),3)
        self.assertEqual(len({o["user_info"]["name"] for o in offers}),3)
        ids = ts._available_honors("2026-12-20")
        self.assertTrue(all(o["user_info"]["honor_id"] in ids for o in offers))
        st=self.state[ts.TEAM_STADIUM_STATE_KEY]
        self.assertIsNone(st["current_match"])
        self.assertEqual(st["consecutive_win_count"],5)
        self.assertEqual(ts.handle_index({"viewer_id":VID})["data"]["race_status"],0)
        self.assertFalse(good(ts.handle_decide_frame_order({"viewer_id":VID})))
        self.assertFalse(good(ts.handle_start({"viewer_id":VID})))
        self.assertFalse(good(ts.handle_decide_frame_order({"viewer_id":VID,"opponent_viewer_id":999})))
        before=len(self.saves)
        detail=ts.handle_user_detail({"viewer_id":VID,"target_viewer_id":offers[0]["opponent_viewer_id"]})
        self.assertTrue(good(detail))
        self.assertEqual(len(self.saves),before)
        chosen=ts.handle_decide_frame_order({"viewer_id":VID,"opponent_strength":2})
        self.assertTrue(good(chosen))
        self.assertEqual(chosen["data"]["opponent_info_copy"]["opponent_viewer_id"],offers[1]["opponent_viewer_id"])
        self.assertEqual(chosen,ts.handle_decide_frame_order({"viewer_id":VID,"opponent_strength":2}))
        self.assertFalse(good(ts.handle_decide_frame_order({"viewer_id":VID,"opponent_strength":1})))
        self.assertEqual(ts.handle_index({"viewer_id":VID})["data"]["race_status"],0)
        self.assertIsNone(self.state[ts.TEAM_STADIUM_STATE_KEY]["current_match"])
        self.assertFalse(good(ts.handle_start({"viewer_id":VID})))

    def test_legacy_unselected_migration(self):
        self.state[ts.TEAM_STADIUM_STATE_KEY]["current_match"]={"chosen":None,"rounds":[],"term_id":TERM}
        self.assertEqual(ts.handle_index({"viewer_id":VID})["data"]["race_status"],0)
        self.assertIsNone(self.state[ts.TEAM_STADIUM_STATE_KEY]["current_match"])

    def test_active_match_resume(self):
        self.state[ts.TEAM_STADIUM_STATE_KEY]["current_match"]={"chosen":{"key":"1"},"rounds":[{}]}
        self.assertEqual(ts.handle_index({"viewer_id":VID})["data"]["race_status"],2)

    def test_captured_zero_resume(self):
        zero = {"viewer_id":VID,"opponent_info":{"strength":0,"opponent_viewer_id":0,
                "evaluation_point":0,"user_info":None,"team_data_array":None,
                "trained_chara_array":None,"winning_reward_guarantee_status":0}}
        st=self.state[ts.TEAM_STADIUM_STATE_KEY]
        st["current_match"]={"chosen":{"key":"1"},"frame_orders":[{}],
                              "selection_response":{"frame_order_info_array":[{}]},
                              "rounds":[],"term_id":TERM}
        self.assertEqual(ts.handle_index({"viewer_id":VID})["data"]["race_status"],0)
        self.assertFalse(good(ts.handle_decide_frame_order(zero)))
        self.assertIsNone(self.state[ts.TEAM_STADIUM_STATE_KEY]["current_match"])
        # Once the start is committed, zero is the client's resume marker.
        st=self.state[ts.TEAM_STADIUM_STATE_KEY]
        st["current_match"]={"chosen":{"key":"1"},"rounds":[{}],
                              "selection_response":{"frame_order_info_array":[{}]},
                              "start_response":{"last_checked_round":0},"term_id":TERM}
        self.assertEqual(ts.handle_index({"viewer_id":VID})["data"]["race_status"],2)
        self.assertTrue(good(ts.handle_decide_frame_order(zero)))
        self.assertEqual(ts.handle_decide_frame_order(zero)["data"],{"frame_order_info_array":[{}]})

    def test_borders_and_rank(self):
        self.now=datetime(2026,12,21,10,0,tzinfo=timezone.utc)
        st=self.state[ts.TEAM_STADIUM_STATE_KEY]
        st.update(team_class=6,best_point=1080000)
        board=ts._leaderboard(VID,st)
        self.assertEqual(len(board),2501)
        self.assertEqual(board,sorted(board,key=lambda e:(-e["best_point"],e["viewer_id"])))
        border=ts._border_line(VID,st)
        self.assertEqual(border["promotion_rank"],0)
        self.assertAlmostEqual(border["keep_point"],1071147,delta=2500)
        self.assertLessEqual(ts._ranking_entry(VID,st)["rank"],border["keep_rank"])
        response=ts.handle_ranking({"viewer_id":VID,"ranking_type":1})["data"]
        self.assertLessEqual(len(response["ranking_array"]),101)
        self.assertIn(VID,[e["viewer_id"] for e in response["ranking_array"]])
        self.assertEqual(len(response["ranking_array"]),len(response["summary_user_info_array"]))

    def test_week_settlement(self):
        self.now=datetime(2026,12,21,15,1,tzinfo=timezone.utc)
        st=self.state[ts.TEAM_STADIUM_STATE_KEY]
        st.update(team_class=5,best_team_class=5,best_point=1200000)
        with patch.object(ts, "_class_change_rewards", return_value=[]):
            ts._ensure_week(VID,self.state,st)
        self.assertEqual(st["team_class"],6)
        self.assertEqual(st["best_point"],0)
        self.assertEqual(st["weekly_history"][str(TERM)]["best_point"],1200000)
        self.assertEqual(st["term_id"],20261221)

    def test_ranking_details_never_create_accounts(self):
        bot=pop.class_ids(6)[0]
        resp=ts.handle_user_detail({"viewer_id":VID,"target_viewer_id":bot})
        self.assertTrue(good(resp))
        self.assertEqual(len(resp["data"]["team_data_array"]),15)
        self.assertEqual(self.saves,[])

    def test_friend_board_excludes_population(self):
        from app import social
        with patch.object(social,"following",return_value=[]):
            resp=ts.handle_ranking({"viewer_id":VID,"ranking_type":3})
        self.assertEqual([x["viewer_id"] for x in resp["data"]["ranking_array"]],[VID])


if __name__=="__main__":
    unittest.main(verbosity=2)
