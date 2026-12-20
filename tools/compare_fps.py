#!/usr/bin/env python3
"""Compare explicitly chosen matching time ranges from diagnostic JSONL logs."""
import argparse, json, math, sys
from pathlib import Path

def load(path, start=0, end=float('inf')):
    rows=[]; statuses=[]
    with open(path,encoding='utf-8') as f:
        for i,line in enumerate(f,1):
            try: r=json.loads(line)
            except json.JSONDecodeError:
                print(f'{path}:{i}: invalid/truncated JSON; ignored',file=sys.stderr);continue
            if r.get('type')=='status': statuses.append(r.get('message',''))
            if r.get('type')=='window' and r.get('t',-1)-r.get('elapsed',0)>=start and r.get('t',-1)<=end and r.get('elapsed',0)>0: rows.append(r)
    return rows,statuses

def finite(v): return isinstance(v,(float,int)) and math.isfinite(v)
def summarize(rows):
    secs=sum(r['elapsed'] for r in rows)
    valid=[r for r in rows if finite(r.get('rendered_fps'))]
    valid_secs=sum(r['elapsed'] for r in valid)
    result={'windows':len(rows),'seconds':secs,'dropped':sum(r.get('dropped',0) for r in rows),
            'rendered_fps':sum(r['rendered_fps']*r['elapsed'] for r in valid)/valid_secs if valid_secs else None}
    for key in ('gallop_fps','gallop_frame_time'):
        values=[r[key] for r in rows if finite(r.get(key))]
        # Cached values are not fresh measurements. Report set and latest observed age separately.
        result[key+'_cached_values']=sorted(set(values))
    ages=[r['gallop_age_s'] for r in rows if finite(r.get('gallop_age_s'))]
    result['gallop_age_s_max']=max(ages,default=None)
    counts={}; metrics={}
    for r in rows:
        for k,v in r.get('counts',{}).items(): counts[k]=counts.get(k,0)+v
        for k,v in r.get('metrics',{}).items():
            x=metrics.setdefault(k,{'n':0,'sum':0.,'invalid':0})
            if v.get('n',0)>0 and finite(v.get('sum')):
                x['n']+=v['n'];x['sum']+=v['sum']
            x['invalid']+=v.get('invalid',0)
    result['calls_per_s']={k:v/secs if secs else None for k,v in counts.items()}
    result['metrics']={k:{'mean':v['sum']/v['n'] if v['n'] else None,'samples':v['n'],'invalid':v['invalid']} for k,v in metrics.items()}
    # Sum of deltas per second is a diagnostic only when same number of instances/updates.
    result['delta_sum_per_s']={k:metrics[k]['sum']/secs if secs and metrics[k]['n'] else None for k in ('race_main_delta','race_cutin_delta','live_delta') if k in metrics}
    return result

def fmt(v): return 'N/A' if v is None else f'{v:.5g}' if isinstance(v,(float,int)) else str(v)
def print_compare(a,b):
    print('metric                      A                 B              B/A')
    def line(k,x,y):
        ratio=y/x if finite(x) and finite(y) and x!=0 else None
        print(f'{k:<27} {fmt(x):>16} {fmt(y):>16} {fmt(ratio):>12}')
    for k in ('windows','seconds','dropped','rendered_fps','gallop_age_s_max'):line(k,a.get(k),b.get(k))
    for k in ('gallop_fps_cached_values','gallop_frame_time_cached_values'):print(f'{k}: A={a[k]} B={b[k]}')
    for k in sorted(set(a['metrics'])|set(b['metrics'])):
        aa=a['metrics'].get(k,{});bb=b['metrics'].get(k,{})
        line(k+' mean',aa.get('mean'),bb.get('mean'));line(k+' samples',aa.get('samples'),bb.get('samples'))
    for group in ('calls_per_s','delta_sum_per_s'):
        print(group)
        for k in sorted(set(a[group])|set(b[group])):line(k,a[group].get(k),b[group].get(k))
    print('Compare only matching scene, playback mode and object count. Cached Gallop values can be stale; zero calls do not prove zero elapsed time.')

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('a',type=Path);p.add_argument('b',type=Path)
    for k in ['a','b']:
        p.add_argument('--'+k+'-start',type=float,default=0);p.add_argument('--'+k+'-end',type=float,default=float('inf'))
    p.add_argument('--json',action='store_true');args=p.parse_args()
    ar,ast=load(args.a,args.a_start,args.a_end);br,bst=load(args.b,args.b_start,args.b_end)
    if not ar or not br:p.error('one session has no complete matching windows; inspect status lines and time bounds')
    a,b=summarize(ar),summarize(br)
    if args.json:print(json.dumps({'a':a,'b':b,'a_status':ast,'b_status':bst},indent=2,allow_nan=False))
    else:print_compare(a,b)
if __name__=='__main__':main()
