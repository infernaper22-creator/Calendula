#!/usr/bin/env python3
"""Region-local calibration manager. Run from server or any directory."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

SERVER = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SERVER))


def digest(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):
            h.update(chunk)
    return h.hexdigest()


def engine_paths(region):
    binary=Path(os.environ.get("UMA_RACE_EXACT_RS_EXE") or SERVER/"race_exact_rs/target/release"/
                ("race_exact_rs.exe" if os.name=="nt" else "race_exact_rs"))
    assets=Path(os.environ.get("UMA_RACE_EXACT_ASSETS") or SERVER/"data"/
                ("race_param_define.json" if region=="jp" else "race_param_define_global.json"))
    return binary.resolve(),assets.resolve()


def inspect(now):
    from app import config, master_data as md, region, trials_calibration as cal
    from app.scenarios import registry
    from app.handlers import independent_training_controller as controller
    rows=[dict(r) for r in md.query("SELECT id,start_date,end_date FROM single_mode_scenario")]
    allowed=config.get("scenario_ids", [r["id"] for r in rows])
    if not isinstance(allowed,list):
        raise ValueError("invalid scenario_ids")
    scenario=cal.select_scenario(rows,allowed,registry.implemented_ids(),now)
    # Controller exposes its supported IDs explicitly. New scenarios become
    # eligible only when its simulation contract is implemented.
    if scenario not in controller.BENCHMARK_SUPPORTED_SCENARIOS:
        raise RuntimeError(f"scenario {scenario} not supported by independent career controller")
    if region.PROCESS_REGION not in controller.BENCHMARK_SUPPORTED_REGIONS:
        raise RuntimeError(f"career controller has no verified support for {region.PROCESS_REGION}")
    binary,assets=engine_paths(region.PROCESS_REGION)
    for p in (binary,assets):
        if not p.is_file():
            raise FileNotFoundError(f"missing native race prerequisite: {p}")
    return scenario, binary, assets


def signature(now,scenario,binary,assets,teams,matches):
    from app import master_data as md, region, trials_calibration as cal, config
    root=region.data_dir()
    refs={}
    for name in ("seeds","events","support_frames","training_ref","course_paths.json","trackblazer_event_pool.json"):
        p=root/name
        for f in ([p] if p.is_file() else sorted(p.rglob("*")) if p.is_dir() else []):
            if f.is_file(): refs[str(f.relative_to(root))]=digest(f)
    return cal.fingerprint({
        "model":cal.MODEL,"region":region.PROCESS_REGION,"scenario":scenario,
        "master":digest(md.MASTER_MDB_PATH),
        "supports":[r["id"] for r in md.query("SELECT id FROM support_card_data WHERE start_date<=? ORDER BY id",(now,))],
        "trainees":[r["id"] for r in md.query("SELECT id FROM chara_data WHERE start_date<=? ORDER BY id",(now,))],
        "skills":[r["id"] for r in md.query("SELECT id FROM skill_data WHERE start_date<=? AND end_date>? ORDER BY id",(now,now))],
        "engine":digest(binary),"assets":digest(assets),"teams":teams,"matches":matches,
        "reference_files":refs,"npc_strength":config.get("team_trials_npc_strength",.85),
        "logic":{str(p.relative_to(SERVER)):digest(p) for p in sorted((SERVER/"app").rglob("*.py"))},
        "runner":digest(__file__),
    })


def worker(args):
    # This branch must be entered only from the parent with a private root.
    if not os.environ.get("UMA_BENCHMARK_ISOLATED") or not os.environ.get("UMA_DATA_ROOT"):
        raise RuntimeError("worker requires isolated data root")
    from app import config, region, trials_calibration as cal
    config.CONFIG_PATH=str(Path(os.environ["UMA_DATA_ROOT"])/"benchmark_config.json")
    config._cache={"mtime":None,"data":{}}
    from app import trials_benchmark
    if hasattr(os,"nice"):
        os.nice(10)
    samples=trials_benchmark.run(args.scenario,args.now,args.teams,args.matches,args.seed,
                                 progress=lambda msg:print(msg,flush=True), checkpoint=args.checkpoint,
                                 fingerprint=args.fingerprint)
    cal.atomic_json(args.output,{"samples":samples,"anchors":cal.derive(samples)})


def manager(args):
    from app import config, master_data as md, region, trials_calibration as cal
    from app.handlers import team_stadium as ts
    root=region.data_dir()
    status=root/"team_trials_calibration_status.json"
    checkpoint=root/"team_trials_calibration_checkpoint.json"
    if args.status:
        print(status.read_text(encoding="utf-8") if status.is_file() else "No benchmark status yet")
        return 0
    if args.auto and (not config.get("team_trials_auto_calibration",True)
                      or config.get("team_trials_simulated_ranking",True) is False):
        return 0
    # SQLite transaction acts as interprocess lock; released even upon crash.
    with sqlite3.connect(root/"team_trials_calibration_lock.sqlite3",timeout=.1) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            print("A calibration is already running")
            return 0
        now=int(time.time())
        try:
            teams=args.teams or config.get_int("team_trials_calibration_teams",5)
            matches=args.matches or config.get_int("team_trials_calibration_matches",12)
            if not cal.MIN_TEAMS<=teams<=30 or not cal.MIN_MATCHES<=matches<=100:
                raise ValueError("benchmark budget outside supported limits")
            scenario,binary,assets=inspect(now)
            sig=signature(now,scenario,binary,assets,teams,matches)
            old=cal.load_artifact(root,region.PROCESS_REGION)
            if old and old["fingerprint"]==sig and not args.force:
                print("Validated calibration already matches current inputs")
                return 0
            if args.check:
                print(json.dumps({"scenario":scenario,"fingerprint":sig,"teams":teams,"matches":matches}))
                return 0
            if args.force:
                checkpoint.unlink(missing_ok=True)
            cal.atomic_json(status,{"state":"running","scenario":scenario,"fingerprint":sig,"started":now})
            with tempfile.TemporaryDirectory(prefix="uma-trials-"+region.PROCESS_REGION+"-") as tmp:
                tmp=Path(tmp); data=tmp/"data"; data.mkdir()
                dst=data if region.PROCESS_REGION=="global" else data/"jp"
                dst.mkdir(exist_ok=True)
                # Only read-only inputs are copied. Never copy player state, account
                # files, SQLite WALs, ranking DBs, custom packs or save directories.
                for name in ("seeds","events","support_frames","training_ref","course_paths.json",
                             "trackblazer_event_pool.json","gacha_banners.json"):
                    src=root/name
                    if src.is_dir(): shutil.copytree(src,dst/name)
                    elif src.is_file(): shutil.copy2(src,dst/name)
                snapshot=tmp/"master.mdb"; shutil.copy2(md.MASTER_MDB_PATH,snapshot)
                cal.atomic_json(data/"benchmark_config.json",{"servertime":now,"scenario_ids":[scenario],
                    "resource_version":config.resource_version(""),"team_trials_simulated_ranking":False,
                    "team_trials_npc_strength":config.get("team_trials_npc_strength",.85)})
                output=tmp/"result.json"
                env={**os.environ,"UMA_REGION":region.PROCESS_REGION,"UMA_DATA_ROOT":str(data),
                     "MASTER_MDB_PATH":str(snapshot),"UMA_BENCHMARK_ISOLATED":"1",
                     "UMA_RACE_EXACT_RS_EXE":str(binary),"UMA_RACE_EXACT_ASSETS":str(assets)}
                kwargs={"creationflags":subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=="nt" and args.auto else ({"creationflags":subprocess.BELOW_NORMAL_PRIORITY_CLASS} if os.name=="nt" else {})
                seed=int(sig[:15],16)
                with (root/"team_trials_calibration.log").open("w",encoding="utf-8") as log:
                    subprocess.run([sys.executable,str(Path(__file__).resolve()),"--worker",
                        "--scenario",str(scenario),"--now",str(now),"--teams",str(teams),
                        "--matches",str(matches),"--seed",str(seed),"--output",str(output),
                        "--checkpoint",str(checkpoint),"--fingerprint",sig],
                        env=env,cwd=SERVER,stdout=log,stderr=subprocess.STDOUT,check=True,
                        timeout=8*3600,**kwargs)
                result=json.loads(output.read_text(encoding="utf-8"))
            # Re-check all inputs before atomic publication. Invalidate work if an
            # update arrived while the benchmark was running.
            md.close_connection()
            end=int(time.time())
            scenario2,binary2,assets2=inspect(end)
            if signature(end,scenario2,binary2,assets2,teams,matches)!=sig:
                raise RuntimeError("inputs changed during benchmark; retry later")
            anchors=cal.derive(result["samples"])
            if anchors!=result["anchors"]:
                raise RuntimeError("worker anchor mismatch")
            term=ts._term_id()
            doc={"schema":cal.SCHEMA,"model":cal.MODEL,"region":region.PROCESS_REGION,
                 "source":"local_simulation","scenario_id":scenario,"fingerprint":sig,
                 "measured_at":end,"measured_term":term,"effective_term":cal.next_term(term),
                 "seed":seed,"anchors":anchors,"samples":result["samples"]}
            cal.publish(root,region.PROCESS_REGION,doc)
            cal.atomic_json(status,{"state":"validated","scenario":scenario,"anchors":anchors,
                "fingerprint":sig,"effective_term":doc["effective_term"],"finished":end})
            checkpoint.unlink(missing_ok=True)
            print(json.dumps(doc["anchors"]))
            return 0
        except KeyboardInterrupt:
            if not args.check:
                cal.atomic_json(status,{"state":"interrupted","fingerprint":sig if "sig" in locals() else None,"finished":int(time.time())})
            return 130
        except Exception as exc:
            if not args.check:
                interrupted = isinstance(exc, subprocess.CalledProcessError) and exc.returncode in (130, -2, 0xC000013A, -1073741510)
                cal.atomic_json(status,{"state":"interrupted" if interrupted else "failed","error":str(exc),"finished":int(time.time())})
            print(f"Calibration not published: {exc}",file=sys.stderr)
            return 1


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--region",choices=("global","jp"))
    p.add_argument("--auto",action="store_true")
    p.add_argument("--check",action="store_true")
    p.add_argument("--status",action="store_true")
    p.add_argument("--force",action="store_true")
    p.add_argument("--teams",type=int)
    p.add_argument("--matches",type=int)
    p.add_argument("--worker",action="store_true",help=argparse.SUPPRESS)
    p.add_argument("--scenario",type=int,help=argparse.SUPPRESS)
    p.add_argument("--now",type=int,help=argparse.SUPPRESS)
    p.add_argument("--seed",type=int,help=argparse.SUPPRESS)
    p.add_argument("--output",help=argparse.SUPPRESS)
    p.add_argument("--checkpoint",help=argparse.SUPPRESS)
    p.add_argument("--fingerprint",help=argparse.SUPPRESS)
    args=p.parse_args()
    if args.region: os.environ["UMA_REGION"]=args.region
    if args.worker:
        worker(args); return 0
    return manager(args)


if __name__=="__main__":
    raise SystemExit(main())
