import unittest
from unittest.mock import patch
from app import training_formula as tf, region
from app.handlers import single_mode_team as sm, trained_chara as tc, daily_races as dr, single_mode_events as ev, gacha
from app.scenarios.grand_live import impl as gl

class FidelityTests(unittest.TestCase):
    def test_card_levels(self):
        for level, value in [(1,10),(30,20),(50,25)]:
            self.assertEqual(tf.card_effect(30028,'friendship_bonus',level=level),value)
    def test_scenario_factors(self):
        for sid, group in [(1,30001),(2,30002),(3,30004),(4,30003),(5,30005)]:
            with patch.object(sm.random,'random',return_value=0):
                factors=sm._roll_career_factors({'card_id':100101,'state':3,'scenario_id':sid},[])
            self.assertEqual([r['factor_id']//100 for r in factors if 30001<=r['factor_id']//100<=30005],[group])
    def test_grade(self):
        self.assertEqual(tc._career_grade_for_results(100000,[]),1)
        self.assertEqual(tc._career_grade_for_results(0,[{'result_rank':2}]),2)
    def test_duel(self):
        self.assertEqual([ev.duel_stat_reward(i,True) for i in range(1,6)],[10,12,17,21,25])
        self.assertEqual([ev.duel_stat_reward(i,False) for i in range(1,6)],[5,5,8,12,15])
    def test_reset(self):
        for reg, hour in [('global',15),('jp',20)]:
            with region.use_region(reg):
                for delta, day in [(-1,0),(0,1)]:
                    with patch('app.patch._servertime',return_value=86400+hour*3600+delta):
                        self.assertEqual(dr._served_day(),day)
    def test_invalid_draw(self):
        with patch.object(gacha.state_store,'get_state',return_value={}):
            for n in [0,-1,2,11,100,'invalid']:
                self.assertEqual(gacha.handle_exec({'viewer_id':1,'draw_num':n}),gacha.refuse(gacha.ResultCode.PARAM_ERROR))
    def test_concert_payout(self):
        st={}; ci={}
        gl.state(st)['pending_payout']={'stat':0,'sp':0,'fans':0,'skill':210071,'skill_level':3}
        gl.apply_live_payout(st,ci)
        self.assertEqual(ci['skill_tips_array'][0]['level'],3)
        self.assertEqual(gl.apply_live_payout(st,ci),{})
