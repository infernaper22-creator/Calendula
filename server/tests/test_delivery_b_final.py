import unittest
from unittest.mock import patch
from app.handlers import note_archive, presents
from app import concerts, region, custom_support

class DeliveryBFinal(unittest.TestCase):
    def test_archive_rewards_same_state_and_idempotent(self):
        st={}; note=note_archive._note_state(st)
        with patch.object(note_archive.master_data,'query',return_value=[dict(item_category_1=90,item_id_1=43,item_num_1=50)]), patch.object(presents,'admin_send') as admin:
            self.assertEqual(len(note_archive._grant_rank_rewards(st,note,2)),1)
            self.assertEqual(note_archive._grant_rank_rewards(st,note,2),[])
            self.assertEqual(len(st[presents.PRESENT_BOX_KEY]['presents']),1)
            self.assertEqual(note['granted_rank'],2)
            admin.assert_not_called()
    def test_archive_rank_never_decreases(self):
        st={}; note=note_archive._note_state(st); note['granted_rank']=5
        self.assertEqual(note_archive._grant_rank_rewards(st,note,2),[])
        self.assertEqual(note['granted_rank'],5)
    def test_concert_cache_context(self):
        concerts._release.cache_clear(); concerts._program_race.cache_clear()
        try:
            with patch.object(concerts.master_data,'query_one',side_effect=lambda q,p: dict(start_date=1 if region.CURRENT_REGION.get()=='global' else 2,race_instance_id=3 if region.CURRENT_REGION.get()=='global' else 4,grade=1)):
                for name,expected in [('global',1),('jp',2),('global',1)]:
                    token=region.CURRENT_REGION.set(name)
                    try:
                        self.assertEqual(concerts._release(123),expected)
                        self.assertEqual(concerts._program_race(123),(expected+2,1))
                    finally: region.CURRENT_REGION.reset(token)
        finally:
            concerts._release.cache_clear(); concerts._program_race.cache_clear()
