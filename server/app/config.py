"""
Hand-editable runtime knobs, read from client_config.json next to the server
package.

Kept in its own module (rather than in main) so both the dispatcher and patch.py
can read it without an import cycle. The file is re-read whenever its mtime
changes, so edits take effect by relaunching the GAME -- no server restart. A
missing or malformed file retains the last valid configuration when available.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from contextlib import contextmanager

from . import region

log = logging.getLogger("uma-server")

# Global keeps its historical server/client_config.json; any other region reads
# its own copy from its data dir, so no knob (servertime, resource_version,
# testing overrides) is ever shared between regions.
CONFIG_PATH = (
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "client_config.json")
    if region.PROCESS_REGION == "global"
    else str(region.data_dir() / "client_config.json"))

_cache: dict = {"mtime": None, "data": {}}
_other_caches: dict = {}
_lock = threading.RLock()


def _location():
    current = region.CURRENT_REGION.get()
    if current == region.PROCESS_REGION:
        # Keep the existing public CONFIG_PATH and invalidation hook used
        # by the admin worker, including explicit overrides in tests.
        return CONFIG_PATH, _cache
    if current == "global":
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "client_config.json")
    else:
        path = str(region.data_dir() / "client_config.json")
    return path, _other_caches.setdefault(current, {"mtime": None, "data": {}})
@contextmanager
def use_request_resource_version(headers):
    """Compatibility no-op: request headers must never change server RES-VER."""
    yield None


def resource_version(default: str) -> str:
    """Return the server's configured resource version, never the client's header.

    RES-VER in an incoming request describes the client's installed resources;
    it is not an authoritative value for what this server should advertise.
    """
    return str(get("resource_version", default))


def load() -> dict:
    with _lock:
        path, cache = _location()
        if cache.get("path") != path:
            cache.update(path=path, mtime=None, data={})
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        except OSError:
            # A temporarily absent file must not roll a running service back
            # to an old built-in resource version.
            return dict(cache["data"])
        if cache["mtime"] != stamp:
            try:
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
                if not isinstance(data, dict):
                    raise ValueError("configuration must be a JSON object")
                # Once an explicit version has been loaded, reject a malformed
                # or accidentally truncated replacement rather than advertise
                # the compiled fallback to a connected client.
                if "resource_version" in cache["data"] or "resource_version" in data:
                    version = data.get("resource_version")
                    if not isinstance(version, str) or not version.strip():
                        raise ValueError("invalid resource_version")
                cache["data"] = data
                log.info("client_config.json reloaded (%d keys)", len(data))
            except (OSError, ValueError, UnicodeError):
                log.warning("client_config.json unreadable; keeping last valid configuration")
            cache["mtime"] = stamp
        return dict(cache["data"])


def get(key: str, default=None):
    """Config value, or `default` when unset/null."""
    value = load().get(key)
    return default if value is None else value


def get_int(key: str, default: int) -> int:
    try:
        return int(get(key, default))
    except (TypeError, ValueError):
        log.warning("client_config.json %s is not an integer; using %s", key, default)
        return default


def get_float(key: str):
    """Config value as a float, or None when unset/null/not a number. For the
    career tuning multipliers, where None means the real formula decides."""
    value = load().get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        log.warning("client_config.json %s is not a number: %r", key, value)
        return None
