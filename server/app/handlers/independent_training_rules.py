"""Rules observed for Cygames' Independent Training mode.

This module intentionally contains only the independently verified race
rules.  It does not attempt to simulate a career or choose training actions;
those belong to the controller and must continue to use single_mode_team's
career engine.

Aptitude values in chara_info are encoded G=1 ... A+=7.  The win table and
loss-placement table below are transcribed from the Global Independent
Training guide and are covered by unit tests.
"""

from __future__ import annotations

from dataclasses import dataclass


# Raw master/chara_info aptitude rank -> visible rank.
MIN_APTITUDE = 1  # G
MAX_APTITUDE = 7  # A+

# Consecutive races in one uninterrupted streak -> percentage-point penalty.
_CONSECUTIVE_PENALTY = {1: 0, 2: 0, 3: 10, 4: 25, 5: 35}

# A combined aptitude score is distance_rank + surface_rank.  The guide's
# columns A+/A+ ... C-G/G therefore correspond to sums 14 down to 2.
# Rows are consecutive-race counts 1, 2, 3, 4, 5, and 6+.
_LOSS_PLACEMENT = {
    1: (1, 1, 2, 2, 3, 6, 12, 15, 18),
    2: (1, 1, 2, 2, 3, 6, 12, 15, 18),
    3: (1, 2, 2, 3, 4, 7, 14, 17, 18),
    4: (2, 2, 3, 4, 6, 10, 18, 18, 18),
    5: (2, 3, 4, 6, 8, 12, 18, 18, 18),
    6: (4, 6, 8, 10, 12, 18, 18, 18, 18),
}


@dataclass(frozen=True)
class IndependentRaceResult:
    """Independent-mode race outcome, before normal Career reward handling."""

    won: bool
    result_rank: int
    base_win_chance: int
    consecutive_penalty: int
    effective_win_chance: int


def _rank(value: int | None) -> int:
    try:
        return max(MIN_APTITUDE, min(MAX_APTITUDE, int(value or MIN_APTITUDE)))
    except (TypeError, ValueError):
        return MIN_APTITUDE


def consecutive_race_penalty(consecutive_races: int) -> int:
    """Return the documented penalty in percentage points."""
    count = max(1, int(consecutive_races or 1))
    return _CONSECUTIVE_PENALTY.get(count, 50 if count >= 6 else 0)


def base_win_chance(distance_aptitude: int, surface_aptitude: int) -> int:
    """Return the aptitude-only win chance before consecutive-race penalty.

    This reproduces the published 7x7 table exactly:
    chance = 10 * (distance_rank + surface_rank - 3), clamped to 0..110.
    """
    total = _rank(distance_aptitude) + _rank(surface_aptitude)
    return max(0, min(110, 10 * (total - 3)))


def effective_win_chance(distance_aptitude: int, surface_aptitude: int,
                         consecutive_races: int) -> tuple[int, int, int]:
    """Return (base chance, streak penalty, effective chance)."""
    base = base_win_chance(distance_aptitude, surface_aptitude)
    penalty = consecutive_race_penalty(consecutive_races)
    return base, penalty, max(0, base - penalty)


def loss_placement(distance_aptitude: int, surface_aptitude: int,
                   consecutive_races: int) -> int:
    """Return the official guide's placement when the aptitude roll loses."""
    total = _rank(distance_aptitude) + _rank(surface_aptitude)
    # Column 0 is sum 14 (A+/A+); column 8 is sum 6 or lower (C-G/G).
    column = max(0, min(8, 14 - total))
    streak = max(1, int(consecutive_races or 1))
    row = min(streak, 6)
    return _LOSS_PLACEMENT[row][column]


def resolve_independent_race(distance_aptitude: int, surface_aptitude: int,
                             consecutive_races: int,
                             roll: float) -> IndependentRaceResult:
    """Resolve one race using the aptitude/streak model.

    ``roll`` must be in [0, 100). A displayed chance above 100 is a guaranteed
    win, matching the documented A+/A+ behaviour. Running-style aptitude,
    stats, and learned skills are deliberately not inputs.
    """
    if not 0 <= float(roll) < 100:
        raise ValueError("roll must be in [0, 100)")
    base, penalty, effective = effective_win_chance(
        distance_aptitude, surface_aptitude, consecutive_races)
    won = effective >= 100 or float(roll) < effective
    rank = 1 if won else loss_placement(
        distance_aptitude, surface_aptitude, consecutive_races)
    return IndependentRaceResult(won, rank, base, penalty, effective)


def distance_aptitude_field(distance_m: int) -> str:
    """Map race distance in metres to the corresponding chara_info field."""
    distance = int(distance_m)
    if distance <= 1400:
        return "proper_distance_short"
    if distance <= 1800:
        return "proper_distance_mile"
    if distance <= 2400:
        return "proper_distance_middle"
    return "proper_distance_long"


def surface_aptitude_field(ground_type: int) -> str:
    """Map the master race ground type to the corresponding aptitude field.

    The master-data convention used by single_mode_program is 1=Turf,
    2=Dirt. Unknown values fail closed to Turf rather than reading a random
    chara_info field.
    """
    return "proper_ground_dirt" if int(ground_type or 1) == 2 else "proper_ground_turf"
