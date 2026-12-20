"""Opt-in, read-only diagnostics of selected local Home response metadata.

Never record complete responses, request bodies, headers, account identifiers,
session identifiers, player names, formations or individual veteran records.
No protocol, menu availability or notification behavior is changed.
"""
from __future__ import annotations

import logging
import os
import re

from . import region, state

log = logging.getLogger("uma-server")
_ENDPOINTS = frozenset({
    "load/index", "live_theater/index", "campaign_walking/index",
    "const_walking/index", "transfer/index", "transfer/detail",
})
_LIMIT = 128
_TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\Z")
_WALKING = ("walking_gauge", "today_walking_num", "show_login_bonus",
            "show_tips", "resume_state", "is_received_daily_ticket",
            "is_received_daily_walking_ticket", "const_walking_login_time")
_DETAIL = ("transfer_detail_id", "exists_trained_chara", "remaining_num")
_CHECK = ("type", "last_checked_time")


def _number(value):
    return value if type(value) is int and -(2**63) <= value < 2**63 else None


def _scalar(value):
    if type(value) is bool:
        return value
    if isinstance(value, str) and len(value) == 19 and _TIMESTAMP.fullmatch(value):
        return value
    return _number(value)


def _fields(obj, keys):
    if not isinstance(obj, dict):
        return None
    return {key: _scalar(obj[key]) for key in keys if key in obj}


def _rows(value, fields):
    if not isinstance(value, list):
        return None
    return {"count": len(value), "rows": [_fields(row, fields) for row in value[:_LIMIT]],
            "truncated": len(value) > _LIMIT}


def _count(value):
    return len(value) if isinstance(value, list) else None


def _transfer(value, id_key, row_key):
    if not isinstance(value, dict):
        return None
    result = _fields(value, (id_key,))
    if row_key in value:
        result[row_key] = _rows(value[row_key], _DETAIL)
    return result


def summarize(endpoint, response):
    """Select existing fields; absent keys stay absent and null stays null."""
    headers = response.get("data_headers")
    if not isinstance(headers, dict):
        return {"result_code": None}
    result = _fields(headers, ("result_code", "servertime"))
    if headers.get("result_code") != 1:
        return result
    data = response.get("data")
    if not isinstance(data, dict):
        return result

    if endpoint == "load/index":
        if "user_last_checked_time_list" in data:
            result["user_last_checked_time_list"] = _rows(data["user_last_checked_time_list"], _CHECK)
        if "menu_badge_info" in data:
            result["menu_badge_info"] = _fields(data["menu_badge_info"], ("new_gacha_flag",))
        if "music_list" in data:
            songs = data["music_list"]
            result["music_list_count"] = _count(songs)
            if isinstance(songs, list):
                # Only a time range, not the song titles, IDs or ownership list.
                dates = [_scalar(row.get("acquisition_time")) for row in songs if isinstance(row, dict)]
                dates = [d for d in dates if isinstance(d, str)]
                result["music_acquisition_time_min"] = min(dates, default=None)
                result["music_acquisition_time_max"] = max(dates, default=None)
        if "campaign_walking_load_info" in data:
            result["campaign_walking_load_info"] = _fields(data["campaign_walking_load_info"], _WALKING)
        result.update(_fields(data, ("is_received_daily_walking_ticket", "const_walking_login_time")))
        for key, id_key, row_key in (
            ("transfer_event_info", "transfer_event_id", "transfer_event_home_detail_info"),
            ("transfer_rotation_info", "transfer_rotation_id", "transfer_rotation_home_detail_info"),
        ):
            if key in data:
                result[key] = _transfer(data[key], id_key, row_key)
    elif endpoint == "live_theater/index":
        result.update(_fields(data, ("live_theater_last_checked_time",)))
        if "live_theater_save_info_array" in data:
            result["live_theater_save_info_count"] = _count(data["live_theater_save_info_array"])
    elif endpoint in ("campaign_walking/index", "const_walking/index"):
        result.update(_fields(data, _WALKING))
        for key in ("walking_reward_info", "chara_walking_act_array"):
            if key in data:
                result[key + "_count"] = _count(data[key])
        acts = data.get("chara_walking_act_array")
        if isinstance(acts, list):
            result["walking_new_flag_count"] = sum(
                1 for row in acts if isinstance(row, dict) and row.get("new_flag") == 1)
    elif endpoint == "transfer/index":
        result.update(_transfer(data, "transfer_event_id", "transfer_event_detail_array"))
    elif endpoint == "transfer/detail":
        if "transfer_event_reward_info" in data:
            result["transfer_event_reward_info_count"] = _count(data["transfer_event_reward_info"])
    return result


def observe(endpoint_path, response):
    """Log the final local response immediately before serialization.

    The single optional state lookup is read-only and uses the existing
    regional state connection. No account identifier is included in the log.
    """
    endpoint = endpoint_path.strip("/").removeprefix("umamusume/")
    if endpoint not in _ENDPOINTS or os.environ.get("UMA_HOME_NOTICE_DIAGNOSTICS") != "1":
        return
    try:
        summary = summarize(endpoint, response)
        if summary.get("result_code") == 1 and endpoint in ("load/index", "live_theater/index"):
            viewer = (response.get("data_headers") or {}).get("viewer_id")
            if type(viewer) is int and viewer > 0:
                try:
                    summary["local_concert_last_checked_time"] = _number(
                        state.load_lazy_key(viewer, "live_theater_last_checked_time"))
                except Exception:
                    summary["local_concert_check_unavailable"] = True
        log.info("[HOME NOTICE] region=%s endpoint=%s summary=%s",
                 region.CURRENT_REGION.get(), endpoint, summary)
    except Exception:
        # Diagnostic failure cannot prevent sending the normal response.
        log.warning("[HOME NOTICE] diagnostic unavailable")
