import unittest
from unittest.mock import patch
from app import master_data
from app.simulation import race_exact_engine as exact, race_simulator as sim

class Fidelity44(unittest.TestCase):
    def test_evolution_is_not_unique(self):
        sim._unique_skill_ids.cache_clear()
        exact._is_unique.cache_clear()
        try:
            rows = master_data.query('SELECT id, rarity FROM skill_data')
            self.assertTrue(any(r['rarity'] == 6 for r in rows))
            ids = sim._unique_skill_ids()
            self.assertEqual(ids, {str(r['id']) for r in rows if r['rarity'] in (3,4,5)})
            for rarity in (1,2,3,4,5,6):
                row = next(r for r in rows if r['rarity'] == rarity)
                self.assertEqual(str(row['id']) in ids, exact._is_unique(row['id']))
        finally:
            sim._unique_skill_ids.cache_clear()
            exact._is_unique.cache_clear()

    def test_explicit_zero_aptitude_is_not_promoted(self):
        horse = {'speed': 1300, 'proper_ground_turf': 0, 'proper_distance_short': 1,
                 'proper_distance_mile': None, 'proper_distance_long': 8,
                 'skill_array': [{'skill_id': 123, 'level': 3}]}
        with patch.object(master_data, 'query_one', side_effect=[{'id': 1, 'course_set': 2}, {'id': 3}]):
            data, order = exact.build_input([horse], 2, 1, 1, 1, 42, [0])
        h = data['horses'][0]
        self.assertEqual([h[k] for k in ('proper_ground_turf','proper_distance_short','proper_distance_mile','proper_distance_long','proper_ground_dirt')], [0,1,7,8,7])
        self.assertEqual(h['speed'], 1300)
        self.assertEqual(h['skill_array'], horse['skill_array'])
        self.assertEqual(horse['proper_ground_turf'], 0)
        self.assertEqual(order, [0])
