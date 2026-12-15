from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))


def main():
    parser = argparse.ArgumentParser(
        description="Validate Transfer date windows, finite quotas, and Home detail snapshots."
    )
    parser.add_argument("master", type=Path, help="Global master.mdb")
    parser.add_argument("--transfer-id", type=int, default=18)
    args = parser.parse_args()

    os.environ["MASTER_MDB_PATH"] = str(args.master.resolve())
    source_hash = hashlib.sha256(args.master.read_bytes()).hexdigest()

    import app.custom_support as custom_support
    from app import patch as server_patch
    from app.handlers import transfer

    now = int(time.time())
    old_servertime = server_patch._servertime
    server_patch._servertime = lambda: now
    try:
        info = custom_support.event_window_info("transfer", args.transfer_id)
        start_day = datetime.fromtimestamp(now, timezone.utc).date()
        end_day = start_day + timedelta(days=info["duration_days"] - 1)
        override = [{
            "kind": "transfer",
            "id": args.transfer_id,
            "start_date": start_day.isoformat(),
            "end_date": end_day.isoformat(),
        }]

        with tempfile.TemporaryDirectory(prefix="uma-transfer-validate-") as td:
            out = Path(td) / "master.mdb"
            src = sqlite3.connect(f"file:{args.master.resolve().as_posix()}?mode=ro", uri=True)
            dst = sqlite3.connect(out)
            dst.row_factory = sqlite3.Row
            try:
                src.backup(dst)
                before_parent = dst.execute(
                    "SELECT start_date,end_date FROM transfer_event_data WHERE transfer_event_id=?",
                    (args.transfer_id,),
                ).fetchone()
                before_details = dst.execute(
                    "SELECT transfer_detail_id,start_date,end_date,limited_type,cool_time "
                    "FROM transfer_event_detail WHERE transfer_event_id=? "
                    "ORDER BY start_date,transfer_detail_id",
                    (args.transfer_id,),
                ).fetchall()
                validated = custom_support.validate_event_window_overrides(override, dst)
                custom_support._apply_event_window_overrides(dst, validated)
                dst.commit()

                after_parent = dst.execute(
                    "SELECT start_date,end_date FROM transfer_event_data WHERE transfer_event_id=?",
                    (args.transfer_id,),
                ).fetchone()
                after_details = dst.execute(
                    "SELECT transfer_detail_id,start_date,end_date,limited_type,cool_time "
                    "FROM transfer_event_detail WHERE transfer_event_id=? "
                    "ORDER BY start_date,transfer_detail_id",
                    (args.transfer_id,),
                ).fetchall()

                assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
                assert after_parent["start_date"] == now, (
                    "Transfer first phase did not start at publish time"
                )
                delta = int(after_parent["start_date"]) - int(before_parent["start_date"])
                assert len(before_details) == len(after_details) > 0
                for old, new in zip(before_details, after_details):
                    assert old["transfer_detail_id"] == new["transfer_detail_id"]
                    assert new["start_date"] - old["start_date"] == delta
                    assert new["end_date"] - old["end_date"] == delta
                    assert new["end_date"] - new["start_date"] == old["end_date"] - old["start_date"]

                active = [
                    r for r in after_details
                    if int(r["start_date"]) <= now <= int(r["end_date"])
                ]
                assert active, "No Transfer request phase is active at publish time"

                # Current Global 1.36.0 master uses limited_type as the finite
                # quota (1/3/5); cool_time is zero and cannot enforce a limit.
                quota_values = sorted({int(r["limited_type"]) for r in before_details})
                assert set(quota_values).issubset({1, 3, 5}) and quota_values, quota_values
                for r in before_details:
                    row = dict(r)
                    did = int(row["transfer_detail_id"])
                    quota = int(row["limited_type"])
                    assert transfer._remaining_num(row, {}) == quota
                    assert transfer._remaining_num(row, {str(did): {"count": quota}}) == 0
                    # A pre-patch last_submit_at record migrates as one used slot.
                    assert transfer._remaining_num(row, {str(did): {"last_submit_at": now}}) == max(0, quota - 1)

                original_active_details = transfer._active_details
                try:
                    transfer._active_details = lambda event_id: [dict(r) for r in active]
                    home = transfer._home_detail_info(
                        args.transfer_id, {}, [{"trained_chara_id": 1}]
                    )
                    assert [x["transfer_detail_id"] for x in home] == [
                        int(r["transfer_detail_id"]) for r in active
                    ], "Home snapshot omitted active Transfer rows"
                finally:
                    transfer._active_details = original_active_details

                assert hashlib.sha256(args.master.read_bytes()).hexdigest() == source_hash, (
                    "Source master.mdb was modified"
                )

                print(json.dumps({
                    "ok": True,
                    "integrity": "ok",
                    "source_master_unchanged": True,
                    "transfer_id": args.transfer_id,
                    "start_time_utc": datetime.fromtimestamp(
                        after_parent["start_date"], timezone.utc
                    ).isoformat(),
                    "end_time_utc": datetime.fromtimestamp(
                        after_parent["end_date"], timezone.utc
                    ).isoformat(),
                    "phase_rows_shifted": len(after_details),
                    "active_phase_rows": len(active),
                    "limited_type_values": quota_values,
                    "quota_checks": "passed",
                    "home_snapshot": "all active rows retained",
                }, indent=2))
            finally:
                src.close()
                dst.close()
    finally:
        server_patch._servertime = old_servertime


if __name__ == "__main__":
    main()
