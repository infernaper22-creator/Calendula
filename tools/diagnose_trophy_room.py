#!/usr/bin/env python3
"""Read-only diagnosis of the catalog, published master and Hachimi revision."""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc

def connect(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)

def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

def epoch_str(value):
    if value is None:
        return "-"
    try:
        return datetime.fromtimestamp(int(value), UTC).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError, OverflowError, OSError):
        return str(value)

def epoch_future(value, now):
    try:
        return int(value) > now
    except (ValueError, TypeError):
        return False

def parse_text(value):
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except (ValueError, TypeError):
            pass
    return None

def catalog(path, label, now):
    print(f"\n=== {label} ===")
    if not path or not path.is_file():
        print("NOT FOUND")
        return
    print("SHA256:", sha(path))
    with closing(connect(path)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT l.id AS event_id, d.id AS daily_id, l.race_instance_id,
              t.trophy_id, t.disp_order, t.event_type, t.original_flag, t.size,
              t.start_date AS trophy_start, t.display_end_date AS trophy_end,
              d.start_date AS daily_start, l.start_date AS legend_start,
              l.end_date AS legend_end, r.start_date AS race_start, r.grade,
              (SELECT text FROM text_data WHERE category=36 AND [index]=t.trophy_id LIMIT 1) AS title
            FROM legend_race l
            LEFT JOIN daily_legend_race d ON d.race_instance_id=l.race_instance_id
            LEFT JOIN race_trophy t ON t.race_instance_id=l.race_instance_id
            LEFT JOIN race_instance i ON i.id=l.race_instance_id
            LEFT JOIN race r ON r.id=i.race_id
            ORDER BY l.id,d.id,t.id
        """).fetchall()
        total = db.execute("SELECT COUNT(*) FROM daily_legend_race").fetchone()[0]
        ex = db.execute("SELECT COUNT(DISTINCT trophy_id) FROM race_trophy WHERE event_type=1").fetchone()[0]
        print(f"daily rows={total}; EX trophy definitions={ex}; event rows={len(rows)}")
        print("Epoch columns shown in UTC; trophy text dates are displayed as stored.")
        check_now = datetime.fromtimestamp(now,UTC).replace(tzinfo=None)
        daily_future, trophy_future, trophy_expired, no_daily, no_trophy, race_future = [], [], [], [], [], []
        for r in rows:
            tid = r["trophy_id"]
            start, end = parse_text(r["trophy_start"]), parse_text(r["trophy_end"])
            flags = []
            if r["daily_id"] is None:
                flags.append("NO_DAILY"); no_daily.append(tid)
            if tid is None:
                flags.append("NO_TROPHY"); no_trophy.append(r["event_id"])
            if epoch_future(r["daily_start"], now):
                flags.append("DAILY_FUTURE"); daily_future.append(tid)
            if epoch_future(r["race_start"], now):
                flags.append("RACE_FUTURE"); race_future.append(tid)
            if start and start > check_now:
                flags.append("TROPHY_FUTURE"); trophy_future.append(tid)
            if end and end < check_now:
                flags.append("TROPHY_EXPIRED"); trophy_expired.append(tid)
            if tid is not None and (not start or not end):
                flags.append("UNKNOWN_TROPHY_DATE")
            print(f"{r['event_id']:>3} daily={str(r['daily_id']):>5} trophy={tid} "
                  f"instance={r['race_instance_id']} order={r['disp_order']} "
                  f"type={r['event_type']} size={r['size']} original={r['original_flag']} grade={r['grade']} "
                  f"title={r['title']}\n"
                  f"    daily_start={epoch_str(r['daily_start'])} race_start={epoch_str(r['race_start'])} "
                  f"legend={epoch_str(r['legend_start'])} .. {epoch_str(r['legend_end'])}\n"
                  f"    trophy={r['trophy_start']} .. {r['trophy_end']} {' '.join(flags) or 'NO_DATE_BLOCK_FOUND'}")
        print("SUMMARY: daily missing", no_daily, "trophy missing (event IDs)", no_trophy)
        print("SUMMARY: future daily start", daily_future, "future race start", race_future)
        print("SUMMARY: future trophy start", trophy_future, "expired trophy end", trophy_expired)
        print("NOTE: these are data checks, not a reconstruction of Unity's actual filter.")

def manifest_info(data_dir, base, now):
    definition = data_dir / "custom_support" / "definitions.sqlite3"
    print("\n=== PRIVATE MASTER PUBLICATION ===")
    if not definition.is_file():
        print("No definitions.sqlite3 in selected region data directory")
        return None, []
    with closing(connect(definition)) as db:
        active = db.execute("SELECT value FROM settings WHERE key='active'").fetchone()
        digest = active[0] if active else ""
        print("Active revision:", digest or "(none)")
        if not digest:
            return None, []
        manifest = db.execute("SELECT manifest FROM revisions WHERE digest=?",(digest,)).fetchone()
        if not manifest:
            print("Active revision has no manifest")
            return None, []
        m=json.loads(manifest[0])
        print("Region:", m.get("region"), "event window schema:", m.get("event_window_schema"),
              "trophy schema:",m.get("daily_legend_trophy_schema"),
              "injected:", len(m.get("daily_legend_races") or []),
              "trophy window changes:",len(m.get("daily_legend_trophy_windows") or []),
              "daily start changes:",len(m.get("daily_legend_start_overrides") or []))
        print("Manifest base hash:",m.get("base_sha256"),"matches supplied base:",m.get("base_sha256")==sha(base))
        pack = definition.parent / "packs" / digest / "master.mdb"
        print("Published file checksum matches:", pack.is_file() and sha(pack)==m.get("master_sha256"))
        sessions=[]
        try:
            # No viewer ID, session ID, token, or credentials in the report.
            sessions = db.execute("SELECT digest, MAX(expires) FROM plugin_status GROUP BY digest ORDER BY MAX(expires) DESC LIMIT 10").fetchall()
        except sqlite3.OperationalError as exc:
            print("Unable to read plugin revision status:", type(exc).__name__)
        print("Hachimi ready revisions (not proof of live Unity UI):")
        for d, expiry in sessions:
            print(" ",d,"current_active="+str(d==digest),"unexpired="+str(expiry>time.time()),"expires="+epoch_str(expiry))
        if not sessions:
            print("  no ready sessions recorded")
        return pack, [definition.parent/"packs"/d/"master.mdb" for d,expiry in sessions if d!=digest and expiry>time.time()]

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--master",type=Path,default=ROOT/"master.mdb")
    p.add_argument("--region",choices=("global","jp"),default="global")
    p.add_argument("--data-dir",type=Path,help="Explicit regional data directory")
    p.add_argument("--client-pack",type=Path,help="Optional actual Hachimi cached master.mdb")
    p.add_argument("--client-master",type=Path,help="Optional unmodified Steam master.mdb")
    p.add_argument("--servertime",type=int,help="Optional exact server epoch from capture")
    opt=p.parse_args()
    base=opt.master.resolve()
    if not base.is_file():
        p.error("master.mdb not found")
    parent=Path(os.environ.get("UMA_DATA_ROOT",str(ROOT/"server"/"data")))
    data=opt.data_dir or (parent if opt.region=="global" else parent/"jp")
    cfg=(ROOT/"server"/"client_config.json") if opt.region=="global" else data/"client_config.json"
    try:
        conf=json.loads(cfg.read_text(encoding="utf-8-sig"))
    except (OSError,ValueError):
        conf={}
    raw=conf.get("servertime")
    if opt.servertime is not None:
        now=opt.servertime
    elif isinstance(raw,str) and raw.strip().lower()=="now":
        now=int(time.time())
    else:
        try:
            now=int(raw)
        except (TypeError,ValueError):
            now=1784808000
    print("TROPHY ROOM DIAGNOSTIC v1 (READ ONLY)")
    print("Region:",opt.region,"resource_version:",conf.get("resource_version"),"server time:",now,epoch_str(now),"UTC")
    if raw is None and opt.servertime is None:
        print("WARNING: configuration has no servertime; using server code's frozen default. Supply --servertime if different.")
    active, others=manifest_info(data,base,now)
    catalog(base,"SERVER BASE MASTER",now)
    if active:
        catalog(active,"ACTIVE PUBLISHED PACK",now)
    for old in others:
        if old.is_file():
            catalog(old,"OTHER UNEXPIRED HACHIMI REVISION",now)
    if opt.client_master:
        catalog(opt.client_master,"STEAM CLIENT MASTER",now)
    if opt.client_pack:
        catalog(opt.client_pack,"HACHIMI CLIENT CACHED PACK",now)
        if active and active.is_file() and opt.client_pack.is_file():
            print("Client cached pack matches active published file:",sha(opt.client_pack)==sha(active))
    print("\nDone. No files or accounts modified.")

if __name__=="__main__":
    main()
