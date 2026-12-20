"""Durable per-profile independent training queue.

The run marker and initial Career are the job record/checkpoint. Simulation
writes only to isolated rows; completion publishes a single SQLite transaction.
A restart replays from the checkpoint, never from partially granted rewards.
"""
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
import asyncio
import json
import logging
import threading
import time

from . import accounts, config, custom_support, region, state

KEY = "idle_single_mode_run"
MONITOR = "idle_job_monitor"
DEFERRED_RESULT = ContextVar("deferred_idle_result", default=False)
log = logging.getLogger("uma-server")
_guard = threading.Lock()
_pool = None
_pending = {}
_stopping = False


class _Interrupted(Exception):
    """Server is stopping; replay the durable checkpoint on startup."""


def _run(rows):
    return json.loads(rows.get(KEY, "null")) or {}


def active(run):
    return bool(run and run.get("simulation_active") and not run.get("simulation_complete")
                and not run.get("simulation_failed"))


def _update(viewer, job_id, **fields):
    # Separate progress row never becomes part of the simulated write set.
    with state.live_state(), accounts.viewer_lock(viewer):
        baseline = state.snapshot_rows(viewer)
        run = _run(baseline)
        if not active(run) or run.get("job_id") != job_id:
            return False
        staged = dict(baseline)
        staged[MONITOR] = json.dumps(dict(job_id=job_id, updated_at=time.time(), **fields))
        return not state.commit_rows(viewer, baseline, staged, protect=(KEY,))


def _fail(viewer, job_id, message):
    with accounts.viewer_lock(viewer):
        baseline = state.snapshot_rows(viewer)
        run = _run(baseline)
        if not active(run) or run.get("job_id") != job_id:
            return
        run.update(simulation_active=False, simulation_failed=True, simulation_complete=False,
                   simulation_error=str(message)[:500])
        staged = dict(baseline, **{KEY: json.dumps(run)})
        state.commit_rows(viewer, baseline, staged, protect=(KEY,))


def can_accept():
    limit = max(1, min(512, config.get_int("idle_training_queue_limit", 64)))
    return sum(active(run) for run in state.all_states_for_key(KEY).values()) < limit


def _worker(reg, viewer, job_id):
    from .handlers import idle_single_mode as idle, single_mode_team as smt
    with region.use_region(reg):
        try:
            # Snapshot only after the start request releases its viewer lock.
            with accounts.viewer_lock(viewer):
                initial = state.snapshot_rows(viewer)
            run = _run(initial)
            if not active(run) or run.get("job_id") != job_id:
                return
            if run.get("job_viewer") != str(viewer) or run.get("job_region") != reg:
                raise RuntimeError("Independent training checkpoint belongs to a different profile or region")
            pack = run.get("master_pack") or ""
            if pack and (not custom_support.manifest(pack) or
                         not (custom_support.root() / "packs" / pack / "master.mdb").is_file()):
                raise RuntimeError("Pinned master pack is unavailable")
            from . import master_data
            def base_identity():
                p = master_data.MASTER_MDB_PATH
                st = p.stat()
                return [st.st_size, st.st_mtime_ns]
            if not pack and run.get("base_master") != base_identity():
                raise RuntimeError("Base master changed since independent training began")
            protected = set(smt.career_state_keys()) | {KEY}
            # Career edits/cancellation invalidate the checkpoint; unrelated
            # inventory edits can cause a bounded fresh replay instead.
            baseline = initial
            for attempt in range(3):
                if _stopping:
                    raise _Interrupted()
                if not _update(viewer, job_id, status="running", attempt=attempt+1, turn=1, actions=0):
                    return
                last = 0.0
                def progress(turn, actions):
                    nonlocal last
                    if _stopping:
                        raise _Interrupted()
                    now = time.monotonic()
                    if now-last >= 0.8:
                        if not _update(viewer, job_id, status="running", attempt=attempt+1,
                                       turn=turn, actions=actions):
                            raise RuntimeError("Independent training cancelled")
                        last = now
                with custom_support.use_pack(pack), state.isolated(viewer, baseline) as staged:
                    # Reward delta is measured from the real pre-simulation
                    # account, excluding concurrent mail/shop grants.
                    full = state.get_state(viewer)
                    marker = full[KEY]
                    marker["account_reward_snapshot"] = idle._account_reward_snapshot(viewer)
                    full[KEY] = marker
                    state.save_state(viewer, full)
                    idle._simulate_and_finish(viewer, marker.get("start_info") or {}, progress)
                if _stopping:
                    raise _Interrupted()
                if not pack and run.get("base_master") != base_identity():
                    raise RuntimeError("Base master changed during independent training")
                with accounts.viewer_lock(viewer):
                    conflicts = state.commit_rows(viewer, baseline, staged, protect=protected)
                    if not conflicts:
                        return
                    latest = state.snapshot_rows(viewer)
                if conflicts & protected or "__deleted_viewer__" in conflicts:
                    raise RuntimeError("Independent Career checkpoint changed; result discarded")
                baseline = latest
                if any(baseline.get(k) != initial.get(k) for k in protected):
                    raise RuntimeError("Independent Career checkpoint changed; result discarded")
            raise RuntimeError("Concurrent account edits prevented a safe training commit")
        except _Interrupted:
            _update(viewer, job_id, status="queued", turn=1, actions=0)
        except Exception as exc:
            log.exception("Independent training failed region=%s viewer=%s job=%s", reg, viewer, job_id)
            _fail(viewer, job_id, exc)
        finally:
            custom_support.close_connections()
            from . import master_data
            master_data.close_connection()


def _finished(key, future):
    with _guard:
        if _pending.get(key) is future:
            _pending.pop(key, None)


def submit(viewer, job_id):
    global _pool
    key = (region.CURRENT_REGION.get(), str(viewer), job_id)
    with _guard:
        if _stopping or key in _pending:
            return
        if _pool is None:
            workers = max(1, min(8, config.get_int("idle_training_workers", 2)))
            _pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="idle-training")
        future = _pool.submit(_worker, *key)
        _pending[key] = future
    # callback outside lock: Future may already have completed.
    future.add_done_callback(lambda f: _finished(key, f))


def resume():
    """Only the current server region; called before accepting requests."""
    for viewer, run in state.all_states_for_key(KEY).items():
        if not active(run):
            continue
        if run.get("job_id"):
            _update(viewer, run["job_id"], status="queued", turn=1, actions=0)
            submit(viewer, run["job_id"])
        else:
            # Legacy workers did write each turn. Replaying could grant twice.
            _fail(viewer, None, "Interrupted legacy training (partial state retained; do not replay)")


def shutdown():
    global _pool, _stopping
    with _guard:
        _stopping = True
        pool = _pool
    if pool:
        pool.shutdown(wait=True, cancel_futures=True)
    with _guard:
        _pool = None
        _pending.clear()
        _stopping = False


def guard(endpoint, payload):
    """No interactive Career mutations during a queued/active independent run."""
    from .result_codes import refuse
    family, _, action = endpoint.partition("/")
    if not family.startswith("single_mode"):
        return None
    if action == "finish" and payload.get("is_force_delete") is True:
        return None  # deletion invalidates the job checkpoint before its CAS commit
    if action in {"load"}:
        # Relogin may load the Career. Serve the published checkpoint, not
        # simulated intermediate turns; use isolated read-only handler below.
        return None
    if active(state.load_lazy_key(payload.get("viewer_id"), KEY)):
        return refuse()
    return None


async def wait_for_result(endpoint, payload, sid, udid_raw=None, *, disconnected=None):
    """Await a due job outside session routing, viewer lock and event loop.
    No SID changes or invented protocol response; normal dispatch reauthenticates."""
    DEFERRED_RESULT.set(False)
    endpoint = endpoint.strip("/").removeprefix("umamusume/")
    if endpoint not in {"idle_single_mode/end", "idle_single_mode/result", "idle_single_mode/check_progress_log"}:
        return True
    from . import profile_sessions
    deadline = time.monotonic() + max(0, min(30, config.get_int("idle_training_end_wait_seconds", 10)))
    def pending():
        viewer = profile_sessions.waiting_target(payload, sid, udid_raw)
        if viewer is None:
            return False
        run = state.load_lazy_key(viewer, KEY)
        return active(run) and time.time() >= float(run.get("ready_at") or 0)-2
    while time.monotonic() < deadline and await asyncio.to_thread(pending):
        DEFERRED_RESULT.set(True)
        if disconnected and await disconnected():
            return False
        await asyncio.sleep(0.1)
    return not (disconnected and await disconnected())
