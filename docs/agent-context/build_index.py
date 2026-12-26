#!/usr/bin/env python3
"""Static source inventory: no imports/execution of application code, no game data."""
from __future__ import annotations
import argparse, ast, collections, hashlib, json, re, subprocess
from pathlib import Path

FUNCTIONS=(ast.FunctionDef,ast.AsyncFunctionDef)
SCOPES=FUNCTIONS+(ast.ClassDef,ast.Lambda)
STATE_NAMES={'state','full_state','st','data','payload','response','resp','chara_info','career','user_info','note','run','stored','job','profile','load_data'}
SECRET=re.compile(r'password|secret|auth_key|private_key|token|credential|sid|udid',re.I)
SQL=re.compile(r'\b(?:FROM|JOIN|INTO|UPDATE|TABLE(?:\s+IF\s+NOT\s+EXISTS)?)\s+["`\[]?([a-zA-Z_][\w]*)',re.I)

def git_blob(raw):
    return hashlib.sha1(f'blob {len(raw)}\0'.encode()+raw).hexdigest()

def dotted(n):
    if isinstance(n,ast.Name): return n.id
    if isinstance(n,ast.Attribute):
        p=dotted(n.value); return f'{p}.{n.attr}' if p else n.attr
    return ''

def literal(n):
    return n.value if isinstance(n,ast.Constant) and isinstance(n.value,str) else None

def safe(s):
    return isinstance(s,str) and len(s)<=100 and re.fullmatch(r'[\w./:-]+',s)

def compact(s,limit=220):
    return ' '.join(s.split())[:limit]

def doc(n):
    # First paragraph, not full historical comments/fixtures.
    raw=ast.get_docstring(n) or ''
    return compact(raw.split('\n\n',1)[0],260)

def signature(n):
    # Types and names only; never export literal defaults (may be sensitive).
    a=n.args
    def arg(x): return x.arg+(':'+compact(ast.unparse(x.annotation),100) if x.annotation else '')
    pos=a.posonlyargs+a.args; start=len(pos)-len(a.defaults)
    arr=[]
    for i,x in enumerate(pos):
        arr.append(arg(x)+('=…' if i>=start else ''))
        if a.posonlyargs and i+1==len(a.posonlyargs): arr.append('/')
    if a.vararg: arr.append('*'+arg(a.vararg))
    elif a.kwonlyargs: arr.append('*')
    arr.extend(arg(x)+('=…' if d is not None else '') for x,d in zip(a.kwonlyargs,a.kw_defaults))
    if a.kwarg: arr.append('**'+arg(a.kwarg))
    return '('+', '.join(arr)+')'+(' -> '+compact(ast.unparse(n.returns),120) if n.returns else '')

def module_name(path):
    p=path.removesuffix('.py').replace('/','.')
    if p.startswith('server.app.'): p=p.removeprefix('server.')
    return p.removesuffix('.__init__')

def imports(tree,mod,is_init):
    out={}; package=mod if is_init else mod.rpartition('.')[0]
    for node in ast.walk(tree):
        if isinstance(node,ast.Import):
            for a in node.names: out[a.asname or a.name.split('.')[0]]=a.name if a.asname else a.name.split('.')[0]
        if isinstance(node,ast.ImportFrom):
            if node.level:
                parts=package.split('.') if package else []
                prefix='.'.join(parts[:len(parts)-node.level+1]); origin='.'.join(p for p in (prefix,node.module) if p)
            else: origin=node.module or ''
            for a in node.names:
                if a.name!='*': out[a.asname or a.name]='.'.join(x for x in (origin,a.name) if x)
    return out

def direct_nodes(fn):
    work=list(reversed(fn.body))
    while work:
        n=work.pop()
        if isinstance(n,SCOPES): continue
        yield n
        work.extend(reversed(list(ast.iter_child_nodes(n))))

def retshape(n):
    if n is None: return 'None'
    if isinstance(n,ast.Constant): return type(n.value).__name__
    if isinstance(n,ast.Dict): return 'dict['+','.join(k for x in n.keys if (k:=literal(x)) and safe(k))+']'
    if isinstance(n,(ast.List,ast.ListComp)): return 'list'
    if isinstance(n,(ast.Set,ast.SetComp)): return 'set'
    if isinstance(n,(ast.Tuple,ast.GeneratorExp)): return type(n).__name__
    if isinstance(n,ast.Call): return 'call:'+dotted(n.func)
    if isinstance(n,(ast.Name,ast.Attribute)): return dotted(n)
    return type(n).__name__

def classify(path):
    if path.startswith('server/app/'): return 'runtime'
    if '/tests/' in path or Path(path).name.startswith('test_'): return 'test'
    if path.startswith('admin_panel/') or path=='admin.py': return 'admin'
    return 'tool'

def extract(path,raw):
    tree=ast.parse(raw,filename=path); mod=module_name(path); im=imports(tree,mod,path.endswith('/__init__.py'))
    rows=[]; definitions=[]
    def visit(node,prefix='',cls=''):
        for n in ast.iter_child_nodes(node):
            if isinstance(n,ast.ClassDef): visit(n,prefix+n.name+'.',prefix+n.name)
            elif isinstance(n,FUNCTIONS):
                q=prefix+n.name; definitions.append((n,q,cls)); visit(n,q+'.<locals>.',cls)
            else: visit(n,prefix,cls)
    visit(tree)
    locals_={n.name for n,q,cls in definitions if '.' not in q}
    # Constants used as keys or URLs, only identifiers, never arbitrary values.
    const={}
    for n in tree.body:
        if isinstance(n,(ast.Assign,ast.AnnAssign)):
            targets=n.targets if isinstance(n,ast.Assign) else [n.target]; v=literal(n.value)
            if safe(v):
                for t in targets:
                    if isinstance(t,ast.Name): const[t.id]=v
    def key(n):
        s=literal(n) or const.get(dotted(n)); return s if safe(s) else None
    def resolve(x,cls,q):
        base,_,rest=x.partition('.')
        if base in ('self','cls') and cls and rest: return mod+'.'+cls+'.'+rest
        if base in im: return im[base]+('.'+rest if rest else '')
        if base in locals_: return mod+'.'+x
        return x
    for n,q,cls in definitions:
        calls=set(); raw_calls=set(); reads=set(); writes=set(); config=set(); tables=set(); endpoints=set(); returns=set(); raises=set(); effects=set(); decorators=[]
        for dec in n.decorator_list:
            if isinstance(dec,ast.Call):
                name=dotted(dec.func); decorators.append(name)
                if name.endswith(('.endpoint','.post','.get','.put','.delete','.patch','.route')) and dec.args:
                    v=literal(dec.args[0]);
                    if v and len(v)<180: endpoints.add(v)
            else: decorators.append(dotted(dec))
        for a in direct_nodes(n):
            if isinstance(a,ast.Call):
                x=dotted(a.func)
                if x:
                    raw_calls.add(x); calls.add(resolve(x,cls,q));
                    tail=x.split('.')[-1]; base=x.split('.')[0]
                    if tail in ('get_state','snapshot_rows','load_lazy_key','all_states_for_key','extract_json_path'): effects.add('state-read')
                    if tail in ('save_state','delete_state','commit_rows','atomic_viewer_call'): effects.add('state-write')
                    if tail in ('query','query_one','execute','executemany','executescript'): effects.add('db-call')
                    if tail in ('open','write_text','write_bytes','unlink','rename','replace','mkdir'): effects.add('possible-file-io')
                    if tail in ('random','randint','randrange','choice','choices','shuffle','sample','uniform','getrandbits'): effects.add('possible-rng')
                    if base in ('time','datetime') or tail in ('now','utcnow','time'): effects.add('possible-clock')
                    if tail in ('get','setdefault','pop','update','clear','append','extend','remove','add','discard') and base in STATE_NAMES:
                        if tail not in ('get',): effects.add('container-mutation')
                        if a.args and (v:=key(a.args[0])):
                            (reads if tail=='get' else writes).add(x.rsplit('.',1)[0]+':'+v)
                    if 'config' in x.split('.') and tail in ('get','setdefault') and a.args and (v:=key(a.args[0])): config.add(v)
            if isinstance(a,ast.Subscript) and dotted(a.value).split('.')[0] in STATE_NAMES and (v:=key(a.slice)):
                (writes if isinstance(a.ctx,(ast.Store,ast.Del)) else reads).add(dotted(a.value)+':'+v)
            if isinstance(a,ast.Return): returns.add(retshape(a.value))
            if isinstance(a,ast.Raise): raises.add(dotted(a.exc.func) if isinstance(a.exc,ast.Call) else dotted(a.exc) or 're-raise')
            if isinstance(a,(ast.Yield,ast.YieldFrom)): effects.add('generator')
            if isinstance(a,ast.Constant) and isinstance(a.value,str) and re.search(r'\b(?:SELECT|INSERT|DELETE|UPDATE|CREATE TABLE|REPLACE INTO)\b',a.value,re.I):
                tables.update(t for t in SQL.findall(a.value) if t.lower() not in ('the','a','this','that','each','its','our'))
        if not returns: returns.add('implicit None / generator')
        d=doc(n)
        row={'symbol':q,'line':n.lineno,'end':n.end_lineno,'sig':signature(n),'kind':'async' if isinstance(n,ast.AsyncFunctionDef) else 'def','purpose':d or ('Operaciones directas: '+', '.join(sorted(raw_calls)[:6]) if raw_calls else 'Sin llamadas directas; retornos: '+', '.join(sorted(returns))),'purpose_source':'docstring' if d else 'observed-operations','body_sha256':hashlib.sha256(ast.dump(n,include_attributes=False).encode()).hexdigest(),'returns':sorted(returns),'calls':sorted(calls),'effects':sorted(effects),'reads':sorted(reads),'writes':sorted(writes),'config':sorted(config),'tables':sorted(tables),'routes':sorted(endpoints),'raises':sorted(x for x in raises if x),'decorators':sorted(x for x in decorators if x)}
        rows.append({k:v for k,v in row.items() if v not in ([], '',None)})
    # Explicit dictionary mappings, including shared routes. No dynamic execution.
    route_maps=[]
    for n in ast.walk(tree):
        if not isinstance(n,ast.Dict): continue
        for k,v in zip(n.keys,n.values):
            pathkey=literal(k); fn=dotted(v)
            if pathkey and '/' in pathkey and safe(pathkey) and fn and (fn.split('.')[-1].startswith('handle_') or fn.split('.')[-1] in locals_):
                route_maps.append((pathkey,resolve(fn,'','')))
    # Scenario registration installs shared aliases plus scenario-specific extras.
    families=[]
    if path.startswith('server/app/scenarios/') and path.endswith('/__init__.py'):
        for c in ast.walk(tree):
            if not isinstance(c,ast.ClassDef): continue
            prefix=None
            for a in c.body:
                if isinstance(a,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='endpoint_prefix' for t in a.targets): prefix=literal(a.value)
            if not prefix: continue
            extras={}
            for f in c.body:
                if isinstance(f,FUNCTIONS) and f.name=='extra_endpoints':
                    for d in direct_nodes(f):
                        if isinstance(d,ast.Dict):
                            for k,v in zip(d.keys,d.values):
                                k=literal(k); fn=dotted(v)
                                if k and fn: extras[k]=resolve(fn,c.name,f.name)
            families.append((prefix,extras))
    return {'path':path,'module':mod,'kind':classify(path),'doc':doc(tree),'imports':sorted(set(im.values())),'rows':rows,'routes':sorted(set(route_maps)),'families':families}

# Auxiliary lexical index. Not claimed exhaustive; Python inventory above is AST-based.
RUST=re.compile(r'^\s*(?:(?:pub(?:\([^)]*\))?|async|const|unsafe|extern\s+"[^"]+")\s+)*fn\s+([A-Za-z_]\w*)\s*(?:<[^>]*>)?\s*\(')
JS=re.compile(r'^\s*(?:(?:export|default|async)\s+)*function\s*\*?\s*([\w$]+)\s*\(|^\s*(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s+)?(?:\([^;]*\)|[\w$]+)\s*=>')
def lexical(path,raw):
    pat=RUST if path.endswith('.rs') else JS
    return [{'symbol':next(g for g in m.groups() if g),'line':i,'kind':'lexical'} for i,line in enumerate(raw.decode('utf-8-sig').splitlines(),1) if (m:=pat.search(line))]

def jd(x): return json.dumps(x,ensure_ascii=False,separators=(',',':'),sort_keys=True)
def write_lines(path,rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    lines=[jd(r)+'\n' for r in rows]; chunks=[]; part=[]; size=0
    for line in lines:
        n=len(line.encode())
        if part and size+n>65000: chunks.append(part); part=[]; size=0
        part.append(line); size+=n
    if part or not chunks: chunks.append(part)
    files=[]
    for i,chunk in enumerate(chunks,1):
        target=path if len(chunks)==1 else path.with_name(path.stem+f'.{i:03d}'+path.suffix)
        target.write_text(''.join(chunk),encoding='utf-8',newline='\n'); files.append(target)
    return files

def main():
    p=argparse.ArgumentParser(); p.add_argument('--root',type=Path,default=Path('.')); p.add_argument('--manifest',type=Path); p.add_argument('--out',type=Path,default=Path('docs/agent-context/index')); p.add_argument('--ref',required=True); a=p.parse_args()
    root=a.root.resolve(); out=a.out.resolve()
    if out.exists() and any(out.iterdir()): raise SystemExit('Use an empty output directory; replace previous index only after validation.')
    if a.manifest: source=json.loads(a.manifest.read_text())
    else:
        paths=subprocess.check_output(['git','-C',str(root),'ls-files','-z']).decode().split('\0')
        source=[{'path':x} for x in paths if x.endswith(('.py','.js','.rs')) and not x.startswith('docs/agent-context/') and '/target/' not in x]
    modules=[]; auxiliary=[]; errors=[]
    for f in sorted(source,key=lambda x:x['path']):
        path=f['path']
        try:
            raw=(root/path).read_bytes(); sha=git_blob(raw)
            if f.get('sha') and sha!=f['sha']: raise ValueError(f'blob mismatch expected {f["sha"]} got {sha}')
            if path.endswith('.py'):
                m=extract(path,raw); m['sha']=sha; modules.append(m)
            else: auxiliary.append({'path':path,'sha':sha,'symbols':lexical(path,raw)})
        except Exception as e: errors.append({'path':path,'error':str(e)})
    symbols=collections.defaultdict(list); by_fq=collections.defaultdict(list)
    for m in modules:
        for r in m['rows']:
            fq=m['module']+'.'+r['symbol']; ref=m['path']+':'+str(r['line']); by_fq[fq].append((m,r,ref)); symbols[r['symbol'].split('.')[-1]].append(ref)
    testrefs=collections.defaultdict(set); callers=collections.defaultdict(set)
    for m in modules:
        for r in m['rows']:
            ref=m['path']+':'+str(r['line']); resolved=[]
            for c in r.get('calls',[]):
                for tm,tr,tref in by_fq.get(c,[]):
                    resolved.append(tref); callers[tref].add(ref)
                    if m['kind']=='test': testrefs[tref].add(ref)
            if resolved:r['resolved_calls']=sorted(set(resolved))
    routes=[]; module_index=[]; totals=collections.Counter();
    for m in modules:
        count=len(m['rows']); totals[m['kind']]+=count
        dest='functions/'+m['path']+'.jsonl'
        for r in m['rows']:
            ref=m['path']+':'+str(r['line']); r['test_refs']=sorted(testrefs[ref]); r['parity']='not-verified';
            for route in r.get('routes',[]): routes.append({'route':route,'target':ref,'symbol':r['symbol'],'source':'decorator'})
        for route,target in m['routes']:
            match=by_fq.get(target,[])
            routes.append({'route':route,'target':[q[2] for q in match],'symbol':target,'source':m['path']})
        parts=write_lines(out/dest,m['rows']); module_index.append({'path':m['path'],'blob':m['sha'],'module':m['module'],'kind':m['kind'],'count':count,'doc':m['doc'],'index':[str(x.relative_to(out)) for x in parts],'imports':m['imports']})
    shared={r['route'].split('/',1)[1]:r['symbol'] for r in routes if r['source']=='server/app/dispatch.py' and r['route'].startswith('single_mode/')}
    for m in modules:
        for prefix,extras in m['families']:
            if prefix=='single_mode': continue
            for suffix,target in (shared|extras).items():
                route=prefix+'/'+suffix
                if any(r['route']==route and r['source']=='server/app/dispatch.py' for r in routes): continue
                routes.append({'route':route,'target':[q[2] for q in by_fq.get(target,[])],'symbol':target,'source':'static scenario alias: '+m['path']})
    write_lines(out/'modules.jsonl',module_index); write_lines(out/'routes.jsonl',sorted(routes,key=lambda x:(x['route'],x['symbol']))); write_lines(out/'callers.jsonl',({'target':k,'callers':sorted(v)} for k,v in sorted(callers.items()))); write_lines(out/'auxiliary.jsonl',auxiliary)
    summary={'source_ref':a.ref,'python_files':len(modules),'python_functions':sum(totals.values()),'functions_by_kind':dict(totals),'auxiliary_files':len(auxiliary),'auxiliary_candidates':sum(len(x['symbols']) for x in auxiliary),'route_entries':len(routes),'direct_test_reference_targets':sum(bool(v) for v in testrefs.values()),'errors':errors,'input_files':len(source),'method':'Python AST; Rust/JS lexical candidates only; no runtime validation'}
    (out/'coverage.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8'); print(json.dumps(summary,ensure_ascii=False))
    return bool(errors)
if __name__=='__main__': raise SystemExit(main())
