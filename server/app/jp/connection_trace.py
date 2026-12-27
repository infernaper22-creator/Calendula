"""Opt-in, redacted server-side HTTP arrival diagnostics; no game data."""
from __future__ import annotations

import itertools
import logging
import os
import time

log = logging.getLogger("uma-server")
_ids = itertools.count(1)


def enabled() -> bool:
    """Enable only for the existing JP server process, not Global."""
    return (os.environ.get("UMA_REGION", "").strip().lower() == "jp"
            and os.environ.get("UMA_JP_CONNECTION_TRACE", "").strip().lower() in {"1", "true", "yes", "on"})


def arming_event(stage: str, kind: str, status: int = 0) -> None:
    """Record fixed, allowlisted side-channel metadata, never URL or query."""
    if enabled() and stage in {"arrival", "response"} and kind in {"arm", "log", "other"}:
        log.info("JP-CONNECTION arming %s kind=%s status=%d", stage, kind, status)


def arming_kind(path: str) -> str:
    """Classify a path without retaining or exposing its query string."""
    route = path.partition("?")[0]
    return "arm" if route == "/arm" else "log" if route == "/log" else "other"


class ArrivalMiddleware:
    """Observe HTTP arrivals and responses after TLS and before application routing."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        identifier = next(_ids)
        method = scope.get("method")
        method = method if method in {"GET", "POST", "HEAD", "OPTIONS"} else "OTHER"
        started = time.monotonic()
        status = 0
        log.info("JP-CONNECTION https arrival id=%d method=%s", identifier, method)

        async def observed_send(message):
            nonlocal status
            await send(message)
            if message["type"] == "http.response.start":
                status = message["status"]
                log.info("JP-CONNECTION https response id=%d status=%d elapsed_ms=%d",
                         identifier, status, round((time.monotonic() - started) * 1000))

        try:
            await self.app(scope, receive, observed_send)
        finally:
            log.info("JP-CONNECTION https end id=%d status=%d elapsed_ms=%d",
                     identifier, status, round((time.monotonic() - started) * 1000))
