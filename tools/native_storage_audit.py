"""Read-only local storage inventory for the Native migration (R0)."""

import argparse
import hashlib
import json
import os
import stat
from collections import Counter
from pathlib import Path


def walk_files(directory):
    """Yield regular files without following symlinks or junctions."""
    def on_error(error):
        raise error

    for folder, subdirectories, filenames in os.walk(directory, followlinks=False, onerror=on_error):
        subdirectories[:] = [
            name for name in subdirectories
            if name != ".git" and not is_link(Path(folder) / name)
        ]
        for name in filenames:
            path = Path(folder) / name
            if not is_link(path) and path.is_file():
                yield path


def is_link(path):
    return path.is_symlink() or bool(
        getattr(path.lstat(), "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def storage_category(relative_path):
    parts = relative_path.parts
    if ".venv" in parts or "venv" in parts:
        return "python_environment"
    if "target" in parts:
        return "rust_build_artifacts"
    if "custom_support" in parts and "packs" in parts:
        return "custom_packs"
    if "__pycache__" in parts:
        return "python_bytecode"
    if any(part in {"cache", "logs", "backups", "certs"} for part in parts):
        return "local_runtime"
    return "other"


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def audit(root, hash_packs=False):
    totals = Counter()
    directories = Counter()
    pack_summary = {}
    seen_hashes = Counter()
    content_sizes = {}
    count = 0

    for path in walk_files(root):
        relative = path.relative_to(root)
        file_size = path.stat().st_size
        count += 1
        category = storage_category(relative)
        totals[category] += file_size
        prefix_length = min(3, len(relative.parts) - 1)
        directory_label = "/".join(relative.parts[:prefix_length]) or "(root files)"
        directories[directory_label] += file_size

        if category != "custom_packs":
            continue
        pack_index = relative.parts.index("packs")
        region = "jp" if "jp" in relative.parts[:pack_index] else "global"
        summary = pack_summary.setdefault(region, {
            "bytes": 0, "files": 0, "master_bytes": 0, "master_files": 0,
            "pack_directories": set(),
        })
        summary["bytes"] += file_size
        summary["files"] += 1
        if len(relative.parts) > pack_index + 2:
            summary["pack_directories"].add(relative.parts[pack_index + 1])
        if path.name == "master.mdb":
            summary["master_bytes"] += file_size
            summary["master_files"] += 1
        if hash_packs:
            digest = sha256_file(path)
            key = (region, digest)
            seen_hashes[key] += 1
            content_sizes[key] = file_size

    for summary in pack_summary.values():
        summary["pack_directories"] = len(summary["pack_directories"])

    report = {
        "logical_bytes": sum(totals.values()),
        "file_count": count,
        "categories_bytes": dict(totals.most_common()),
        "largest_paths_bytes": dict(directories.most_common(20)),
        "pack_summary": pack_summary,
        "notes": [
            "Logical file sizes, not allocated disk blocks; excludes .git and links.",
            "Run with server stopped for a consistent result.",
            "No files are modified. File contents are not exported; review directory labels before sharing.",
        ],
    }
    if hash_packs:
        report["exact_duplicate_pack_bytes_by_region"] = {
            region: sum((copies - 1) * content_sizes[key]
                        for key, copies in seen_hashes.items() if key[0] == region)
            for region in pack_summary
        }
        report["notes"].append(
            "Exact duplicate bytes are theoretical savings, not a deletion recommendation."
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("server"))
    parser.add_argument("--hash-packs", action="store_true",
                        help="Measure exact duplicate content within each region (slower).")
    args = parser.parse_args()
    root = args.root.resolve(strict=True)
    if not root.is_dir():
        parser.error("--root must be a directory")
    print(json.dumps(audit(root, args.hash_packs), indent=2))


if __name__ == "__main__":
    main()
