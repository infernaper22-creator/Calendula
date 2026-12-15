import unittest
from unittest.mock import patch

from app.handlers import missions, story_event


class StoryEventCareerFixTests(unittest.TestCase):
    def test_story_data_hides_episodes_until_their_point_threshold(self):
        rows = [
            {"id": 10, "episode_index_id": 1, "need_point": 0, "start_date": 1},
            {"id": 11, "episode_index_id": 2, "need_point": 10000, "start_date": 1},
            {"id": 12, "episode_index_id": 3, "need_point": 20000, "start_date": 1},
        ]
        with patch.object(story_event.master_data, "query", return_value=rows), \
             patch.object(story_event.patch, "_servertime", return_value=100):
            self.assertEqual(story_event._story_data({}, 1023),
                             [{"episode_id": 10, "state": 0}])
            state = {"story_event_point": {"1023": 15000}}
            # Episode 2 is available as soon as its own point threshold is met;
            # episode 3 remains hidden, regardless of read state for episode 1.
            self.assertEqual(story_event._story_data(state, 1023),
                             [{"episode_id": 10, "state": 0},
                              {"episode_id": 11, "state": 0}])
            state["story_state"] = {"story_event_cleared": [10, 11]}
            state["story_event_point"]["1023"] = 30000
            self.assertEqual(story_event._story_data(state, 1023),
                             [{"episode_id": 10, "state": 1},
                              {"episode_id": 11, "state": 1},
                              {"episode_id": 12, "state": 0}])

    def test_event_fan_mission_uses_only_careers_completed_during_event(self):
        row = {"id": 990, "mission_type": 4, "condition_type": 100027,
               "condition_num": 500000}
        full = {"story_event_career_fan_totals": {"1023": {"100001": 200000,
                                                                  "100002": 350000}},
                "story_event_career_fan_totals_seeded": ["1023"]}
        board = {"event_id": 1023, "claimed": [], "baseline": {}}
        with patch.object(missions, "_exec_count_for", side_effect=AssertionError("must use event fan totals")):
            self.assertEqual(story_event._event_mission_count("viewer", full, row, board, [row]),
                             500000)

    def test_event_fan_mission_backfills_careers_finished_earlier_in_the_event(self):
        from datetime import datetime, timezone
        start, end = 1800000000, 1801000000
        inside = datetime.fromtimestamp(start + 100, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        outside = datetime.fromtimestamp(start - 100, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        roster = [
            {"trained_chara_id": 100001, "fans": 250000, "create_time": inside},
            {"trained_chara_id": 100002, "fans": 900000, "create_time": outside},
        ]
        event = {"start_date": start, "ending_date": end}
        full = {}
        with patch.object(missions, "_genuine_roster", return_value=roster):
            totals = story_event._event_career_fan_totals(full, "viewer", 1023, event)
        self.assertEqual(totals, {"100001": 250000})
        self.assertEqual(full["story_event_career_fan_totals_seeded"], ["1023"])

    def test_race_arrival_mission_counts_matching_program_and_place(self):
        row = {"condition_type": 100025, "condition_value_1": 100501,
               "condition_value_2": 3}
        roster = [{"race_result_list": [
            {"program_id": 100501, "result_rank": 2},
            {"program_id": 100501, "result_rank": 4},
            {"program_id": 101001, "result_rank": 1},
        ]}]
        with patch.object(missions, "_genuine_roster", return_value=roster):
            self.assertEqual(missions._exec_count_for("viewer", {}, row), 1)

    def test_career_after_point_ladder_grants_boosted_prize_coins_once(self):
        event = {"ending_date": 200, "bonus_reward_ratio": 20000}
        record = {"trained_chara_id": 100001, "card_id": 105201, "rarity": 3,
                  "scenario_id": 1, "rank_score": 14500, "nickname_id": 0, "wins": 2,
                  "fans": 123456, "support_card_list": []}
        full = {"story_event_point": {"1023": 1000000},
                "story_event_career_fan_totals_seeded": ["1023"]}
        grant = [{"item_type": 94, "item_id": 45, "item_num": 20}]
        with patch.object(story_event, "_active_event_id", return_value=1023), \
             patch.object(story_event.patch, "_servertime", return_value=100), \
             patch.object(story_event.master_data, "query_one", side_effect=[event, None]), \
             patch.object(story_event.master_data, "query", return_value=[]), \
             patch.object(story_event, "_all_point_rewards_reached", return_value=True), \
             patch.object(story_event, "_point_rewards", return_value=([], [])), \
             patch.object(story_event, "_unlocked_stories", return_value=set()), \
             patch.object(story_event, "_story_data", return_value=[]), \
             patch.object(story_event, "_event_state", return_value=({"current_sheet": 1}, False)), \
             patch.object(story_event, "_event_user_info", return_value={"roulette_coin_num": 40}), \
             patch.object(story_event, "_grant_reward", return_value=grant) as reward:
            result = story_event.settle_career(full, record, "viewer",
                                               {"boost_story_event_id": 1023})
        reward.assert_called_once_with(full, 94, 45, 20, unittest.mock.ANY, "viewer")
        self.assertEqual(result["additional_training_reward_list"], grant)
        self.assertEqual(full["story_event_career_fan_totals"]["1023"]["100001"], 123456)
        # Repeated settlement is idempotent and cannot mint a second coin grant.
        with patch.object(story_event, "_active_event_id", return_value=1023), \
             patch.object(story_event.patch, "_servertime", return_value=100), \
             patch.object(story_event.master_data, "query_one", return_value=event):
            again = story_event.settle_career(full, record, "viewer", {"boost_story_event_id": 1023})
        self.assertIs(again, result)

    def test_career_before_point_ladder_completion_does_not_grant_additional_prize_coins(self):
        event = {"ending_date": 200, "bonus_reward_ratio": 20000}
        record = {"trained_chara_id": 100002, "card_id": 105201, "rarity": 3,
                  "rank_score": 50000, "nickname_id": 0, "wins": 2,
                  "fans": 1000, "support_card_list": []}
        full = {"story_event_point": {"1023": 1000},
                "story_event_career_fan_totals_seeded": ["1023"]}
        with patch.object(story_event, "_active_event_id", return_value=1023), \
             patch.object(story_event.patch, "_servertime", return_value=100), \
             patch.object(story_event.master_data, "query_one", side_effect=[event, None]), \
             patch.object(story_event.master_data, "query", return_value=[]), \
             patch.object(story_event, "_all_point_rewards_reached", return_value=False), \
             patch.object(story_event, "_point_rewards", return_value=([], [])), \
             patch.object(story_event, "_unlocked_stories", return_value=set()), \
             patch.object(story_event, "_story_data", return_value=[]), \
             patch.object(story_event, "_event_state", return_value=({"current_sheet": 1}, False)), \
             patch.object(story_event, "_event_user_info", return_value={}), \
             patch.object(story_event, "_grant_reward", side_effect=AssertionError("coins too early")):
            result = story_event.settle_career(full, record, "viewer", {})
        self.assertEqual(result["additional_training_reward_list"], [])


    def test_prize_coin_progression_matches_each_scenario_target(self):
        targets = {1: 14500, 2: 15900, 3: 17500, 4: 19200, 5: 19600}
        for scenario_id, target in targets.items():
            with self.subTest(scenario_id=scenario_id):
                self.assertEqual(story_event.career_prize_coin_amounts(
                    {"scenario_id": scenario_id, "rank_score": 0}), (20, 5))
                self.assertEqual(story_event.career_prize_coin_amounts(
                    {"scenario_id": scenario_id, "rank_score": target}), (45, 20))
                self.assertEqual(story_event.career_prize_coin_amounts(
                    {"scenario_id": scenario_id, "rank_score": target * 2}), (45, 20))

    def test_post_million_minimum_is_five_even_with_event_boost(self):
        event = {"ending_date": 200, "bonus_reward_ratio": 20000}
        record = {"trained_chara_id": 100004, "card_id": 105201, "rarity": 3,
                  "scenario_id": 1, "rank_score": 0, "nickname_id": 0,
                  "wins": 0, "fans": 0, "support_card_list": []}
        full = {"story_event_point": {"1023": 1000000},
                "story_event_career_fan_totals_seeded": ["1023"]}
        grant = [{"item_type": 94, "item_id": 45, "item_num": 5}]
        with patch.object(story_event, "_active_event_id", return_value=1023), \
             patch.object(story_event.patch, "_servertime", return_value=100), \
             patch.object(story_event.master_data, "query_one", side_effect=[event, None]), \
             patch.object(story_event.master_data, "query", return_value=[]), \
             patch.object(story_event, "_all_point_rewards_reached", return_value=True), \
             patch.object(story_event, "_point_rewards", return_value=([], [])), \
             patch.object(story_event, "_unlocked_stories", return_value=set()), \
             patch.object(story_event, "_story_data", return_value=[]), \
             patch.object(story_event, "_event_state", return_value=({"current_sheet": 1}, False)), \
             patch.object(story_event, "_event_user_info", return_value={}), \
             patch.object(story_event, "_grant_reward", return_value=grant) as reward:
            result = story_event.settle_career(full, record, "viewer", {"boost_story_event_id": 1023})
        reward.assert_called_once_with(full, 94, 45, 5, unittest.mock.ANY, "viewer")
        self.assertEqual(result["additional_training_reward_list"], grant)

    def test_prize_coin_progression_is_proportional_between_endpoints(self):
        # Halfway to the scenario target: 32.5 normal and 12.5 additional,
        # rounded half-up to 33 and 13.
        self.assertEqual(story_event.career_prize_coin_amounts(
            {"scenario_id": 1, "rank_score": 7250}), (33, 13))

    def test_normal_career_prize_coins_are_granted_once(self):
        record = {"trained_chara_id": 100003, "scenario_id": 1, "rank_score": 14500}
        full = {}
        grant = [{"item_type": 94, "item_id": 45, "item_num": 45}]
        with patch.object(story_event, "_active_event_id", return_value=1023), \
             patch.object(story_event.patch, "_servertime", return_value=100), \
             patch.object(story_event, "_grant_reward", return_value=grant) as reward:
            self.assertEqual(story_event.grant_career_prize_coins(full, record, "viewer"), grant)
            self.assertEqual(story_event.grant_career_prize_coins(full, record, "viewer"), [])
        reward.assert_called_once_with(full, 94, 45, 45, unittest.mock.ANY, "viewer")

    def test_normal_career_prize_coins_are_not_granted_without_active_event(self):
        record = {"trained_chara_id": 100005, "scenario_id": 1, "rank_score": 14500}
        full = {}
        with patch.object(story_event, "_active_event_id", return_value=None), \
             patch.object(story_event.patch, "_servertime", return_value=100), \
             patch.object(story_event, "_grant_reward", side_effect=AssertionError("no active event")) as reward:
            self.assertEqual(story_event.grant_career_prize_coins(full, record, "viewer"), [])
        reward.assert_not_called()
        self.assertNotIn("career_prize_coin_claims", full)


if __name__ == "__main__":
    unittest.main()
