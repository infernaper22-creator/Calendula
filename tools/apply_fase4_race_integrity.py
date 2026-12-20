"""Apply/revert exact source changes from UmamusumePS(3).zip. No game data touched."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

ALLOWED = {'server/race_exact_rs/src/course.rs', 'server/race_exact_rs/src/data.rs', 'server/tests/test_fidelity_phase4_benchmark.py', 'server/race_exact_rs/src/simulator.rs', 'server/race_exact_rs/src/geometry.rs', 'server/race_exact_rs/tests/receiver.rs', 'tools/audit_race_diagnostics.py', 'tools/race_benchmark.py'}
MANIFEST = Path(__file__).with_name("fase4_race_integrity.json")


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prepare(root, manifest, mode):
    if len(manifest) != len(ALLOWED) or {e["path"] for e in manifest} != ALLOWED:
        raise ValueError("unexpected patch file set")
    planned = []
    statuses = []
    for entry in manifest:
        name = entry["path"]
        p = root / name
        if not p.resolve().is_relative_to(root.resolve()) or p.is_symlink():
            raise ValueError(f"unsafe source path: {name}")
        raw = p.read_bytes()
        crlf = b"\r\n" in raw
        normalized = raw.replace(b"\r\n", b"\n")
        if b"\r" in normalized or (crlf and raw.count(b"\r\n") != raw.count(b"\n")):
            raise ValueError(f"mixed or unsupported newline style: {name}")
        text = normalized.decode("utf-8")
        h = digest(text)
        if h == entry["before_sha256"]:
            status = "original"
        elif h == entry["after_sha256"]:
            status = "patched"
        else:
            raise ValueError(f"unexpected source revision: {name} ({h})")
        statuses.append((name,status))
        if mode == "check" or (mode=="apply" and status=="patched") or (mode=="revert" and status=="original"):
            continue
        # Offsets are character indices in the normalized pre/postimages.
        for before_pos,after_pos,old,new in reversed(entry["edits"]):
            if mode=="revert":
                pos,old,new=after_pos,new,old
            else:
                pos=before_pos
            if text[pos:pos+len(old)]!=old:
                raise ValueError(f"patch anchor mismatch: {name}")
            text=text[:pos]+new+text[pos+len(old):]
        expected = entry["after_sha256"] if mode=="apply" else entry["before_sha256"]
        if digest(text)!=expected:
            raise ValueError(f"patched source hash mismatch: {name}")
        new_raw = text.encode("utf-8")
        if crlf:
            new_raw = new_raw.replace(b"\n",b"\r\n")
        planned.append((p,raw,new_raw))
    return statuses,planned


def atomic_replace(path, data):
    mode=stat.S_IMODE(path.stat().st_mode)
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
            tmp=Path(f.name)
            f.write(data)
        os.chmod(tmp,mode)
        os.replace(tmp,path)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()


def execute(planned):
    completed=[]
    try:
        for path,old,new in planned:
            if path.read_bytes()!=old:
                raise ValueError(f"changed after preflight: {path}")
            atomic_replace(path,new)
            completed.append((path,old,new))
    except BaseException as exc:
        errors=[]
        for path,old,new in reversed(completed):
            try:
                if path.read_bytes()!=new:
                    raise ValueError("source changed after replacement; refusing rollback")
                atomic_replace(path,old)
            except Exception as rollback_exc:
                errors.append(f"{path}: {rollback_exc}")
        if errors:
            raise RuntimeError(f"patch failed: {exc}; rollback failures: {errors}") from exc
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    for name in ("check","apply","revert"):
        mode.add_argument("--"+name,action="store_const",const=name,dest="mode")
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
    args=parser.parse_args()
    try:
        manifest=json.loads(MANIFEST.read_text(encoding="utf-8"))
        statuses,planned=prepare(args.root.resolve(),manifest,args.mode)
        for name,status in statuses:
            print(f"{status:8} {name}")
        execute(planned)
        print(f"{args.mode}: {len(planned)} files changed")
    except (OSError,ValueError,TypeError,KeyError,RuntimeError) as exc:
        parser.exit(2,f"Patch not completed: {exc}\n")


if __name__=="__main__":
    main()
