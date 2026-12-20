from __future__ import annotations
import argparse, json, shutil, sqlite3, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))


def main():
    p = argparse.ArgumentParser(description="Validate private client master event date overrides")
    p.add_argument("master", type=Path, help="Global master.mdb to use as source")
    p.add_argument("--story-id", type=int, default=1011)
    p.add_argument("--story-start", default="2026-12-14")
    p.add_argument("--story-end", default="2026-12-28")
    p.add_argument("--transfer-id", type=int, default=18)
    p.add_argument("--transfer-start", default="2026-12-14")
    p.add_argument("--transfer-end", default="2026-12-28")
    p.add_argument("--outing-id", type=int, default=226)
    p.add_argument("--outing-start", default="2026-12-14")
    p.add_argument("--outing-end", default="2026-12-28")
    p.add_argument("--limited-id", type=int, default=1)
    p.add_argument("--limited-start", default="2026-12-14")
    p.add_argument("--limited-end", default="2026-12-28")
    p.add_argument("--campaign-id", type=int, default=225, help="Supported misc campaign_data.campaign_id")
    p.add_argument("--campaign-start", default="2026-12-14")
    p.add_argument("--campaign-end", default="2026-12-28")
    a = p.parse_args()
    import os, hashlib
    os.environ["MASTER_MDB_PATH"] = str(a.master.resolve())
    before = hashlib.sha256(a.master.read_bytes()).hexdigest()
    import app.custom_support as C
    overrides = [
        {"kind":"story", "id":a.story_id, "start_date":a.story_start, "end_date":a.story_end},
        {"kind":"transfer", "id":a.transfer_id, "start_date":a.transfer_start, "end_date":a.transfer_end},
        {"kind":"outing", "id":a.outing_id, "start_date":a.outing_start, "end_date":a.outing_end},
        {"kind":"limited", "id":a.limited_id, "start_date":a.limited_start, "end_date":a.limited_end},
        {"kind":"campaign", "id":a.campaign_id, "start_date":a.campaign_start, "end_date":a.campaign_end},
    ]
    with tempfile.TemporaryDirectory(prefix="uma-event-window-") as td:
        out = Path(td) / "master.mdb"
        src = sqlite3.connect(f"file:{a.master.resolve().as_posix()}?mode=ro", uri=True)
        dst = sqlite3.connect(out)
        dst.row_factory = sqlite3.Row
        try:
            src.backup(dst)
            validated = C.validate_event_window_overrides(overrides, dst)
            C._apply_event_window_overrides(dst, validated)
            dst.commit()
            assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            story = dict(zip([x[1] for x in dst.execute("PRAGMA table_info(story_event_data)")],
                             dst.execute("SELECT * FROM story_event_data WHERE story_event_id=?", (a.story_id,)).fetchone()))
            transfer = dict(zip([x[1] for x in dst.execute("PRAGMA table_info(transfer_event_data)")],
                                dst.execute("SELECT * FROM transfer_event_data WHERE transfer_event_id=?", (a.transfer_id,)).fetchone()))
            outing = dst.execute("SELECT start_time,end_time FROM campaign_data WHERE campaign_id=?", (a.outing_id,)).fetchone()
            limited = dst.execute("SELECT start_date,end_date,item_exchange_top_id FROM limited_exchange WHERE id=?", (a.limited_id,)).fetchone()
            campaign = dst.execute("SELECT start_time,end_time,effect_type_1 FROM campaign_data WHERE campaign_id=?", (a.campaign_id,)).fetchone()
            shop = dst.execute("SELECT start_date,end_date FROM item_exchange_top WHERE id=?", (limited["item_exchange_top_id"],)).fetchone()
            assert story["start_date"] < story["end_date"] and transfer["start_date"] < transfer["end_date"]
            assert outing and outing["start_time"] < outing["end_time"]
            assert limited and limited["start_date"] < limited["end_date"]
            assert shop and shop["start_date"] < shop["end_date"]
            assert campaign and campaign["start_time"] < campaign["end_time"]
            after = hashlib.sha256(a.master.read_bytes()).hexdigest()
            assert before == after, "Source master.mdb was modified"
            print(json.dumps({"ok":True,"integrity":"ok","source_master_unchanged":True,"story":{"id":a.story_id,"start_date":story["start_date"],"end_date":story["end_date"]},"transfer":{"id":a.transfer_id,"start_date":transfer["start_date"],"end_date":transfer["end_date"]},"outing":{"id":a.outing_id,"start_time":outing["start_time"],"end_time":outing["end_time"]},"limited":{"id":a.limited_id,"start_date":limited["start_date"],"end_date":limited["end_date"],"shop_window":[shop["start_date"],shop["end_date"]]},"campaign":{"id":a.campaign_id,"effect_type":campaign["effect_type_1"],"start_time":campaign["start_time"],"end_time":campaign["end_time"]}},indent=2))
        finally:
            src.close(); dst.close()

if __name__ == "__main__": main()
