#!/usr/bin/env python3
"""Read only matching records from the versioned static symbol inventory."""
import argparse,json,collections
from pathlib import Path
BASE=Path(__file__).resolve().parent/'index'
def rows(pattern):
    for p in sorted(BASE.glob(pattern)):
        with p.open(encoding='utf-8') as f:
            for line in f:
                if line.strip(): yield json.loads(line)
def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--symbol'); p.add_argument('--path'); p.add_argument('--route'); p.add_argument('--impact',action='store_true'); p.add_argument('--limit',type=int,default=12); p.add_argument('--exact',action='store_true'); p.add_argument('--kind',choices=['runtime','admin','tool','test']); p.add_argument('--modules',action='store_true'); a=p.parse_args()
    if not any((a.symbol,a.path,a.route,a.modules)): p.error('Choose --symbol, --path, --route or --modules')
    mods=list(rows('modules*.jsonl')); hits=[]; route_hits=[]; targets=set()
    if a.route:
        route=a.route.strip('/').removeprefix('umamusume/')
        route_hits=[r for r in rows('routes*.jsonl') if (r['route']==route if a.exact else route in r['route'])]
        for r in route_hits:
            t=r['target']; targets.update(t if isinstance(t,list) else [t])
    for m in mods:
        if a.path and a.path.lower() not in m['path'].lower(): continue
        if a.kind and m['kind']!=a.kind: continue
        if a.modules: hits.append(m); continue
        if a.route and not any(t.startswith(m['path']+':') for t in targets): continue
        for q in m['index']:
            for r in rows(q):
                ref=m['path']+':'+str(r['line'])
                if a.route and ref not in targets: continue
                if a.symbol and not (r['symbol']==a.symbol or r['symbol'].split('.')[-1]==a.symbol if a.exact else a.symbol.lower() in r['symbol'].lower()): continue
                hits.append({'path':m['path'],'blob':m['blob'],**r})
    result={'matches':len(hits),'shown':hits[:max(0,a.limit)],'route_matches':len(route_hits),'routes':route_hits[:max(0,a.limit)]}
    if a.impact and not a.modules:
        refs={r['path']+':'+str(r['line']) for r in result['shown']}; result['direct_callers']=[r for r in rows('callers*.jsonl') if r['target'] in refs]
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
