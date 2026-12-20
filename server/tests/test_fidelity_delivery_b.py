import unittest
from unittest.mock import patch
from app.handlers import missions, stories, shop, transfer, jukebox, jukebox_requests, note_archive, user_profile

class DeliveryB(unittest.TestCase):
    def row(self, mid):
        return dict(id=mid, mission_type=4, condition_type=1, condition_num=1, item_category=90, item_id=1, item_num=10, date_check_flg=0)

    def test_expired_mission(self):
        row=self.row(1); row.update(date_check_flg=1,start_date='2000/1/1 00:00:00',end_date='2000/1/2 00:00:00')
        with patch.object(missions.master_data,'query_one',return_value=row), patch.object(missions,'_grant_reward') as grant:
            self.assertIsNone(missions.claim_missions(1,{},[1],shop._empty_summary())); grant.assert_not_called()

    def test_batch_preflight_and_duplicates(self):
        with patch.object(missions.master_data,'query_one',side_effect=lambda q,p:self.row(p[0])), patch.object(missions,'_count_for',side_effect=lambda v,s,r,d:int(r['id']==1)), patch.object(missions,'_grant_reward') as grant:
            self.assertIsNone(missions.claim_missions(1,{},[1,2],shop._empty_summary())); grant.assert_not_called()
            self.assertEqual(len(missions.claim_missions(1,{},[1,1],shop._empty_summary())),1); grant.assert_called_once()

    def test_honor_same_state(self):
        st={user_profile.HONOR_STATE_KEY:{'honors':{},'last_checked_time':0}}
        with patch.object(stories.master_data,'query_one',return_value={'id':123}), patch.object(user_profile.state_store,'save_state') as save:
            self.assertTrue(stories._grant_reward(st,55,123,1,shop._empty_summary(),1))
            self.assertFalse(stories._grant_reward(st,55,123,1,shop._empty_summary(),1)); save.assert_not_called()
        self.assertIn('123',st[user_profile.HONOR_STATE_KEY]['honors'])

    def test_currency_cap(self):
        for grant in (lambda s,r: stories._grant_reward(s,90,1,10,r),lambda s,r:transfer._grant(s,90,1,10,r)):
            st={'coin_info_state':{'fcoin':2147483645}}; summary=shop._empty_summary(); grant(st,summary)
            self.assertEqual(summary['add_fcoin'],2); self.assertEqual(st['coin_info_state']['fcoin'],2147483647)

    def test_transfer_cap(self):
        st={'item_list_state':[{'item_id':59,'number':98}]}; summary=transfer._empty_summary()
        with patch.object(shop,'_item_limit',return_value=100): transfer._grant(st,20,59,10,summary)
        self.assertEqual(summary['add_item_list'][0]['number'],2)

    def test_jukebox_target_and_index(self):
        st={jukebox_requests.JUKEBOX_STATE_KEY:{'history':[{'request_id':1,'requester_id':'7'}]}}
        with patch.object(jukebox.state_store,'get_state',return_value=st),patch.object(jukebox.state_store,'save_state') as save:
            self.assertNotEqual(jukebox_requests.handle_exec_like({'viewer_id':7,'request_id':1,'request_viewer_id':8})['data_headers']['result_code'],1); save.assert_not_called()
            for _ in range(2): jukebox_requests.handle_exec_like({'viewer_id':7,'request_id':1,'request_viewer_id':7})
            data=jukebox.handle_index({'viewer_id':7})['data']; self.assertEqual(data['like_count'],1); self.assertTrue(data['is_liked'])

    def test_note_no_partial_dress(self):
        chara={'chara_id':1001,'dress_id':3}; st={note_archive.collection.CHARA_LIST_KEY:[chara]}
        with patch.object(note_archive.state_store,'get_state',return_value=st),patch.object(note_archive.state_store,'save_state') as save:
            note_archive.handle_save_chara_data({'viewer_id':1,'chara_id':1001,'dress_id':2,'mini_dress_id':-1}); save.assert_not_called()
        self.assertEqual(chara['dress_id'],3)
