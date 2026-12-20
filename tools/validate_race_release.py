#!/usr/bin/env python3
"""One local release validation; compact report, full logs retained locally."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import time

if __package__:
    from .race_benchmark import ROOT, SERVER, check_baseline, file_digest
else:
    from race_benchmark import ROOT, SERVER, check_baseline, file_digest

def read_report(path):
    report = json.loads(path.read_text(encoding="utf-8"))
    check_baseline(report, report["environment"])
    return report

def covers(stress, integrity):
    """Only skip the small benchmark if context, inputs and outputs all match."""
    if stress["environment"] != integrity["environment"]:
        return False
    by_name = {c["name"]: c for c in stress["cases"]}
    return all(by_name.get(c["name"]) == c and
               stress["runs"][c["name"]]["result_sha256"] ==
               integrity["runs"][c["name"]]["result_sha256"]
               for c in integrity["cases"])

def compact(report):
    records = list(report["runs"].values())
    summaries = [r["summary"] for r in records if "summary" in r]
    return {
        "status": report["status"],
        "cases": len(records),
        "attempts": dict(Counter(a["status"] for r in records for a in r["attempts"])),
        "changed_or_missing": [name for name,r in report["runs"].items()
            if r.get("baseline_equal") is not True or
            any(a["status"] != "ok" for a in r["attempts"])],
        "observed_skill_ids": sorted({sid for s in summaries for sid in s["observed_equipped_skill_ids"]}),
        "skill_events": sum(s["skill_event_count"] for s in summaries),
        "targeted_events": sum(e["targeted_events"] for s in summaries for e in s["skill_observations"]),
        "backwards_samples": sum(s["backwards_position_samples"] for s in summaries),
        "negative_speed_samples": sum(s["negative_speed_samples"] for s in summaries),
        "unsupported": dict(Counter(label for s in summaries for label in s["engine_diagnostics"].get("unsupported",[]))),
        "environment": report["environment"],
        "environment_errors": report.get("environment_errors", []),
    }

def execute_stage(name, cmd, cwd, out, report):
    log = out / (name + ".log")
    start = time.monotonic()
    with log.open("x", encoding="utf-8") as f:
        code = subprocess.run(cmd, cwd=cwd, stdout=f, stderr=subprocess.STDOUT, check=False).returncode
    result = {"stage": name, "exit_code": code, "seconds": round(time.monotonic()-start,2), "log": log.name}
    if code:
        result["tail"] = log.read_text(encoding="utf-8",errors="replace").splitlines()[-25:]
    report["stages"].append(result)
    print(f"{name}: {code}", flush=True)
    return code

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--stress",type=Path,default=ROOT/"carreras_global_stress.json")
    p.add_argument("--integrity",type=Path,default=ROOT/"carreras_global_integrity.json")
    p.add_argument("--output-dir",type=Path,required=True,help="New directory for compact report and local logs")
    p.add_argument("--master",type=Path,default=ROOT/"master.mdb")
    p.add_argument("--assets",type=Path,default=SERVER/"data"/"race_param_define_global.json")
    p.add_argument("--reports-only",action="store_true",help="Verify prior report integrity only, no compilation")
    args=p.parse_args(argv)
    out=args.output_dir.resolve()
    try:
        out.mkdir(parents=False,exist_ok=False)
    except OSError as exc:
        print(f"Output directory unavailable: {exc}",file=sys.stderr)
        return 2
    state={"status":"error","stages":[]}
    try:
        stress,integrity=read_report(args.stress),read_report(args.integrity)
        if stress["environment"]["region"]!="global" or not covers(stress,integrity):
            raise ValueError("integrity report is not an exact subset of the Global stress report")
        state["previous"]={"stress_cases":len(stress["cases"]),"integrity_cases":len(integrity["cases"]),
            "integrity_is_subset":True,"environment":stress["environment"]}
        if args.reports_only:
            state["status"]="references_verified"
            return 0
        env=stress["environment"]
        for path,key in ((args.master,"master_sha256"),(args.assets,"assets_sha256")):
            if file_digest(path)!=env[key]:
                raise ValueError(f"{key} differs from validated baseline")
        adapter_hash=file_digest(SERVER/"app"/"simulation"/"race_exact_engine.py")
        if adapter_hash!=env["adapter_sha256"]:
            state["warning"]="Adapter differs from reference; differences cannot automatically be attributed to Rust."
        engine=SERVER/"race_exact_rs"
        for name,cmd,cwd in [
            ("python",[sys.executable,str(SERVER/"run_tests.py")],ROOT),
            ("rust_test",["cargo","test","--release"],engine),
            ("rust_build",["cargo","build","--release"],engine),
        ]:
            if execute_stage(name,cmd,cwd,out,state):
                return 1
        candidate=out/"candidate_stress.json"
        code=execute_stage("benchmark",[sys.executable,str(ROOT/"tools"/"race_benchmark.py"),
            "--region","global","--master",str(args.master.resolve()),"--assets",str(args.assets.resolve()),
            "--baseline",str(args.stress.resolve()),"--output",str(candidate)],ROOT,out,state)
        if candidate.exists():
            state["benchmark"]=compact(json.loads(candidate.read_text(encoding="utf-8")))
        if code or state.get("benchmark",{}).get("status")!="passed":
            return 1
        state["status"]="passed"
        return 0
    except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:
        state["error"]=f"{type(exc).__name__}: {exc}"
        print(state["error"],file=sys.stderr)
        return 2
    finally:
        (out/"summary.json").write_text(json.dumps(state,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
        print(f"Summary: {out/'summary.json'}",flush=True)

if __name__=="__main__":
    sys.exit(main())
