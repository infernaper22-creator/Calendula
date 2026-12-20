import unittest
import random
from unittest.mock import patch
from app import region, master_data
from app.scenarios.venus import impl as v, master as m
from app.scenarios.unity_cup import preview as u
from app.handlers import limited_shop as ls, missions, single_mode_team as sm

class Phase2(unittest.TestCase):
    def test_colors(self):
        with region.use_region('global'):
            for turn in range(3,30):
                st={}
                commands=[{'command_type':t,'command_id':i,'is_enable':1} for t,i in [(3,0),(4,401),(7,701)]]
                rows=v.roll_offers(st,{},turn,commands)
                self.assertEqual(len(rows),3)
                self.assertEqual(set(m.goddess_of(r[2]) for r in rows),set(m.GODDESSES))
                self.assertEqual(v.roll_offers(st,{},turn,[]),rows)
    def test_disabled(self):
        with region.use_region('global'):
            rows=v.roll_offers({}, {}, 3,[{'command_type':3,'command_id':0,'is_enable':1}])
            self.assertEqual(len(rows),1)
    def test_aptitude(self):
        ci={'card_id':100101,'proper_distance_short':7}
        with region.use_region('global'):
            for seed in range(30):
                sid=u._aptitude_hint(ci,random.Random(seed),set())
                self.assertIsNotNone(sid)
                row=master_data.query_one('SELECT tag_id FROM skill_data WHERE id=?',(sid,))
                self.assertEqual(set(row['tag_id'].split('/')) & {'101','102','103','104','201','202','203','204','501','502'},{'201'})
            self.assertIsNone(u._aptitude_hint({'card_id':100101},random.Random(1),set()))
    def test_purchase(self):
        st={}; good={'open_count':1,'exchange_count':0}
        with patch.object(ls,'_campaign',return_value={'id':1}),patch.object(ls,'_state',return_value={'goods':[good]}),patch.object(ls,'_goods_exchange_id',return_value=9),patch.object(ls.shop,'_row',return_value={'change_item_limit_num':2}),patch.object(ls.shop,'_unit_price',return_value=1),patch.object(ls.shop,'_pay',return_value=True),patch.object(ls.shop,'_grant'):
            self.assertTrue(ls.buy(st,9,1,1,{}))
            self.assertTrue(ls.buy(st,9,1,1,{}))
            self.assertFalse(ls.buy(st,9,1,1,{}))
            self.assertEqual(missions._exec_count_for(1,st,{'condition_type':600037,'condition_value_1':0}),2)
        self.assertEqual(missions._exec_count_for(1,{}, {'condition_type':600037,'condition_value_1':0}),0)
    def test_factor_weights(self):
        for reg, expected in [('global',(21,69,10)),('jp',(21,68,11))]:
            with region.use_region(reg),patch.object(sm.random,'choice',return_value='speed'),patch.object(sm.random,'choices',return_value=[1]) as choices:
                sm._roll_career_factors({'speed':1100},[])
                self.assertEqual(choices.call_args_list[0].args[1],expected)
