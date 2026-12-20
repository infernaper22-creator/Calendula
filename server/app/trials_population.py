"""Offline synthetic competition population. No external traffic or account writes."""
from __future__ import annotations

import hashlib
import functools
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

# Separate from existing temporary opponent range and friend sentinels.
BASE = 900_000_620_000
LEGACY_BASE = 900_000_600_000
COUNTS = (500, 750, 1250, 2000, 3000, 2500)
TOTAL = sum(COUNTS)
# Public alias fragments observed on umas.gg and VegaFolio, mixed with original
# neutral words; never import real trainer IDs, teams or individual scores.
ROOTS = (
    "Neb", "Rocket", "Relm", "Yuki", "En", "Akari", "Sana", "Tanaka",
    "Aika", "Gucchi", "Taka", "Asahi", "Eru", "Raiden", "Shiro", "Shino",
    "Kanade", "Saori", "Nano", "Mira", "Luna", "Kite", "Rin", "Sora",
    "Haru", "Nami", "Hana", "Aki", "Nico", "Momo", "Kumo", "Hoshi",
    "Nova", "Misty", "Ciel", "Pip", "Rook", "Echo", "Ivy", "Sage",
)
SUFFIXES = (
    "Star", "Sky", "Run", "Ace", "Wind", "Mint", "Dawn", "Moon",
    "Rain", "Fox", "Lily", "Ray", "Leaf", "Blue", "Wave", "Lark",
    "Rose", "Snow", "Aero", "Dash", "Pace", "Bell", "Glow", "Frost",
    "Mochi", "Tea", "Gold", "Zen", "Comet", "Cloud", "Bee", "Joy",
)
JP_ROOTS = ("ゆき", "さな", "あい", "あさひ", "える", "しの", "さおり",
            "そら", "はる", "なみ", "はな", "つき", "ほし", "みず", "りん", "もも")
JP_SUFFIXES = ("風", "星", "月", "空", "雪", "光", "花", "虹", "雫", "鈴", "波", "翼")
# end-of-week score distribution knots: top 0%, 4%, 30%, 40%, 60%, 70%, 85%, 100%.
# Only documented anchors are observations; all other knots are local estimates.
QUANTILES = (0, .04, .30, .40, .60, .70, .85, 1)
PROFILES = {
    "global": (
        (115000, 85000, 54000, 45000, 33000, 26000, 16000, 5000),
        (270000, 230000, 170000, 145000, 110000, 95000, 65000, 20000),
        (550000, 465000, 355000, 310000, 250000, 220000, 175000, 65000),
        (950000, 850000, 725000, 660000, 600000, 580000, 542542, 310000),
        (1320000, 1200000, 1050000, 990000, 845000, 757378, 650000, 440000),
        (1780000, 1396826, 1120000, 1071147, 960000, 900000, 800000, 590000),
    ),
    "jp": (
        (180000, 140000, 90000, 75000, 55000, 45000, 25000, 5000),
        (750000, 620000, 445000, 380000, 290000, 240000, 180000, 50000),
        (2400000, 2000000, 1450000, 1200000, 950000, 800000, 650000, 180000),
        (4900000, 4300000, 3500000, 3200000, 2800000, 2600000, 2200000, 1100000),
        (7300000, 6200000, 4900000, 4600000, 4000000, 3650000, 3000000, 2000000),
        (9431238, 7650000, 5600000, 4500000, 4150000, 3800000, 3200000, 2400000),
    ),
}

def stable_int(*values):
    return int.from_bytes(hashlib.blake2b("|".join(map(str, values)).encode(), digest_size=8).digest(), "big")

def is_bot(viewer_id):
    n = int(viewer_id)
    return BASE <= n < BASE + TOTAL or LEGACY_BASE <= n < LEGACY_BASE + 1000

def bot_class(viewer_id):
    i = int(viewer_id) - BASE
    for cls, count in enumerate(COUNTS, 1):
        if 0 <= i < count:
            return cls
        i -= count
    return 1

def class_ids(cls):
    offset = sum(COUNTS[:cls-1])
    return range(BASE + offset, BASE + offset + COUNTS[cls-1])

def name(viewer_id, region):
    # A bijection over the generated pool, stable across terms. Short aliases
    # are not claimed to be the original public players.
    i = (int(viewer_id) - BASE) % TOTAL
    j = (i * 7919 + (137 if region == "jp" else 0)) % TOTAL
    if region == "jp" and j < 1920:
        a, b = divmod(j, len(JP_SUFFIXES))
        return JP_ROOTS[a % len(JP_ROOTS)] + JP_SUFFIXES[b] + (str(a // len(JP_ROOTS)) if a >= len(JP_ROOTS) else "")
    a, b = divmod(j, len(ROOTS) * len(SUFFIXES))
    root, suffix = divmod(b, len(SUFFIXES))
    return ROOTS[root] + SUFFIXES[suffix] + (str(a) if a else "")

def honor_id(viewer_id, region, ids):
    return ids[stable_int("honor", region, viewer_id) % len(ids)] if ids else 0

def _curve(knots, q):
    for i, hi in enumerate(QUANTILES[1:]):
        if q <= hi:
            lo = QUANTILES[i]
            return knots[i] + (knots[i+1] - knots[i]) * (q-lo)/(hi-lo)
    return knots[-1]

def _profile(region, term, scale):
    # Global retention anchors from Dec 7; historical growth bounded to avoid
    # fictitious official forecasts. Dec 14 uses last measured completed week.
    weeks = (datetime.strptime(str(term), "%Y%m%d") - datetime(2026, 12, 14)).days / 7
    factor = max(.45, min(1.30, 1 + .009 * weeks)) if region == "global" else 1
    raw = [list(row) for row in PROFILES[region]]
    if region == "global":
        # Published retrospective estimates of actual retention, not top-100.
        # Use the known values for measured terms and the final measured week
        # as the starting point for the current term. Other dates are modeled.
        observed = {
            20261123: {6: 1042249},
            20261130: {5: 766204, 6: 1057026},
            20261207: {4: 542542, 5: 757378, 6: 1071147},
            20261214: {4: 542542, 5: 757378, 6: 1071147},
        }.get(term, {})
        for cls, point in observed.items():
            pos = {4: 6, 5: 5, 6: 3}[cls]
            raw[cls-1] = [v * point / (raw[cls-1][pos] * factor) for v in raw[cls-1]]
    return tuple(tuple(round(v * factor * scale) for v in row) for row in raw)

def calibrated_profile(profile, promotion_points, retention_points, promotion_fraction=.30, retention_fraction=.40):
    """Rescale the existing distributions to measured score anchors.

    Promotion scales classes 1–5 together; retention scales class 6
    independently. The fractions come from the regional master, not the
    assumed shape of the curve. No conversion of trainee rating to points.
    """
    if not (0 < promotion_points < retention_points <= 100_000_000 and
            0 < promotion_fraction <= 1 and 0 < retention_fraction <= 1):
        raise ValueError("invalid Team Trials reference points or fractions")
    promotion_base = _curve(profile[4], promotion_fraction)
    retention_base = _curve(profile[5], retention_fraction)
    lower_scale = promotion_points / promotion_base
    upper_scale = retention_points / retention_base
    return tuple(tuple(max(1, round(v * (lower_scale if idx < 5 else upper_scale)))
                       for v in row) for idx, row in enumerate(profile))


def term_profile(data_dir, region, term, scale=1.0, reference=None):
    """Persist only calibration parameters; individual scores are reproducible."""
    path = Path(data_dir) / "trials_population.sqlite3"
    with closing(sqlite3.connect(path, timeout=10)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS terms (term INTEGER PRIMARY KEY, profile TEXT NOT NULL)")
        row = conn.execute("SELECT profile FROM terms WHERE term=?", (term,)).fetchone()
        if row is None:
            val = _profile(region, term, scale)
            if reference is not None:
                val = calibrated_profile(val, *reference)
            conn.execute("INSERT OR IGNORE INTO terms VALUES (?, ?)", (term, json.dumps(val)))
            row = conn.execute("SELECT profile FROM terms WHERE term=?", (term,)).fetchone()
        return tuple(tuple(x) for x in json.loads(row[0]))

@functools.lru_cache(maxsize=24)
def _final_scores(region, term, profile, cls):
    ids = list(class_ids(cls))
    # Stable ability blended with weekly form. Stratified score percentiles
    # guarantee specified quantile anchors instead of drifting on random draws.
    ids.sort(key=lambda i: (stable_int("ability", region, i) / 2**64 * .76 +
                            stable_int("form", region, term, i) / 2**64 * .24))
    n = len(ids)
    return tuple((i, max(1, round(_curve(profile[cls-1], (rank+.5)/n))))
                 for rank, i in enumerate(ids))

def entries(region, term, profile, classes, progress):
    progress = min(1., max(0., progress))
    out = []
    for cls in classes:
        for i, final in _final_scores(region, term, profile, cls):
            activity = stable_int("activity", region, term, i) / 2**64
            # Different start times / play frequency; monotonic to final value.
            start = activity * .25
            if progress <= start:
                continue
            p = min(1., (progress-start)/(1-start))
            score = max(1, round(final * (.52 + .48 * p**(.5 + activity))))
            out.append({"term_id": term, "viewer_id": i, "team_class": cls, "best_point": score})
    return out
