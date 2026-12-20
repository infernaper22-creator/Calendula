"""Read-only local startup checks. No account data, network, or game simulation."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

SERVER = Path(__file__).resolve().parent
REGIONS = ("global", "jp")
# This is a minimum local application contract, not a complete schema check.
REQUIRED = frozenset({"chara_data", "card_data", "support_card_data",
                      "gacha_data", "text_data"})


def config_path(region: str) -> Path:
    if region not in REGIONS:
        raise ValueError("unknown region")
    return SERVER / "client_config.json" if region == "global" else SERVER / "data/jp/client_config.json"


def inspect_config(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("configuration must be a JSON object")
    version = data.get("resource_version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("resource_version must be an explicit nonempty string")
    return {"resource_version": version, "app_version": data.get("app_version")}


def inspect_db(path: Path) -> dict:
    path = path.resolve(strict=True)
    if not path.is_file():
        raise ValueError("database must be a regular file")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("PRAGMA query_only=ON")
        check = db.execute("PRAGMA quick_check").fetchall()
        if check != [("ok",)]:
            raise ValueError("SQLite quick_check failed")
        rows = db.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    names = {name for name, _ in rows}
    missing = REQUIRED - names
    if missing:
        raise ValueError("missing minimum tables: " + ", ".join(sorted(missing)))
    signature = hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()
    return {"tables": len(rows), "schema_sha256": signature, "quick_check": "ok"}


def check(region: str, mdb: Path, config: Path | None = None) -> dict:
    path = config_path(region) if config is None else config
    if region not in REGIONS:
        raise ValueError("unknown region")
    return {"region_requested": region, "config": inspect_config(path),
            "database": inspect_db(mdb),
            "region_and_version_verified": False,
            "scope": "Local integrity and minimum schema only; no client or official comparison."}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", choices=REGIONS, required=True)
    parser.add_argument("--mdb", type=Path, required=True)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args(argv)
    try:
        report = check(args.region, args.mdb, args.config)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(2, f"Preflight failed: {exc}\n")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
