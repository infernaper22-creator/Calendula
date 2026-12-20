"""Earned trophy ownership is shared by login and collection."""
import unittest
from unittest.mock import patch
from app.handlers import user_profile as up
from app import master_data

class Stability32(unittest.TestCase):
    def setUp(self):
        row = master_data.query_one('SELECT rt.trophy_id, p.id FROM race_trophy rt JOIN single_mode_program p ON p.race_instance_id=rt.race_instance_id LIMIT 1')
        self.tid = str(row['trophy_id'])
        self.pid = row['id']
        self.st = {'trophies': {}, 'awarded': {self.tid: [1052]}}
        self.state = {up.TROPHY_STATE_KEY: self.st}
    def login(self, roster=()):
        return up.login_trophy_info_array(self.state, 42, roster)
    def test_awarded_without_veteran(self):
        self.assertEqual(self.login(), [{'trophy_id': int(self.tid), 'chara_id_array': [1052]}])
    def test_no_double_count(self):
        roster = [{'card_id': 105201, 'race_result_list': [{'program_id': self.pid, 'result_rank': 1}]}]
        self.assertEqual(up._merged_trophies(self.state, 42, self.st, roster)[self.tid]['charas'], {'1052': 1})
    def test_union_character_specific(self):
        self.st['trophies'][self.tid] = {'create_time': '2026-01-01', 'charas': {'1001': 2}}
        self.assertEqual(self.login()[0]['chara_id_array'], [1001, 1052])
    def test_empty_and_unknown(self):
        self.st['awarded'] = {'999999999': [1052]}
        self.assertEqual(self.login(), [])
    def test_roster_win_and_loss(self):
        self.st['awarded'] = {}
        roster = [{'card_id': 105201, 'race_result_list': [{'program_id': self.pid, 'result_rank': 2}]}]
        self.assertEqual(self.login(roster), [])
        roster[0]['race_result_list'][0]['result_rank'] = 1
        self.assertEqual(self.login(roster)[0]['chara_id_array'], [1052])
