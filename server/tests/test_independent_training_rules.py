import unittest

from app.handlers.independent_training_rules import (
    base_win_chance,
    consecutive_race_penalty,
    distance_aptitude_field,
    effective_win_chance,
    loss_placement,
    resolve_independent_race,
    surface_aptitude_field,
)


class IndependentTrainingRaceRulesTests(unittest.TestCase):
    def test_published_win_chance_matrix(self):
        expected = [
            [110, 100, 90, 80, 70, 60, 50],
            [100, 90, 80, 70, 60, 50, 40],
            [90, 80, 70, 60, 50, 40, 30],
            [80, 70, 60, 50, 40, 30, 20],
            [70, 60, 50, 40, 30, 20, 10],
            [60, 50, 40, 30, 20, 10, 0],
            [50, 40, 30, 20, 10, 0, 0],
        ]
        for distance in range(7, 0, -1):
            row = [base_win_chance(distance, surface)
                   for surface in range(7, 0, -1)]
            self.assertEqual(row, expected[7 - distance])

    def test_consecutive_penalty(self):
        self.assertEqual([consecutive_race_penalty(n) for n in range(1, 8)],
                         [0, 0, 10, 25, 35, 50, 50])
        self.assertEqual(effective_win_chance(7, 7, 4), (110, 25, 85))

    def test_published_loss_placement_examples(self):
        self.assertEqual(loss_placement(7, 7, 1), 1)
        self.assertEqual(loss_placement(7, 3, 1), 3)  # A+ / E
        self.assertEqual(loss_placement(7, 1, 3), 14)  # A+ / G, streak 3
        self.assertEqual(loss_placement(6, 1, 4), 18)  # B / G, streak 4
        self.assertEqual(loss_placement(5, 1, 6), 18)  # C / G, streak 6+

    def test_roll_and_guaranteed_win(self):
        result = resolve_independent_race(7, 7, 1, 99.9)
        self.assertTrue(result.won)
        self.assertEqual(result.result_rank, 1)
        result = resolve_independent_race(1, 1, 1, 0)
        self.assertFalse(result.won)
        self.assertEqual(result.result_rank, 18)

    def test_distance_and_surface_mapping(self):
        self.assertEqual(distance_aptitude_field(1400), "proper_distance_short")
        self.assertEqual(distance_aptitude_field(1600), "proper_distance_mile")
        self.assertEqual(distance_aptitude_field(2000), "proper_distance_middle")
        self.assertEqual(distance_aptitude_field(2500), "proper_distance_long")
        self.assertEqual(surface_aptitude_field(1), "proper_ground_turf")
        self.assertEqual(surface_aptitude_field(2), "proper_ground_dirt")


if __name__ == "__main__":
    unittest.main()
