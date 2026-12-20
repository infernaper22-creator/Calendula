"""
Global entry point: the Global wire transport (app/crypto.py) around the
shared request pipeline (app/dispatch.py). JP's entry point is app/jp/server.py.

Run with:
    uvicorn app.main:app --reload --port 8080
"""

from __future__ import annotations

import asyncio
import logging
import logging.handlers
import os
from pathlib import Path

from fastapi import FastAPI, Request, Response

from . import crypto
from . import config as runtime_config
from . import dispatch as pipeline
from . import region
from .admin_lifecycle import lifespan

# This is the GLOBAL server. JP runs as its own process with its own data
# (app/jp/server.py, `./start-server.sh --region jp`); see app/region.py.
if region.PROCESS_REGION != "global":
    raise RuntimeError("app.main is the Global server; JP is app.jp.server")

# Normal operation: no DEBUG output unless explicitly requested.
_LOG_DIR = Path(__file__).resolve().parents[1] / "logs"
_LOG_DIR.mkdir(exist_ok=True)
_file_handler = logging.handlers.RotatingFileHandler(
    _LOG_DIR / "server.log", maxBytes=20_000_000, backupCount=3, encoding="utf-8")
_level = os.environ.get("UMA_LOG_LEVEL", "INFO").upper()
_file_handler.setLevel(_level)
_file_handler.setFormatter(logging.Formatter(
    "%(asctime)s %(levelname)-7s %(name)s | %(message)s"))
logging.basicConfig(level=_level,
                    handlers=[logging.StreamHandler(), _file_handler])
logging.getLogger().handlers[0].setLevel(
    os.environ.get("UMA_LOG_LEVEL", "INFO").upper())
log = logging.getLogger("uma-server")

app = FastAPI(title="Umamusume private server (dev)", lifespan=lifespan)
from . import custom_support, custom_support_http
app.include_router(custom_support_http.router)


@app.post("/{endpoint_path:path}")
async def dispatch(endpoint_path: str, request: Request):
    raw = await request.body()
    headers = dict(request.headers)
    decoded = await asyncio.to_thread(crypto.decode_request, raw, headers)
    from . import idle_jobs
    if not await idle_jobs.wait_for_result(endpoint_path, decoded.payload, decoded.sid, decoded.udid_raw,
                                           disconnected=request.is_disconnected):
        return Response(status_code=204)  # socket already gone; no SID rotation or game response
    body = await asyncio.to_thread(_process, endpoint_path, headers, decoded)
    return Response(content=body, media_type="application/x-msgpack; charset=utf-8")


def _process(endpoint_path, headers, decoded):
    # Hachimi has already redirected this request to the private server. Read
    # the RES-VER header the client itself sent; never make a version probe to
    # the official server. This also takes effect before tool/start_session is
    # dispatched, when the client includes the header on that first request.
    with runtime_config.use_request_resource_version(headers):
        with custom_support.request_context(headers, decoded.payload):
            patched = custom_support.project(
                pipeline.handle_decoded(endpoint_path, decoded.payload, decoded.sid or None,
                                        udid_raw=decoded.udid_raw)
            )
            from . import trainer_notes_experiment
            trainer_notes_experiment.observe(endpoint_path, patched, headers)
            from . import home_notice_diagnostics
            home_notice_diagnostics.observe(endpoint_path, patched)
            body = crypto.encode_response(patched, decoded.udid_raw)
    return body
