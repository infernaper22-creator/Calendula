#!/usr/bin/env python3
"""Offline consistency check for event selections and master.mdb dependencies.

Usage:
  python tools/validate_event_runtime.py --master PATH [--config PATH]

Read-only: does not modify client_config.json, master.mdb, or player state.
"""
from __future__ import annotations
import argparse, json, sqlite3, sys
from datetime import datetime, timezone
from pathlib import Path


def tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

def rows(db, table, where="1=1", params=()):
    if table not in tables(db):
        return []
    return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE {where}", params)]

def stamp(value):
    if not value: return "—"
    return datetime.fromtimestamp(int(value), timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--master', required=True, type=Path)
    ap.add_argument('--config', type=Path)
    a=ap.parse_args()
    if not a.master.is_file():
        print(json.dumps({"ok":False,"error":f"master not found: {a.master}"},indent=2)); return 2
    cfg={}
    if a.config and a.config.is_file():
        cfg=json.loads(a.config.read_text(encoding='utf-8'))
    db=sqlite3.connect(f"file:{a.master.resolve().as_posix()}?mode=ro",uri=True)
    db.row_factory=sqlite3.Row
    ts=int(datetime.now(timezone.utc).timestamp())
    report={"master":str(a.master),"checked_at":stamp(ts),"events":{},"errors":[],"warnings":[]}

    # Story Event: catalog row, mission list, points rewards and story episodes.
    sid=cfg.get('story_event_id')
    if sid is not None:
        data=rows(db,'story_event_data','story_event_id=?',(int(sid),))
        missions=rows(db,'story_event_mission','story_event_id=?',(int(sid),))
        rewards=rows(db,'story_event_point_reward','story_event_id=?',(int(sid),))
        stories=rows(db,'story_event_story_data','story_event_id=?',(int(sid),))
        report['events']['story']={"id":int(sid),"force":bool(cfg.get('story_event_force')),
          "catalog_rows":len(data),"missions":len(missions),"point_rewards":len(rewards),"story_entries":len(stories),
          "window":({"start":stamp(data[0].get('start_date')),"end":stamp(data[0].get('end_date'))} if data else None)}
        if not data: report['errors'].append(f"Story Event {sid}: no story_event_data row")
        if data and not missions: report['warnings'].append(f"Story Event {sid}: no missions")
        if data and not rewards: report['warnings'].append(f"Story Event {sid}: no point rewards")
        if data and not (int(data[0]['start_date']) <= ts <= int(data[0]['end_date'])):
            mode = 'forced historical event' if cfg.get('story_event_force') else 'inactive event (force disabled)'
            report['warnings'].append(f"Story Event {sid}: outside date window; currently configured as {mode}")

    # Transfer Event: parent row, child details and reward rows.
    tid=cfg.get('transfer_event_id')
    if tid is not None:
        data=rows(db,'transfer_event_data','transfer_event_id=?',(int(tid),))
        details=rows(db,'transfer_event_detail','transfer_event_id=?',(int(tid),))
        rewards=[]
        if details and 'transfer_event_reward' in tables(db):
            ids=[int(x['transfer_detail_id']) for x in details]
            marks=','.join('?' for _ in ids)
            rewards=rows(db,'transfer_event_reward',f'transfer_detail_id IN ({marks})',ids)
        report['events']['transfer']={"id":int(tid),"force":bool(cfg.get('transfer_event_force')),
          "catalog_rows":len(data),"details":len(details),"rewards":len(rewards),
          "window":({"start":stamp(data[0].get('start_date')),"end":stamp(data[0].get('end_date'))} if data else None)}
        if not data: report['errors'].append(f"Transfer Event {tid}: no transfer_event_data row")
        if data and not details: report['warnings'].append(f"Transfer Event {tid}: no transfer detail rows")
        if details and not rewards: report['warnings'].append(f"Transfer Event {tid}: no rewards for its detail rows")
        if data and not (int(data[0]['start_date']) <= ts <= int(data[0]['end_date'])):
            mode = 'forced historical event' if cfg.get('transfer_event_force') else 'inactive event (force disabled)'
            report['warnings'].append(f"Transfer Event {tid}: outside date window; currently configured as {mode}")

    # Limited shop: every configured lineup slot must have a reward pool,
    # and every reward must point to a real item_exchange row.
    lid=cfg.get('limited_exchange_id')
    if lid is not None:
        campaigns=rows(db,'limited_exchange','id=?',(int(lid),))
        if not campaigns:
            report['errors'].append(f"Limited Shop {lid}: no limited_exchange row")
        else:
            camp=campaigns[0]; slots=[]; dangling=[]
            odds_id=int(camp.get('odds_id') or 0)
            for slot in range(1,int(camp.get('item_lineup_value') or 0)+1):
                group=(10+(odds_id-1000))*10+slot
                pool=rows(db,'limited_exchange_reward','group_id=?',(group,))
                missing=[int(x['item_exchange_id']) for x in pool if not rows(db,'item_exchange','id=?',(int(x['item_exchange_id']),))]
                slots.append({"slot":slot,"group_id":group,"rewards":len(pool),"weight_total":sum(int(x['odds'] or 0) for x in pool)})
                dangling.extend(missing)
            report['events']['limited']={"id":int(lid),"force":bool(cfg.get('limited_exchange_force')),
              "lineup_slots":len(slots),"slots":slots,"dangling_item_exchange_ids":sorted(set(dangling)),
              "window":{"start":stamp(camp.get('start_date')),"end":stamp(camp.get('end_date'))},
              "currently_in_window":int(camp['start_date'])<=ts<=int(camp['end_date'])}
            if any(x['rewards']==0 for x in slots): report['errors'].append(f"Limited Shop {lid}: one or more lineup slots have no rewards")
            if dangling: report['errors'].append(f"Limited Shop {lid}: reward rows reference missing item_exchange IDs {sorted(set(dangling))}")
            if not report['events']['limited']['currently_in_window']:
                mode = 'forced historical campaign' if cfg.get('limited_exchange_force') else 'inactive campaign (force disabled)'
                report['warnings'].append(f"Limited Shop {lid}: outside date window; currently configured as {mode}")

    report['ok']=not report['errors']
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report['ok'] else 1

if __name__=='__main__': sys.exit(main())
