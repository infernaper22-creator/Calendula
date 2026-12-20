"""Offline regression tests. No native engine or real account required."""
import copy
import os
from pathlib import Path
import random
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SERVER=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SERVER))
os.environ.setdefault("MASTER_MDB_PATH",str(SERVER.parent/"master.mdb"))
from app import trials_calibration as c, trials_population as pop
from app import trials_benchmark as b
from app.handlers import team_stadium as ts, single_mode_team as sm


def sample(base=500000):
    # Synthetic test values only, not reported measurements.
    return {cohort:[{"career_ratings":[rank+i]*15,"scores":[base+offset+i*10000+j*1000 for j in range(8)]}
                    for i in range(4)]
            for cohort,rank,offset in (("entry",10000,0),("established",15000,200000))}


def artifact(term=20261214,base=500000,region="global"):
    s=sample(base)
    return {"schema":c.SCHEMA,"model":c.MODEL,"region":region,"source":"local_simulation",
            "scenario_id":5,"fingerprint":"a"*64,"measured_term":term,"effective_term":c.next_term(term),
            "samples":s,"anchors":c.derive(s)}


class CalibrationTests(unittest.TestCase):
    def test_select_latest_by_date_not_id(self):
        rows=[{"id":10,"start_date":100,"end_date":1000},{"id":3,"start_date":200,"end_date":1000},
              {"id":20,"start_date":500,"end_date":1000}]
        self.assertEqual(c.select_scenario(rows,[10,3,20],[10,3],400),3)
        with self.assertRaises(ValueError): c.select_scenario(rows,[10,3,20],[10,3],600)
        self.assertEqual(c.select_scenario(rows,[10,3],[10,3],600),3)

    def test_derive_quantiles(self):
        a=c.derive(sample())
        self.assertEqual(a,{"promotion_points":512000,"retention_points":729500})

    def test_reject_incomplete_and_inverted(self):
        for mutation in ("teams","matches","ranks","scores","ordering"):
            s=sample()
            if mutation=="teams": s["entry"].pop()
            if mutation=="matches": s["entry"][0]["scores"].pop()
            if mutation=="ranks": s["entry"][0]["career_ratings"].pop()
            if mutation=="scores": s["entry"][0]["scores"][0]=-1
            if mutation=="ordering": s["established"]=copy.deepcopy(s["entry"])
            with self.assertRaises(ValueError): c.derive(s)

    def test_publish_next_week_and_previous_active(self):
        with tempfile.TemporaryDirectory() as d:
            old=artifact()
            c.publish(d,"global",old)
            self.assertIsNone(c.reference_for(d,"global",20261214))
            self.assertEqual(c.reference_for(d,"global",20261221),old["anchors"])
            new=artifact(20261221,600000)
            c.publish(d,"global",new)
            self.assertEqual(c.reference_for(d,"global",20261221),old["anchors"])
            self.assertEqual(c.reference_for(d,"global",20261228),new["anchors"])
            newer=artifact(20261221,700000)
            c.publish(d,"global",newer)
            self.assertEqual(c.reference_for(d,"global",20261221),old["anchors"])
            self.assertEqual(c.reference_for(d,"global",20261228),newer["anchors"])
            self.assertIsNone(c.reference_for(d,"jp",20261228))

    def test_corruption_and_wrong_anchors(self):
        with tempfile.TemporaryDirectory() as d:
            doc=artifact();doc["anchors"]["promotion_points"]+=1
            c.atomic_json(Path(d)/c.ARTIFACT,doc)
            self.assertIsNone(c.load_artifact(d,"global"))
            (Path(d)/c.ARTIFACT).write_text("{")
            self.assertIsNone(c.load_artifact(d,"global"))

    def test_week_profile_frozen_and_master_percentages(self):
        with tempfile.TemporaryDirectory() as d:
            a=artifact()["anchors"]
            up=ts._team_class_row(5)["class_up_range"]/100
            keep=1-ts._team_class_row(6)["class_down_range"]/100
            p=pop.term_profile(d,"global",20261221,reference=(*a.values(),up,keep))
            self.assertEqual(p,pop.term_profile(d,"global",20261221,reference=(1,2,up,keep)))
            self.assertAlmostEqual(pop._curve(p[4],up),a["promotion_points"],delta=1)
            self.assertAlmostEqual(pop._curve(p[5],keep),a["retention_points"],delta=1)

    def test_fingerprint_changes(self):
        self.assertNotEqual(c.fingerprint({"cards":[1,2]}),c.fingerprint({"cards":[1,2,3]}))
        self.assertEqual(c.fingerprint({"a":1,"b":2}),c.fingerprint({"b":2,"a":1}))

    def test_actual_master_roster_and_decks(self):
        rng=random.Random(123)
        now=int(time.time())
        roster=b.choose_trainees(now,rng)
        self.assertEqual(len({r["chara_id"] for _,r in roster}),15)
        self.assertEqual([sum(d==i for d,_ in roster) for i in range(1,6)],[3]*5)
        for group in ("entry","established"):
            coll=b.support_collection(now,5,rng,group)
            for d,r in roster:
                deck=b.choose_deck(coll,r,d,rng,5)
                loan=b.loan_card(now,5,r,coll,deck,rng)
                self.assertEqual(len(set(deck+[loan["support_card_id"]])),6)
                self.assertNotIn(loan["support_card_id"],b.restricted_support_cards(5))
                self.assertEqual(loan["limit_break_count"],4)

    def test_checkpoint_resume(self):
        def fake_team(scenario, now, rng, cohort, index, progress, partial=None, save_partial=None):
            return {"ep":10000+index,"roster":[{"rank_score":10000+index}]*15,
                    "viewer":str(-index-1),"slots":[],"cards":[]}
        with tempfile.TemporaryDirectory() as d:
            cp=Path(d)/"checkpoint.json"
            with patch.object(b,"train_team",side_effect=fake_team) as train, \
                 patch.object(b,"match",return_value=12345) as match, \
                 patch.object(ts,"_current_term_state",return_value=1):
                from app.simulation import race_simulator
                with patch.object(race_simulator,"run_races"):
                    a=b.run(5,1,2,2,1,progress=lambda _:None,checkpoint=cp,fingerprint="one")
                    self.assertEqual(train.call_count,4)
                    self.assertEqual(match.call_count,8)
                    train.reset_mock();match.reset_mock()
                    same=b.run(5,1,2,2,1,progress=lambda _:None,checkpoint=cp,fingerprint="one")
                    self.assertEqual(a,same)
                    self.assertEqual(train.call_count,0)
                    self.assertEqual(match.call_count,0)
                    b.run(5,1,2,2,1,progress=lambda _:None,checkpoint=cp,fingerprint="two")
                    self.assertEqual(train.call_count,4)

    def test_support_own_vs_friend(self):
        with patch.object(sm,"_owned_support",return_value={1:{"exp":123,"limit_break_count":1}}),\
             patch.object(sm,"_lent_card",return_value={"exp":999,"limit_break_count":4}):
            arr=sm._career_support_array("1",{"support_card_ids":[1],
                "friend_support_card_info":{"viewer_id":2,"support_card_id":2}})
            self.assertEqual([r["exp"] for r in arr],[123,999])
            own=sm._career_support_array("1",{"support_card_ids":[1]})
            self.assertEqual(own[0]["exp"],123)

    def test_shared_match_settlement(self):
        rounds=[{"win_type":1,"team_total_score":100}]*3+[{"win_type":2,"team_total_score":100}]*2
        with patch.object(ts,"_raw_score",return_value=100),patch.object(ts,"_opponent_bonus_rate",return_value=.1):
            self.assertEqual(ts._completed_match_total(rounds,123),(610,110))
            self.assertEqual(ts._completed_match_total(rounds[3:],123),(200,0))


if __name__=="__main__":
    unittest.main(verbosity=2)
