#!/usr/bin/env python3
"""Static check of supplied Global metadata; no game data is copied into delivery."""
import argparse, csv, collections, zipfile, re
HOOKS = [
 ('Gallop.GameSystem','FixedUpdate',0),('Gallop.HomeViewController','UpdateView',0),
 ('Gallop.FrameRateController','ReflectionFrameRate',0),('Gallop.ModelController','get_DeltaTime',0),
 ('Gallop.ModelController','get_OriginalDeltaTime',0),('Gallop.RaceTimeController','Update',0),
 ('Gallop.Live.LiveTimeController','Update',1)]
READS = [('Gallop.FrameRateController','_currentFrameRate'),('Gallop.FrameRateController','_currentFrameTime'),
 ('Gallop.RaceTimeController','<MainDelta>k__BackingField'),('Gallop.RaceTimeController','<SkillCutInDelta>k__BackingField'),
 ('Gallop.Live.LiveTimeController','_deltaTime'),('Gallop.Live.LiveTimeController','_currentTime'),('Gallop.Live.LiveTimeController','<MusicTime>k__BackingField')]
def load(path):
    with open(path,encoding='utf-8-sig',newline='') as f: return list(csv.DictReader(f,delimiter='\t'))
def audit(methods,fields,redirect):
    counts=collections.Counter(r['rva'] for r in methods)
    errors=[]
    for cl,name,arity in HOOKS:
        found=[r for r in methods if r['class']==cl and r['method']==name and r['params']==str(arity)]
        ok=len(found)==1 and counts[found[0]['rva']]==1 and int(found[0]['rva'],16)!=0
        print(f'{cl}.{name}/{arity}: {"unique" if ok else "MISSING/SHARED"}')
        if not ok: errors.append((cl,name))
    for cl,field in READS:
        found=[r for r in fields if r['class']==cl and r['field']==field and r['static']=='0']
        print(f'{cl}.{field}: {"present" if len(found)==1 else "MISSING"}')
        if len(found)!=1: errors.append((cl,field))
    # Explicitly demonstrate aliases which must not be hooked.
    for cl,name in [('Gallop.FrameRateController','get_CurrentFrameRate'),('Gallop.FrameRateController','get_CurrentFrameTime'),('Gallop.RaceTimeController','get_MainDelta'),('Gallop.Live.LiveTimeController','get_DeltaTime')]:
        found=[r for r in methods if r['class']==cl and r['method']==name]
        if found: print(f'NO HOOK {cl}.{name}: {counts[found[0]["rva"]]} declarations share address')
    with zipfile.ZipFile(redirect) as z:
        source='\n'.join(z.read(n).decode('utf-8','replace') for n in z.namelist() if n.endswith('.rs'))
    for cl,name,_ in HOOKS:
        short=cl.split('.')[-1]
        # Textual coincidence is a warning, not proof of hooking or absence.
        if short in source and re.search(r'\b'+re.escape(name)+r'\b',source): print(f'REVIEW Redirect: {short}.{name} textual coincidence')
    print('Redirect archive read; dynamic interceptor rejection remains authoritative.')
    if errors: raise SystemExit(f'Static audit failed: {errors}')
    print('Static Global audit PASS (names/arity/uniqueness/fields only; signatures at runtime).')
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('methods');p.add_argument('fields');p.add_argument('redirect_zip');a=p.parse_args();audit(load(a.methods),load(a.fields),a.redirect_zip)
