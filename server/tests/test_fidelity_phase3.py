import random
import unittest
from unittest.mock import patch
from app import region, master_data
from app.handlers import single_mode_team as sm
from app.scenarios.trackblazer import impl as tb
from app.scenarios.grand_live import impl as gl
from app.scenarios.venus import impl as gm, master as m

class Phase3(unittest.TestCase):
    def test_trackblazer_calendar(self):
        with region.use_region('global'), patch.object(sm, '_story_exists', return_value=True):
            for turn in sm._UNIQUE_LEVEL_EVENTS:
                self.assertFalse(sm._maybe_queue_unique_level({}, {}, {'data': {'chara_info': {'scenario_id':4,'card_id':100101,'fans':999999}}}, turn))

    def test_rival_reward_exclusive_and_relevant(self):
        with region.use_region('global'), patch.object(tb, '_program_course', return_value={'distance':1600,'ground':1}):
            seen=set()
            for turn in range(1,79):
                ci={'turn':turn,'race_running_style':2}
                result=tb.rival_win_reward({},ci,123,2)
                if result['skill_id']:
                    seen.add('hint'); self.assertEqual(result['stats'],[])
                    row=master_data.query_one('SELECT tag_id FROM skill_data WHERE id=?',(result['skill_id'],))
                    tags=set(row['tag_id'].split('/'))
                    self.assertTrue(tags & {'202','102'})
                    self.assertFalse(tags & {'101','103','104','201','203','204','502'})
                else:
                    seen.add('stats'); self.assertEqual(len(set(result['stats'])),2)
            self.assertEqual(seen,{'hint','stats'})

    def test_rival_reward_stable(self):
        with region.use_region('global'), patch.object(tb,'_program_course',return_value={'distance':1600,'ground':1}):
            st={}; ci={'turn':20}
            self.assertEqual(tb.rival_win_reward(st,ci,123,2),tb.rival_win_reward(st,ci,123,2))

    def test_lesson_excludes_owned_and_maxed(self):
        with region.use_region('global'), patch.object(gl,'_hint_skill_ids',return_value=(200652,200662,200672)):
            group,rarity=master_data.skill_tip_key(200662)
            ci={'proper_distance_short':7,'skill_array':[{'skill_id':200652}], 'skill_tips_array':[{'group_id':group,'rarity':rarity,'level':5}]}
            self.assertEqual(gl._eligible_lesson_hints(ci,201),[200672])
            self.assertEqual(gl._grant_hint(ci,201,1,random.Random(1)),200672)
            ci['skill_array'].append({'skill_id':200672})
            self.assertIsNone(gl._grant_hint(ci,201,1))
            with patch.object(gl,'_master_bonuses',return_value={1:{'gains':[(gl.GAIN_HINT,[0,201,1])]}}):
                self.assertFalse(gl._hint_square_suits({'master_bonus_id':1},ci))

    def test_wisdom_once(self):
        with region.use_region('global'):
            st={}; ci={'vital':10,'max_vital':100,'motivation':1}
            for _ in range(8): gm.add_fragment(st,m.spirit_id(m.DARLEY,1))
            self.assertTrue(gm.wisdom_ready(gm.state(st)))
            gm.use_wisdom(st,ci,10)
            before=(dict(ci),gm.state(st)['wisdom_uses'],dict(gm.state(st)['levels']))
            with self.assertRaises(gm.Refused): gm.use_wisdom(st,ci,10)
            self.assertEqual(before,(ci,gm.state(st)['wisdom_uses'],gm.state(st)['levels']))
            gm.clear_after_use(gm.state(st),10)
            self.assertFalse(gm.wisdom_ready(gm.state(st)))

    def test_gm_style_hints_exclude_owned_and_maxed(self):
        with region.use_region('global'):
            pool=gm.style_hints({},2,1000,random.Random(1))
            self.assertGreater(len(pool),2)
            group,rarity=master_data.skill_tip_key(pool[1])
            ci={'skill_array':[{'skill_id':pool[0]}], 'skill_tips_array':[{'group_id':group,'rarity':rarity,'level':5}]}
            result=gm.style_hints(ci,2,1000,random.Random(1))
            self.assertNotIn(pool[0],result); self.assertNotIn(pool[1],result)
