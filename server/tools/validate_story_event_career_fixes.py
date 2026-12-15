#!/usr/bin/env python3
"""Read-only validation of Global story-event unlocks and mission definitions."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import patch

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app import master_data  # noqa: E402
from app.handlers import story_event  # noqa: E402


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def main() -> int:
    event_id = 1023  # Global story event: Leap into a New World!
    rows = master_data.query(
        "SELECT id, episode_index_id, need_point, start_date FROM story_event_story_data "
        "WHERE story_event_id=? ORDER BY episode_index_id", (event_id,))
    require(bool(rows), f"story_event_story_data has no rows for {event_id}")
    top = master_data.query_one(
        "SELECT MAX(point) AS p FROM story_event_point_reward WHERE story_event_id=?",
        (event_id,))
    require(bool(top and top["p"]), "event point reward ladder has no maximum")
    coin = master_data.query_one("SELECT item_category FROM item_data WHERE id=45")
    require(bool(coin and coin["item_category"] == 94),
            "Prize Coin item mapping (category 94 / item 45) changed")
    mission_types = {int(r["condition_type"]) for r in master_data.query(
        "SELECT DISTINCT condition_type FROM story_event_mission WHERE story_event_id=?",
        (event_id,))}
    require(100025 in mission_types and 100027 in mission_types,
            "current event is missing the race-placement/fan mission families")

    now = max(int(r["start_date"] or 0) for r in rows) + 1
    counts = {}
    for points in (0, 10000, int(top["p"])):
        with patch.object(story_event.patch, "_servertime", return_value=now):
            unlocked = story_event._story_data(
                {"story_event_point": {str(event_id): points}}, event_id)
        counts[str(points)] = len(unlocked)
    require(counts["0"] == 1, "opening episode should be the only episode at 0 points")
    require(counts["10000"] >= 2, "episode 2 should unlock at its 10,000-point threshold")
    require(counts[str(int(top["p"]))] == len(rows),
            "all event chapters should be available at the top point threshold")

    coin_targets = {1: 14500, 2: 15900, 3: 17500, 4: 19200, 5: 19600}
    for scenario_id, target in coin_targets.items():
        require(story_event.career_prize_coin_amounts(
            {"scenario_id": scenario_id, "rank_score": 0}) == (20, 5),
            f"scenario {scenario_id} minimum coin reward is incorrect")
        require(story_event.career_prize_coin_amounts(
            {"scenario_id": scenario_id, "rank_score": target}) == (45, 20),
            f"scenario {scenario_id} target coin reward is incorrect")

    with patch.object(story_event, "_active_event_id", return_value=None), \
         patch.object(story_event.patch, "_servertime", return_value=now), \
         patch.object(story_event, "_grant_reward", side_effect=AssertionError("coins without active event")):
        require(story_event.grant_career_prize_coins(
            {}, {"trained_chara_id": 987654321, "scenario_id": 1, "rank_score": 14500}, "validator") == [],
            "Career Prize Coins must not be granted when no story event is active")

    print(json.dumps({
        "ok": True,
        "event_id": event_id,
        "story_episodes": len(rows),
        "top_point_threshold": int(top["p"]),
        "unlocked_episode_counts": counts,
        "mission_condition_types": sorted(mission_types),
        "prize_coin_item": {"item_category": 94, "item_id": 45},
        "normal_career_coin_range": [20, 45],
        "post_million_coin_range": [5, 20],
        "career_coin_event_gate": "active story event required for both components",
        "scenario_target_scores": coin_targets,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
