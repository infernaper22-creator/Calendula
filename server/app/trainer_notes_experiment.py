"""Response-only login metadata: Global Trainer Notes A/B and automatic JP sync.

No account state, ownership or profile unlocks are written here.
"""
from __future__ import annotations

import hashlib
import logging

from . import config, region

log = logging.getLogger("uma-server")
_MODES = ("baseline", "a", "b", "ab")
_ENDPOINTS = ("tool/start_session", "load/index", "note/index",
              "note/trainer_note", "note/get_new_chara_data")


def mode() -> str:
    value = config.get("trainer_notes_experiment", "ab")
    return value if value in _MODES else "baseline"


def _successful(response):
    return ((response.get("data_headers") or {}).get("result_code") == 1
            and isinstance(response.get("data"), dict))


def apply(endpoint: str, response: dict, resource_version) -> dict:
    """Refresh JP login metadata; preserve the Global A/B selection."""
    current = region.CURRENT_REGION.get()
    if current not in ("global", "jp") or endpoint != "load/index" or not _successful(response):
        return response
    selected = "ab" if current == "jp" else mode()
    if selected == "baseline":
        return response
    data = dict(response["data"])
    if "a" in selected:
        version = config.get("resource_version") if current == "jp" else str(resource_version())
        if current == "global" or (isinstance(version, str) and version.strip()):
            data["res_version"] = version
    if "b" in selected:
        from .handlers import note_archive
        try:
            data["release_card_array"] = note_archive._release_card_array()
        except Exception:
            log.warning("[TRAINER NOTES] release catalogue unavailable; retaining previous login list")
    return dict(response, data=data)


def _version(value):
    value = str(value)
    return value if value.isascii() and value.isdecimal() and len(value) <= 16 else None


def observe(endpoint_path: str, response: dict, headers: dict) -> None:
    """Log aggregate wire metadata only (no account/device/session data)."""
    endpoint = endpoint_path.strip("/").removeprefix("umamusume/")
    if (endpoint not in _ENDPOINTS or region.CURRENT_REGION.get() != "global"
            or config.get("trainer_notes_diagnostics", False) is not True):
        return
    try:
        if not _successful(response):
            return
        data = response["data"]
        counts = {key: len(data[key]) for key in
                  ("release_card_array", "chara_list", "card_list", "support_card_list",
                   "chara_profile_array", "new_chara_profile_array", "update_user_chara_array")
                  if isinstance(data.get(key), list)}
        ids = data.get("release_card_array")
        digest = (hashlib.sha256(",".join(map(str, sorted(ids))).encode()).hexdigest()[:16]
                  if isinstance(ids, list) and all(type(v) is int for v in ids) else None)
        profiles = data.get("chara_profile_array")
        distinct = (len({x["chara_id"] for x in profiles if isinstance(x, dict)
                         and type(x.get("chara_id")) is int})
                    if isinstance(profiles, list) else None)
        log.info("[TRAINER NOTES] mode=%s endpoint=%s client_res=%s resource_version=%s "
                 "res_version=%s counts=%s release_hash=%s profile_characters=%s",
                 mode(), endpoint, _version(headers.get("res-ver")),
                 _version(data.get("resource_version")), _version(data.get("res_version")),
                 counts, digest, distinct)
    except Exception:
        log.warning("[TRAINER NOTES] diagnostic unavailable")
