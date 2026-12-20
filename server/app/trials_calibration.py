"""Versioned, region-local benchmark publication. No simulation on request threads."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from pathlib import Path
import tempfile
from datetime import datetime, timedelta

SCHEMA = 1
MODEL = "career-match-v1"
ARTIFACT = "team_trials_calibration.json"
MIN_TEAMS = 4
MIN_MATCHES = 8


def quantile(values, q):
    values = sorted(values)
    if not values or not 0 <= q <= 1:
        raise ValueError("invalid quantile")
    i = (len(values)-1)*q
    a, b = math.floor(i), math.ceil(i)
    return values[a] + (values[b]-values[a])*(i-a)


def select_scenario(rows, allowed, implemented, now):
    released = [r for r in rows if r["start_date"] <= now < r["end_date"]
                and r["id"] in allowed]
    if not released:
        raise ValueError("no released enabled scenario")
    newest = max(released, key=lambda r: (r["start_date"], r["id"]))
    if newest["id"] not in implemented:
        raise ValueError("latest enabled scenario is not implemented: %s" % newest["id"])
    return newest["id"]


def next_term(term):
    return int((datetime.strptime(str(term), "%Y%m%d") + timedelta(days=7)).strftime("%Y%m%d"))


def derive(samples):
    """Samples are independent complete teams, each with match scores.
    Lower-end half of entry teams by measured career rating: median of
    observed maxima; established cohort: 75th percentile of maxima.
    These are explicitly modeled anchors, not official observations."""
    anchors = []
    for cohort, q in (("entry", .25), ("established", .75)):
        teams = samples[cohort]
        if len(teams) < MIN_TEAMS:
            raise ValueError("too few independent teams: " + cohort)
        maxima = []
        for team in teams:
            scores = team["scores"]
            ranks = team["career_ratings"]
            if (len(ranks) != 15 or any(type(r) is not int or r <= 0 for r in ranks)
                    or len(scores) < MIN_MATCHES or
                    any(type(s) is not int or not 0 < s <= 100_000_000 for s in scores)):
                raise ValueError("invalid benchmark team")
            maxima.append((quantile(ranks,.5),max(scores)))
        if cohort=="entry":
            # Use actual measured lower-end trainees, not a rank label or
            # arbitrary score/rank conversion; avoid selecting solely on luck.
            lower=sorted(maxima)[:math.ceil(len(maxima)/2)]
            anchors.append(round(quantile([score for _,score in lower],.5)))
        else:
            anchors.append(round(quantile([score for _,score in maxima],q)))
    if not 0 < anchors[0] < anchors[1] <= 100_000_000:
        raise ValueError("non-monotone measured anchors; do not publish")
    if quantile([r for t in samples["entry"] for r in t["career_ratings"]], .5) >= quantile(
            [r for t in samples["established"] for r in t["career_ratings"]], .5):
        raise ValueError("career cohorts were not separated")
    return {"promotion_points": anchors[0], "retention_points": anchors[1]}


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_artifact(data_dir, region):
    try:
        doc = json.loads((Path(data_dir)/ARTIFACT).read_text(encoding="utf-8"))
        if (doc["schema"] != SCHEMA or doc["model"] != MODEL or
                doc["region"] != region or doc["source"] != "local_simulation" or
                type(doc["scenario_id"]) is not int or
                doc["anchors"] != derive(doc["samples"]) or
                next_term(doc["measured_term"]) != doc["effective_term"] or
                not isinstance(doc["fingerprint"], str) or
                re.fullmatch(r"[0-9a-f]{64}", doc["fingerprint"]) is None):
            return None
        return doc
    except (OSError, ValueError, TypeError, KeyError, OverflowError, AttributeError):
        return None


def reference_for(data_dir, region, term):
    doc = load_artifact(data_dir, region)
    if doc and doc["effective_term"] <= term:
        return doc["anchors"]
    # A new calibration staged for a future term must not hide the previous one.
    doc = load_previous(data_dir, region)
    return doc["anchors"] if doc and doc["effective_term"] <= term else None


def load_previous(data_dir, region):
    # Previous artifact stored in its own directory, same validation.
    return load_artifact(Path(data_dir)/"team_trials_calibration_previous", region)


def publish(data_dir, region, doc):
    data_dir = Path(data_dir)
    current = load_artifact(data_dir, region)
    # May recalibrate several times before next term. Preserve last ACTIVE artifact.
    if current and current["effective_term"] <= doc["measured_term"]:
        atomic_json(data_dir/"team_trials_calibration_previous"/ARTIFACT, current)
    atomic_json(data_dir/ARTIFACT, doc)


def fingerprint(parts):
    h = hashlib.sha256()
    for key, value in sorted(parts.items()):
        h.update(json.dumps([key, value], sort_keys=True, separators=(",", ":")).encode())
    return h.hexdigest()
