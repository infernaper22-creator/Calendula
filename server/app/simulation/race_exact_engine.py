"""race_exact_rs adapter (Global exact; JP experimental, region="jp"). Raw wire snapshots bypass legacy post-processing."""
from __future__ import annotations

import atexit
import base64
import gzip
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import threading

from .. import master_data, region
from .scenario_format import HorseResult, encode_result

_SERVER = Path(__file__).resolve().parents[2]
_TABLES = (
    "skill_data", "skill_level_value", "race_proper_distance_rate",
    "race_proper_ground_rate", "race_proper_runningstyle_rate", "race_motivation_rate",
    "race_course_set_status", "race_single_mode_team_status", "race_track",
    "race_course_set", "race", "race_instance",
)
_proc = None
_proc_region = None
_proc_pack = None
_work_dir = None
_pid = os.getpid()
_lock = threading.Lock()


@master_data.context_cache(maxsize=4096)
def _is_unique(skill_id):
    row = master_data.query_one("SELECT rarity FROM skill_data WHERE id=?", (skill_id,))
    return bool(row and row["rarity"] in (3, 4, 5))


def _close_worker():
    global _proc, _work_dir
    if _pid != os.getpid():
        return
    proc, _proc = _proc, None
    work_dir, _work_dir = _work_dir, None
    try:
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
            finally:
                for stream in (proc.stdin, proc.stdout):
                    if stream is not None:
                        try:
                            stream.close()
                        except (OSError, ValueError):
                            pass
    finally:
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)


atexit.register(_close_worker)


def _worker():
    global _proc, _proc_region, _proc_pack, _work_dir
    from .. import custom_support
    current = region.CURRENT_REGION.get()
    pack = custom_support.CURRENT_PACK.get()
    if _proc is not None and _proc.poll() is None and _proc_region == current and _proc_pack == pack:
        return _proc
    _close_worker()
    _proc_region = current
    _proc_pack = pack
    executable = Path(os.environ.get("UMA_RACE_EXACT_RS_EXE") or
                      _SERVER / "race_exact_rs/target/release" /
                      ("race_exact_rs.exe" if os.name == "nt" else "race_exact_rs"))
    assets = Path(os.environ.get("UMA_RACE_EXACT_ASSETS") or
                  _SERVER / ("data/race_param_define.json" if current == "jp"
                            else "data/race_param_define_global.json"))
    _work_dir = tempfile.mkdtemp(prefix=f"uma-{current}-race-")
    try:
        master = Path(_work_dir) / "master.json"
        master.write_text(json.dumps({table: [dict(row) for row in master_data.query(
            f'SELECT * FROM "{table}"')] for table in _TABLES}), encoding="utf-8")
        # Research switches and interventions must never affect live races.
        env = {key: value for key, value in os.environ.items() if not key.startswith("RX_")}
        _proc = subprocess.Popen(
            [str(executable), "serve", "--master", str(master), "--assets", str(assets)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", env=env,
        )
    except BaseException:
        _close_worker()
        raise
    return _proc


def _validate_reply(result, race_input):
    """Reject incomplete/mismatched transport replies before handlers see them."""
    if not isinstance(result, dict):
        raise ValueError("worker response is not an object")
    if "error" in result:
        return  # a valid application error, not a broken transport
    n = len(race_input["horses"])
    if result.get("runner_count") != n:
        raise ValueError("worker runner count mismatch")
    for key in ("frames", "results", "events"):
        if not isinstance(result.get(key), list):
            raise ValueError(f"worker response missing {key}")
    if len(result["results"]) != n or not result["frames"]:
        raise ValueError("worker returned incomplete race")
    if any(not isinstance(f, dict) or not isinstance(f.get("horses"), list)
           or len(f["horses"]) != n for f in result["frames"]):
        raise ValueError("worker frame runner count mismatch")
    if "diagnostics" not in result or "version" not in result or "distance_diff_max" not in result:
        raise ValueError("worker response missing metadata")
    provenance = result.get("provenance")
    if provenance is not None:
        if not isinstance(provenance, dict):
            raise ValueError("worker response invalid provenance")
        for key in ("region", "seed"):
            if key in race_input and provenance.get(key) != race_input[key]:
                raise ValueError(f"worker response {key} mismatch")


def run_input(race_input: dict) -> dict:
    """One seeded race; discard broken transport and retry with identical input."""
    global _pid, _proc, _work_dir, _lock
    if _pid != os.getpid():
        # A process-pool child gets its own worker; never kill the parent's worker.
        for stream in ((_proc.stdin, _proc.stdout) if _proc is not None else ()):
            stream.close()
        _pid, _proc, _work_dir, _lock = os.getpid(), None, None, threading.Lock()
    payload = json.dumps(race_input, allow_nan=False)
    last_error = None
    with _lock:
        for _ in range(2):
            proc = _worker()
            timeout = max(30.0, 0.002 * len(race_input["horses"]) ** 2)
            watchdog = threading.Timer(timeout, proc.kill)
            watchdog.daemon = True
            watchdog.start()
            try:
                proc.stdin.write(payload + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
                if not line:
                    raise ValueError("worker produced no output")
                result = json.loads(line)
                _validate_reply(result, race_input)
            except (OSError, ValueError) as exc:
                last_error = exc
                result = None
            finally:
                watchdog.cancel()
                watchdog.join()
            if result is None:
                _close_worker()
                continue
            if "error" in result:
                raise RuntimeError(f"race_exact_rs: {result['error']}")
            return result
    raise RuntimeError(f"race_exact_rs worker failed twice: {last_error}") from last_error


def build_input(horses, course_set_id, ground, weather, season, seed, gates,
                single_mode=False, race_context=None):
    context = dict(race_context or {})
    instance_id = context.get("race_instance_id")
    if instance_id:
        instance = master_data.query_one("SELECT * FROM race_instance WHERE id=?", (instance_id,))
        race = master_data.query_one("SELECT * FROM race WHERE id=?", (instance["race_id"],)) if instance else None
    else:
        race = master_data.query_one("SELECT * FROM race WHERE course_set=? ORDER BY id LIMIT 1", (course_set_id,))
        instance = master_data.query_one("SELECT * FROM race_instance WHERE race_id=? ORDER BY id LIMIT 1", (race["id"],)) if race else None
    if race is None or instance is None or race["course_set"] != course_set_id:
        raise ValueError(f"Cannot resolve exact race metadata for course {course_set_id}")
    gate_to_original = sorted(range(len(horses)), key=lambda i: gates[i])
    popularity = sorted(range(len(horses)), key=lambda i: (-horses[i].get("speed", 0), i))
    prepared = []
    for rank, i in enumerate(gate_to_original):
        h = dict(horses[i])
        h["frame_order"] = rank + 1
        for name, alias in (("speed", "speed"), ("stamina", "stamina"), ("pow", "power"), ("guts", "guts"), ("wiz", "wisdom")):
            h[name] = int(h.get(name, h.get(alias, 1)) or 1)
        for name in ("proper_distance_short", "proper_distance_mile", "proper_distance_middle", "proper_distance_long",
                     "proper_running_style_nige", "proper_running_style_senko", "proper_running_style_sashi", "proper_running_style_oikomi",
                     "proper_ground_turf", "proper_ground_dirt"):
            # Zero is an explicit master aptitude, not a missing value.
            # Keep the existing default only for absent/null fields.
            value = h.get(name)
            h[name] = 7 if value is None else int(value)
        h["running_style"] = int(h.get("running_style") or 2)
        h["motivation"] = int(h.get("motivation") or 3)
        h["chara_id"] = int(h.get("chara_id") or (h.get("card_id") or 0) // 100)
        v = (h["viewer_id"] or 0) if "viewer_id" in h else int(h.get("is_viewer", i == 0))
        # The engine reads it as a zero/nonzero player marker only. A career-made
        # roster record carries patch.py's "<redacted>" wire placeholder, which it
        # rejected: Team Trials with a self-trained member raised on start.
        h["viewer_id"] = int(v) if isinstance(v, int) or str(v).isdigit() else 1
        h["popularity"] = int(h.get("popularity") or popularity.index(i) + 1)
        h["skill_array"] = [{"skill_id": int(sk["skill_id"]), "level": int(sk.get("level") or 1)} for sk in h.get("skill_array") or []]
        prepared.append(h)
    return {
        "replay_sha": "live", "logged_seed": seed, "seed": seed, "seed_mode": "logged",
        "region": "jp" if region.CURRENT_REGION.get() == "jp" else "global", "race_type": int(context.get("race_type", 6 if single_mode else 9)),
        "race_instance_id": instance["id"], "race_id": race["id"], "course_set": course_set_id,
        "season": season, "weather": weather, "ground_condition": ground, "horses": prepared,
    }, gate_to_original


def _horse_distance_at(frames, horse, t):
    if horse < 0 or not frames or t <= 0:
        return 0.0
    best = min(frames, key=lambda f: abs(f["t"] - t))
    hs = best["horses"]
    return float(hs[horse]["distance"]) if horse < len(hs) else 0.0


def encode_snapshot(snapshot):
    """Encode already-quantized fields and ordered raw event parameters unchanged."""
    n = snapshot["runner_count"]
    # JP's v100000005 drops the header's result size and instead lists one size
    # per horse before the results, each 39 bytes: the 31-byte record plus
    # RunUpTimeRaw and an empty NoActivateSkillArray (both zero in real captures).
    jp = snapshot["version"] >= 100000005
    if jp:
        out = bytearray(struct.pack("<iifiiiii", 4, snapshot["version"],
            snapshot["distance_diff_max"], n, 12, 0, len(snapshot["frames"]), 4 + 12 * n))
    else:
        out = bytearray(struct.pack("<iifiiiiii", 4, snapshot["version"],
            snapshot["distance_diff_max"], n, 12, 31, 0, len(snapshot["frames"]), 4 + 12 * n))
    for frame in snapshot["frames"]:
        out.extend(struct.pack("<f", frame["t"]))
        for h in frame["horses"]:
            # Fields past 18 runners can exceed the client's int16 lane/speed/hp encoding; clamp.
            out.extend(struct.pack("<fhhhbb", h["distance"], *(max(-32768, min(32767, h[k])) for k in ("lane", "speed", "hp")),
                                   max(-128, min(127, h["tempt"])), max(-128, min(127, h["block"]))))
    out.extend(struct.pack("<i", 0))
    if jp:
        out.extend(struct.pack(f"<{n}i", *[39] * n))
    for r in snapshot["results"]:
        out.extend(encode_result(HorseResult(r["order"], r["time"], r["diff"], r["delay"],
            r["guts_order"], r["wiz_order"], r["last_spurt"], r["style"], r["defeat"], r["raw_time"])))
        if jp:
            out.extend(struct.pack("<fi", 0.0, 0))
    out.extend(struct.pack("<ii", 0, len(snapshot["events"])))
    for e in snapshot["events"]:
        # int32 wire params; wrap anything a >32-runner field pushes past that (bit patterns).
        params = [(int(v) + 2**31) % 2**32 - 2**31 for v in e["params"]]
        if not jp:
            out.extend(struct.pack(f"<hfBB{len(params)}i", 6 + 4 * len(params), e["t"], e["type"], len(params), *params))
            continue
        # JP: skill events carry 9 params (zero tail in captures), and every
        # record ends with a flag byte (always 1) and two floats -- the
        # acting horse's distance in captures (0 at t=0); we send its distance.
        if e["type"] == 3:
            params = (params + [0] * 9)[:9]
        dist = _horse_distance_at(snapshot["frames"], params[0] if params else -1, e["t"])
        out.extend(struct.pack(f"<hfBB{len(params)}iBff", 15 + 4 * len(params), e["t"], e["type"], len(params),
                               *params, 1, dist, dist))
    return base64.b64encode(gzip.compress(out)).decode("ascii")


def adapt_result(snapshot, seed, course_set_id, gates, gate_to_original, horses):
    """Keep wire order for playback; expose original horse order to existing handlers."""
    n = len(horses)
    if (len(gate_to_original) != n
            or any(type(i) is not int for i in gate_to_original)
            or set(gate_to_original) != set(range(n))):
        raise ValueError("runner mapping must be a permutation")

    def original_index(index):
        # Python negative indexes alias another runner instead of failing.
        # Reject malformed references instead of attributing effects to them.
        if type(index) is not int or not 0 <= index < n:
            raise ValueError(f"invalid runner reference: {index!r}")
        return gate_to_original[index]

    frames = []
    for frame in snapshot["frames"]:
        runners = [None] * n
        for wire, h in enumerate(frame["horses"]):
            runners[gate_to_original[wire]] = {"pos": h["distance"], "speed": h["speed"] / 100,
                "lane": h["lane"] / 10000, "hp": h["hp"], "tempt": h["tempt"],
                "block": original_index(h["block"]) if h["block"] >= 0 else -1}
        frames.append({"t": frame["t"], "horses": runners})
    results = [None] * n
    for wire, r in enumerate(snapshot["results"]):
        results[gate_to_original[wire]] = {"finishOrder": r["order"], "finishTime": r["time"],
            "finishTimeRaw": r["raw_time"], "finishTimeDisplay": r["time"], "finishDiffDisplay": r["diff"],
            "startDelayTime": r["delay"], "gutsOrder": r["guts_order"], "wizOrder": r["wiz_order"],
            "lastSpurtStartDistance": r["last_spurt"], "runningStyle": r["style"], "defeat": r["defeat"]}
    skills, events = [], []
    for e in snapshot["events"]:
        if e["type"] == 3:
            wire, skill, duration, _, mask, _ = e["params"]
            skills.append({"horseIndex": original_index(wire), "skillId": skill, "t": e["t"],
                "duration": duration / 10000 if duration >= 0 else -1,
                # Native output is a signed 32-bit mask. Python's negative ints
                # otherwise sign-extend into unrelated runner indexes >= 32.
                "targets": [gate_to_original[j] for j in range(min(n, 32)) if mask & (1 << j)],
                "isUnique": _is_unique(skill)})
        elif e["params"]:
            events.append({"horseIndex": original_index(e["params"][0]), "type": e["type"], "t": e["t"]})
    for e in snapshot.get("rushing_events", []):
        skills.append({"horseIndex": original_index(e["horse"]), "skillId": "kakari",
            "t": e["t"], "duration": e["duration"], "isUnique": False})
    skills.sort(key=lambda e: e["t"])
    return {"seed": seed, "engine": "race_exact_rs", "frames": frames, "results": results,
        "skillEvents": skills, "raceEvents": events, "distanceDiffMax": snapshot["distance_diff_max"],
        "diagnostics": snapshot["diagnostics"], "gate_assignment": gates, "course_set_id": course_set_id,
        "race_scenario": encode_snapshot(snapshot), "framesDownsampled": True, "gateFrameNeeded": False}


def run_simulation(horses, course_set_id, ground, weather, season, seed, gates, single_mode=False, race_context=None):
    race_input, order = build_input(horses, course_set_id, ground, weather, season, seed, gates, single_mode, race_context)
    return adapt_result(run_input(race_input), seed, course_set_id, gates, order, horses)
