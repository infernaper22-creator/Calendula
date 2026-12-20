"""Install local functional maintenance B, with complete preflight and rollback."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

MANIFEST = Path(__file__).with_name("entrega_b_funcional.json")
ALLOWED = {
    "server/app/activity_receipts.py", "server/app/concerts.py",
    *("server/app/handlers/"+name+".py" for name in (
        "gacha", "jukebox", "jukebox_requests", "live_theater", "missions",
        "note_archive", "practice_race_lobby", "single_mode_team", "stories", "transfer"))
}

def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None else None

def transform(text, edits):
    text = text or ""
    for offset, old, new in reversed(edits):
        if text[offset:offset+len(old)] != old:
            raise ValueError("patch anchor mismatch")
        text = text[:offset]+new+text[offset+len(old):]
    return text

def prepare(root, manifest, mode):
    if len(manifest) != len(ALLOWED) or {e["path"] for e in manifest} != ALLOWED:
        raise ValueError("unexpected patch file set")
    planned = []
    for entry in manifest:
        p = root / entry["path"]
        if p.is_symlink() or not p.resolve().is_relative_to(root.resolve()) or not p.parent.is_dir():
            raise ValueError(f"unsafe or missing path: {p}")
        original = p.read_bytes() if p.exists() else None
        raw = original or b""
        crlf = b"\r\n" in raw
        normalized = raw.replace(b"\r\n", b"\n")
        if b"\r" in normalized or (crlf and raw.count(b"\r\n") != raw.count(b"\n")):
            raise ValueError(f"mixed newline style: {p}")
        text = normalized.decode("utf-8") if original is not None else None
        h = digest(text)
        if mode == "revert":
            target = entry["consolidated"]
            if h == target:
                print("already consolidated", entry["path"])
                continue
            if h != entry["final"]:
                raise ValueError(f"revert requires final or consolidated revision: {p}")
            edits = entry["revert"]
        else:
            target = entry["final"]
            if h == target:
                print("already applied", entry["path"])
                continue
            if (h or "absent") not in entry["variants"]:
                raise ValueError(f"unknown source revision: {p} ({h})")
            edits = entry["variants"][h or "absent"]
        result = transform(text, edits)
        result = None if target is None else result
        if digest(result) != target:
            raise ValueError(f"output hash mismatch: {p}")
        newer = result.encode("utf-8") if result is not None else None
        if newer is not None and crlf:
            newer = newer.replace(b"\n", b"\r\n")
        mode_bits = stat.S_IMODE(p.stat().st_mode) if original is not None else 0o644
        planned.append((p, original, newer, mode_bits))
        print("ready", entry["path"])
    return planned

def replace(path, data, mode):
    if data is None:
        path.unlink()
        return
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(data)
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if temp is not None and temp.exists():
            temp.unlink()

def execute(planned):
    completed = []
    try:
        for path, old, new, bits in planned:
            if (path.read_bytes() if path.exists() else None) != old:
                raise ValueError(f"changed after preflight: {path}")
            replace(path, new, bits)
            completed.append((path, old, new, bits))
    except BaseException as exc:
        errors = []
        for path, old, new, bits in reversed(completed):
            try:
                if (path.read_bytes() if path.exists() else None) != new:
                    raise ValueError("changed externally")
                replace(path, old, bits)
            except Exception as rollback_exc:
                errors.append(f"{path}: {rollback_exc}")
        if errors:
            raise RuntimeError(f"rollback errors: {errors}") from exc
        raise

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    for name in ("check", "apply", "revert"):
        mode.add_argument("--"+name, dest="mode", action="store_const", const=name)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        planned = prepare(args.root.resolve(), json.loads(MANIFEST.read_text(encoding="utf-8")), args.mode)
        if args.mode != "check":
            execute(planned)
        print(f"{args.mode}: {len(planned)} files {'validated' if args.mode=='check' else 'changed'}")
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        parser.exit(2, f"Patch not completed: {exc}\n")

if __name__ == "__main__":
    main()
