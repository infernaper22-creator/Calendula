//! Optional, read-only Global Trainer Notes diagnostic. No inventory or result writes.
use super::*;
use std::cell::{Cell, RefCell};
use super::trainer_notes_aggregate::Availability;

type Ptr = *mut c_void;
type Mi = *const c_void;
type Ty = *const c_void;
type Field = *mut c_void;
pub static ENABLED: AtomicBool = AtomicBool::new(false);
pub static ALLOW_OFFICIAL: AtomicBool = AtomicBool::new(false);
static OFFICIAL_MODE: OnceLock<bool> = OnceLock::new();
static BOOTSTRAP: AtomicUsize = AtomicUsize::new(0);
static BOOTSTRAP_GUARD: Mutex<()> = Mutex::new(());
static WORK_CHARA: AtomicUsize = AtomicUsize::new(0);
static WORK_SUPPORT_CHARA: AtomicUsize = AtomicUsize::new(0);
static WORK_SUPPORT_BY_CHARA: AtomicUsize = AtomicUsize::new(0);
static WORK_CARD: AtomicUsize = AtomicUsize::new(0);
static WORK_CARD_IDS: AtomicUsize = AtomicUsize::new(0);
static WORK_CARD_HAS: AtomicUsize = AtomicUsize::new(0);
static INSTALLED: OnceLock<()> = OnceLock::new();
static CREATE: AtomicUsize = AtomicUsize::new(0);
static SCROLL: AtomicUsize = AtomicUsize::new(0);
static INIT: AtomicUsize = AtomicUsize::new(0);
static AVAILABLE: AtomicUsize = AtomicUsize::new(0);
static FILTER_LOAD: AtomicUsize = AtomicUsize::new(0);
static META: OnceLock<Reflection> = OnceLock::new();
static LINES: AtomicUsize = AtomicUsize::new(0);
static WAIT_REPORTED: AtomicBool = AtomicBool::new(false);
static INACTIVE_REPORTED: AtomicBool = AtomicBool::new(false);
const MAX_ITEMS: usize = 512;
const MAX_LINES: usize = 2400;
thread_local! { static DEPTH: Cell<u32> = const { Cell::new(0) }; }
thread_local! { static READING: Cell<bool> = const { Cell::new(false) }; }
thread_local! { static READ_BUDGET: Cell<usize> = const { Cell::new(0) }; }
thread_local! { static COUNTS: RefCell<Availability> = RefCell::new(Availability::default()); }
thread_local! { static RELEASE_READ: Cell<bool> = const { Cell::new(false) }; }
thread_local! { static SOURCE_SEEN: RefCell<std::collections::BTreeSet<String>> = RefCell::new(std::collections::BTreeSet::new()); }

fn choose_official(enabled: bool, allow: bool, global: bool, redirect: bool) -> bool {
    enabled && allow && global && !redirect
}
pub fn official_mode() -> bool { OFFICIAL_MODE.get().copied().unwrap_or(false) }

fn active() -> bool {
    if !ENABLED.load(Ordering::Acquire) || region() != Region::Global { return false; }
    let cfg = CONFIG.read().unwrap_or_else(|e| e.into_inner());
    if official_mode() { !cfg.enabled }
    else { cfg.enabled && !OFFICIAL_ORIGINS.iter().any(|o| cfg.server.starts_with(o)) }
}
fn scoped() -> bool { DEPTH.with(|v| v.get() > 0) && !READING.with(|v| v.get()) && active() }
struct Scope(bool);
impl Scope {
    fn enter() -> Self {
        let on = active();
        if on { DEPTH.with(|d| {
            if d.get()==0 {
                COUNTS.with(|c| *c.borrow_mut() = Availability::default());
                SOURCE_SEEN.with(|c| c.borrow_mut().clear());
                RELEASE_READ.with(|c| c.set(false));
            }
            d.set(d.get().saturating_add(1));
        }); }
        Self(on)
    }
}
impl Drop for Scope {
    fn drop(&mut self) {
        if self.0 {
            let outer = DEPTH.with(|d| { d.set(d.get().saturating_sub(1)); d.get()==0 });
            if outer {
                let lines = COUNTS.with(|c| c.borrow_mut().drain());
                for line in lines { emit(&line); }
            }
        }
    }
}
struct Reading;
impl Drop for Reading { fn drop(&mut self) { READING.with(|r| r.set(false)); } }
fn observe(f: impl FnOnce()) {
    if LINES.load(Ordering::Relaxed) > MAX_LINES || !scoped() || META.get().map_or(true,|r|unsafe{(r.thread_current)().is_null()}) || READING.with(|r| r.replace(true)) { return; }
    let _guard = Reading;
    READ_BUDGET.with(|b|b.set(2048));
    if std::panic::catch_unwind(std::panic::AssertUnwindSafe(f)).is_err() {
        emit("trace observation panicked; original game call unchanged");
    }
}
fn report(level: i32, s: &str) {
    // Write first, independent of Hachimi's logger and its configuration.
    let warnings = trainer_notes_log::write(s);
    log(level, &format!("[TRAINER NOTES TRACE] {s}"));
    for warning in warnings {
        log(2, &format!("[TRAINER NOTES TRACE] {warning}"));
        let _ = writeln!(std::io::stderr(), "[TRAINER NOTES TRACE] {warning}");
    }
}

pub fn startup_rejected(api_version: i32) {
    trainer_notes_log::initialize(None, "rejected");
    report(2, &format!("startup: Hachimi API version={api_version} rejected; requires >=3"));
}
pub fn startup(config: Option<&std::path::Path>, status: &str, api_version: i32, requested_redirect: bool) {
    let enabled = ENABLED.load(Ordering::Acquire);
    let region = region();
    let (redirect, official) = {
        let cfg = CONFIG.read().unwrap_or_else(|e| e.into_inner());
        (cfg.enabled, OFFICIAL_ORIGINS.iter().any(|o| cfg.server.starts_with(o)))
    };
    let allowed = ALLOW_OFFICIAL.load(Ordering::Acquire);
    let _ = OFFICIAL_MODE.set(choose_official(enabled, allowed, region == Region::Global, redirect || requested_redirect));
    let mode = if official_mode() { "official" } else if redirect && !official { "private" } else { "inactive" };
    trainer_notes_log::initialize(config, mode);
    let has_log = API.get().is_some_and(|a| a.log.is_some());
    report(3, &format!("startup: independent log v2; mode={mode}; Hachimi API={api_version}; Hachimi logger available={has_log}"));
    report(3, &format!("config path={} status={status}; trainer_notes_trace={enabled}; trainer_notes_trace_official={allowed}; region={region:?}; redirect={redirect}; requested_redirect={requested_redirect}; official_origin={official}",
        config.map(|p| p.display().to_string()).unwrap_or_else(|| "<unavailable>".into())));
    if !enabled {
        report(3, "diagnostic disabled by configuration; no Trainer Notes hooks or observations");
    }
}
pub fn lifecycle(s: &str) {
    if ENABLED.load(Ordering::Acquire) { report(3, s); }
}
fn emit(s: &str) {
    let n = LINES.fetch_add(1, Ordering::Relaxed);
    if n < MAX_LINES { report(3, s); }
    else if n == MAX_LINES { report(2, "log limit reached; restart for another trace"); }
}

// All reads use public IL2CPP reflection. No hardcoded collection layouts, offsets,
// object addresses in logs, writes, or arbitrary managed method calls.
struct Reflection {
    methods: unsafe extern "C" fn(Ptr, *mut Ptr) -> Mi,
    method_name: unsafe extern "C" fn(Mi) -> *const c_char,
    method_flags: unsafe extern "C" fn(Mi, *mut u32) -> u32,
    param_count: unsafe extern "C" fn(Mi) -> u32,
    param: unsafe extern "C" fn(Mi, u32) -> Ty,
    return_type: unsafe extern "C" fn(Mi) -> Ty,
    is_generic: unsafe extern "C" fn(Mi) -> bool,
    kind: unsafe extern "C" fn(Ty) -> i32,
    byref: unsafe extern "C" fn(Ty) -> bool,
    from_type: unsafe extern "C" fn(Ty) -> Ptr,
    class_name: unsafe extern "C" fn(Ptr) -> *const c_char,
    class_ns: unsafe extern "C" fn(Ptr) -> *const c_char,
    parent: unsafe extern "C" fn(Ptr) -> Ptr,
    nested: unsafe extern "C" fn(Ptr, *mut Ptr) -> Ptr,
    declaring: unsafe extern "C" fn(Ptr) -> Ptr,
    is_value: unsafe extern "C" fn(Ptr) -> bool,
    is_enum: unsafe extern "C" fn(Ptr) -> bool,
    enum_base: unsafe extern "C" fn(Ptr) -> Ty,
    rank: unsafe extern "C" fn(Ptr) -> u32,
    object_class: unsafe extern "C" fn(Ptr) -> Ptr,
    class_type: unsafe extern "C" fn(Ptr) -> Ty,
    field: unsafe extern "C" fn(Ptr, *const c_char) -> Field,
    field_type: unsafe extern "C" fn(Field) -> Ty,
    field_flags: unsafe extern "C" fn(Field) -> i32,
    field_value: unsafe extern "C" fn(Field, Ptr) -> Ptr,
    invoke: unsafe extern "C" fn(Mi, Ptr, *mut Ptr, *mut Ptr) -> Ptr,
    unbox: unsafe extern "C" fn(Ptr) -> Ptr,
    array_length: unsafe extern "C" fn(Ptr) -> usize,
    thread_current: unsafe extern "C" fn() -> Ptr,
}
impl Reflection {
    fn resolve() -> Result<Self,String> {
        macro_rules! e { ($s:literal) => { il2cpp($s).ok_or_else(|| format!("missing {}", $s))? }; }
        Ok(Self {
            methods:e!("il2cpp_class_get_methods"),method_name:e!("il2cpp_method_get_name"),
            method_flags:e!("il2cpp_method_get_flags"),param_count:e!("il2cpp_method_get_param_count"),
            param:e!("il2cpp_method_get_param"),return_type:e!("il2cpp_method_get_return_type"),
            is_generic:e!("il2cpp_method_is_generic"),kind:e!("il2cpp_type_get_type"),
            byref:e!("il2cpp_type_is_byref"),from_type:e!("il2cpp_class_from_type"),
            class_name:e!("il2cpp_class_get_name"),class_ns:e!("il2cpp_class_get_namespace"),
            parent:e!("il2cpp_class_get_parent"),nested:e!("il2cpp_class_get_nested_types"),
            declaring:e!("il2cpp_class_get_declaring_type"),
            is_value:e!("il2cpp_class_is_valuetype"),is_enum:e!("il2cpp_class_is_enum"),
            enum_base:e!("il2cpp_class_enum_basetype"),rank:e!("il2cpp_class_get_rank"),
            object_class:e!("il2cpp_object_get_class"),class_type:e!("il2cpp_class_get_type"),
            field:e!("il2cpp_class_get_field_from_name"),field_type:e!("il2cpp_field_get_type"),
            field_flags:e!("il2cpp_field_get_flags"),field_value:e!("il2cpp_field_get_value_object"),
            invoke:e!("il2cpp_runtime_invoke"),unbox:e!("il2cpp_object_unbox"),
            array_length:e!("il2cpp_array_length"),thread_current:e!("il2cpp_thread_current"),
        })
    }
    unsafe fn name(&self,k:Ptr)->String {
        if k.is_null() { return "<null>".into(); }
        format!("{}.{}", text((self.class_ns)(k)),text((self.class_name)(k)))
    }
    unsafe fn type_name(&self,t:Ty)->String {
        if t.is_null() { "<null>".into() } else { self.name((self.from_type)(t)) }
    }
    unsafe fn k(&self,t:Ty)->i32 { if t.is_null() || (self.byref)(t) { -1 } else { (self.kind)(t) } }
    unsafe fn reference(&self,t:Ty)->bool {
        if !matches!(self.k(t),0x0e|0x12|0x14|0x15|0x1c|0x1d) { return false; }
        let c=(self.from_type)(t); !c.is_null() && !(self.is_value)(c)
    }
    unsafe fn is_static(&self,m:Mi)->bool { let mut f=0; (self.method_flags)(m,&mut f)&0x10 != 0 }
    // Reject ambiguous overloads. For managed read access only, allow a parent method.
    unsafe fn find(&self,mut c:Ptr,n:&str,argc:u32,inherit:bool, check:impl Fn(Mi)->bool)->Option<Mi> {
        while !c.is_null() {
            let mut it=std::ptr::null_mut(); let mut found=None;
            loop {
                let m=(self.methods)(c,&mut it); if m.is_null(){break;}
                if text((self.method_name)(m))==n && (self.param_count)(m)==argc && !(self.is_generic)(m) && check(m) {
                    if found.is_some(){return None;} found=Some(m);
                }
            }
            if found.is_some() || !inherit {return found;}
            c=(self.parent)(c);
        }
        None
    }
    unsafe fn nested_class(&self,c:Ptr,name:&str)->Ptr {
        let mut it=std::ptr::null_mut();
        loop { let k=(self.nested)(c,&mut it); if k.is_null() || text((self.class_name)(k))==name {return k;} }
    }
    unsafe fn get_field(&self,mut c:Ptr,n:&str)->Option<Field> {
        let name=cstr(n);
        while !c.is_null(){
            let f=(self.field)(c,name.as_ptr());
            if !f.is_null(){
                return if (self.field_flags)(f)&0x10!=0 || self.k((self.field_type)(f))<0 {None}else{Some(f)};
            }
            c=(self.parent)(c);
        }
        None
    }
    unsafe fn read(&self,obj:Ptr,n:&str)->Option<Ptr> {
        if obj.is_null(){return None;}
        let f=self.get_field((self.object_class)(obj),n)?;
        Some((self.field_value)(f,obj))
    }
    unsafe fn call(&self,m:Mi,obj:Ptr,args:&mut[Ptr])->Option<Ptr> {
        if !READ_BUDGET.with(|b|{let n=b.get();if n==0{false}else{b.set(n-1);true}}){return None;}
        let mut exc=std::ptr::null_mut();
        let r=(self.invoke)(m,obj,if args.is_empty(){std::ptr::null_mut()}else{args.as_mut_ptr()},&mut exc);
        if exc.is_null(){Some(r)}else{None}
    }
    unsafe fn int(&self,obj:Ptr)->Option<i32> {
        if obj.is_null(){return None;} let c=(self.object_class)(obj);
        if self.k((self.class_type)(c))!=8{return None;}
        let p=(self.unbox)(obj); if p.is_null(){None}else{Some(*(p as *const i32))}
    }
    unsafe fn scalar(&self,obj:Ptr)->Option<String> {
        if obj.is_null(){return Some("null".into());}
        let c=(self.object_class)(obj);
        let t=if (self.is_enum)(c){(self.enum_base)(c)}else{(self.class_type)(c)};
        let p=self.unbox_scalar(obj,t)?;
        match self.k(t) {
            2=>Some((*(p as *const u8)!=0).to_string()),
            4=>Some((*(p as *const i8)).to_string()),5=>Some((*(p as *const u8)).to_string()),
            6=>Some((*(p as *const i16)).to_string()),7=>Some((*(p as *const u16)).to_string()),
            8=>Some((*(p as *const i32)).to_string()),9=>Some((*(p as *const u32)).to_string()),
            10=>Some((*(p as *const i64)).to_string()),11=>Some((*(p as *const u64)).to_string()),
            _=>None,
        }
    }
    unsafe fn unbox_scalar(&self,obj:Ptr,t:Ty)->Option<Ptr> {
        if !matches!(self.k(t),2|4|5|6|7|8|9|10|11){return None;}
        let p=(self.unbox)(obj); if p.is_null(){None}else{Some(p)}
    }
    // Array.GetValue(int) and List<T>.get_Item(int) are invoked only via il2cpp_runtime_invoke.
    // No guessed native generic ABI or array/vector layout.
    unsafe fn sequence(&self,obj:Ptr)->Result<(usize,Mi),String> {
        if obj.is_null(){return Err("null".into());}
        let c=(self.object_class)(obj); let name=self.name(c);
        if (self.rank)(c)==1 {
            let m=self.find(c,"GetValue",1,true,|m| !self.is_static(m) && self.k((self.param)(m,0))==8 && self.reference((self.return_type)(m))).ok_or("Array.GetValue(Int32) unavailable")?;
            return Ok(((self.array_length)(obj),m));
        }
        if name!="System.Collections.Generic.List`1" {return Err(format!("unsupported {name}"));}
        let count=self.find(c,"get_Count",0,false,|m| !self.is_static(m) && self.k((self.return_type)(m))==8).ok_or("Count unavailable")?;
        let n=self.call(count,obj,&mut[]).and_then(|v|self.int(v)).ok_or("Count failed")?;
        if n<0{return Err("negative count".into());}
        let item=self.find(c,"get_Item",1,false,|m| !self.is_static(m) && self.k((self.param)(m,0))==8 && self.k((self.return_type)(m))>1).ok_or("Item unavailable")?;
        Ok((n as usize,item))
    }
    unsafe fn item(&self,obj:Ptr,m:Mi,i:usize)->Option<Ptr> {let mut idx=i as i32; self.call(m,obj,&mut[(&mut idx as *mut i32).cast()])}
    unsafe fn master_id(&self,obj:Ptr)->Option<i32> {
        if obj.is_null(){return None;}
        let c=(self.object_class)(obj);
        if text((self.class_name)(c))!="CharaData" || self.name((self.declaring)(c))!="Gallop.MasterCharaData"{return None;}
        let f=self.get_field(c,"Id")?;
        if self.k((self.field_type)(f))!=8{return None;}
        self.int((self.field_value)(f,obj))
    }
    unsafe fn note(&self,obj:Ptr)->String {
        if obj.is_null(){return "null".into();}
        let c=(self.object_class)(obj);
        if self.name(c)!="Gallop.CharacterNoteInfo"{
            if let Some(id)=self.master_id(obj){return format!("id={id}");}
            let owner = self.name((self.declaring)(c));
            let short = text((self.class_name)(c));
            let getter = match (owner.as_str(), short.as_str()) {
                ("Gallop.WorkCharaData","CharaData") => Some("get_Id"),
                ("Gallop.WorkCardData","CardData") => Some("get_CardId"),
                ("Gallop.WorkSupportCardData","SupportCardData") => Some("get_SupportCardId"),
                _ => None,
            };
            if let Some(getter)=getter {
                let id = self.find(c,getter,0,false,|m|!self.is_static(m)&&self.k((self.return_type)(m))==8)
                    .and_then(|m|self.call(m,obj,&mut[])).and_then(|v|self.int(v));
                let master = match short.as_str() {
                    "CardData" => self.read(obj,"_masterCard"),
                    "SupportCardData" => self.read(obj,"_masterSupportCard"),
                    _ => None,
                };
                let chara = master.filter(|p| !p.is_null()).and_then(|p| {
                    let k=(self.object_class)(p);
                    let owner=self.name((self.declaring)(k));
                    if !matches!(owner.as_str(),"Gallop.MasterCardData"|"Gallop.MasterSupportCardData"){return None;}
                    let f=self.get_field(k,"CharaId")?;
                    if self.k((self.field_type)(f))!=8{return None;}
                    self.int((self.field_value)(f,p))
                });
                return format!("{short} id={} chara_id={}",id.map(|v|v.to_string()).unwrap_or("?".into()),chara.map(|v|v.to_string()).unwrap_or("?".into()));
            }
            return self.scalar(obj).unwrap_or_else(||format!("<{}>",self.name(c)));
        }
        let id=self.find(c,"get_Id",0,false,|m|!self.is_static(m)&&self.k((self.return_type)(m))==8)
            .and_then(|m|self.call(m,obj,&mut[])).and_then(|v|self.int(v));
        let have=self.read(obj,"<HaveChara>k__BackingField").and_then(|v|{
            if v.is_null() || self.k((self.class_type)((self.object_class)(v)))!=2 {None}else{self.scalar(v)}
        });
        format!("id={} HaveChara={}",id.map(|v|v.to_string()).unwrap_or("?".into()),have.unwrap_or("?".into()))
    }
    unsafe fn list(&self,obj:Ptr,depth:u32)->String {
        if obj.is_null(){return "null".into();}
        if let Some(s)=self.scalar(obj){return s;}
        if depth==0{return format!("<{}>",self.name((self.object_class)(obj)));}
        match self.sequence(obj) {
            Ok((n,m))=>{
                let mut out=Vec::new();
                for i in 0..n.min(MAX_ITEMS) {
                    out.push(match self.item(obj,m,i){
                        Some(v) if depth==1=>self.note(v),
                        Some(v)=>self.list(v,depth-1),
                        None=>"<read failed>".into(),
                    });
                }
                format!("count={n}{} [{}]",if n>MAX_ITEMS {" (truncated)"}else{""},out.join(", "))
            }
            Err(e)=>{
                // Dictionary fields vary by runtime. Read raw slots using boxed
                // reflection only, not inferred active filter state or dictionary layout.
                let c=(self.object_class)(obj);
                if self.name(c)=="System.Collections.Generic.Dictionary`2" {
                    let entries=self.read(obj,"_entries").or_else(||self.read(obj,"entries"));
                    let count=self.read(obj,"_count").or_else(||self.read(obj,"count")).and_then(|v|self.int(v));
                    if let (Some(a),Some(n))=(entries,count) {
                        if n>=0 {
                            if let Ok((len,m))=self.sequence(a) {
                                let mut rows=Vec::new();
                                for i in 0..len.min(n as usize).min(64) {
                                    if let Some(row)=self.item(a,m,i) {
                                        let key=self.read(row,"key").map(|v|self.list(v,depth-1)).unwrap_or("?".into());
                                        let val=self.read(row,"value").map(|v|self.list(v,depth-1)).unwrap_or("?".into());
                                        let hash=self.read(row,"hashCode").and_then(|v|self.scalar(v)).unwrap_or("?".into());
                                        let next=self.read(row,"next").and_then(|v|self.scalar(v)).unwrap_or("?".into());
                                        rows.push(format!("key={key} value={val} hash={hash} next={next}"));
                                    }
                                }
                                return format!("raw dictionary slots={n} (not active-state proof) [{}]",rows.join("; "));
                            }
                        }
                    }
                }
                format!("<{e}>")
            }
        }
    }
}
unsafe fn text(p:*const c_char)->String {if p.is_null(){String::new()}else{CStr::from_ptr(p).to_string_lossy().into_owned()}}
unsafe fn snapshot(label:&str,obj:Ptr) {
    let Some(r)=META.get() else{return};
    if (r.thread_current)().is_null() || obj.is_null() || r.name((r.object_class)(obj))!="Gallop.CharacterNoteSelectViewController"{return;}
    for f in ["_availableCharaIdArrayCache","_infoList"] {
        let data=r.read(obj,f).map(|p|r.list(p,1)).unwrap_or("<field unavailable>".into());
        emit(&format!("{label} {f}: {}",data.chars().take(16000).collect::<String>()));
    }
    // Read the live sort button from this controller, not the global preference
    // store. All three object classes must match the codedump. No getters are
    // needed for the view chain and nothing is saved/reset.
    if label.ends_with("AFTER") {
        let setting=r.read(obj,"_view").filter(|p|!p.is_null()&&r.name((r.object_class)(*p))=="Gallop.CharacterNoteSelectView")
            .and_then(|v|r.read(v,"<SortButton>k__BackingField"))
            .filter(|p|!p.is_null()&&r.name((r.object_class)(*p))=="Gallop.PartsListSortButton")
            .and_then(|v|r.read(v,"<Setting>k__BackingField"));
        if let Some(setting)=setting { filters(label,setting); }
        else {emit(&format!("{label} UI filter state unavailable")); }
    }
}
unsafe fn filters(label:&str,obj:Ptr) {
    let Some(r)=META.get() else{return};
    if obj.is_null() || r.name((r.object_class)(obj))!="Gallop.SortFilterSetting"{emit(&format!("{label} SortFilterSetting null/unknown"));return;}
    for n in ["Sort","SortChoices","IsAsc","Filters","FilterChoices","AdvancedFilter"]{
        let d=r.read(obj,n).map(|v|r.list(v,2)).unwrap_or("<field unavailable>".into());
        // Keep individual lines bounded for Hachimi's logger.
        emit(&format!("{label} SortFilterSetting {n}: {}", d.chars().take(10000).collect::<String>()));
    }
}

// Detours call the original exactly once, return the original result, and never
// hold a lock across the original. Only Windows x64 with this dump is accepted.
unsafe extern "C" fn create_void(this:Ptr,mi:Mi) {
    let original:unsafe extern "C" fn(Ptr,Mi)=std::mem::transmute(trampoline(&CREATE));
    let _scope=Scope::enter(); observe(||snapshot("CreateCharaList BEFORE",this));
    original(this,mi);
    observe(||snapshot("CreateCharaList AFTER",this));
}
unsafe extern "C" fn create_ref(this:Ptr,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,Mi)->Ptr=std::mem::transmute(trampoline(&CREATE));
    let _scope=Scope::enter(); observe(||snapshot("CreateCharaList BEFORE",this));
    let result=original(this,mi);
    observe(||{snapshot("CreateCharaList AFTER",this);if let Some(r)=META.get(){emit(&format!("CreateCharaList RETURN {}",r.list(result,1)));}});
    result
}
unsafe extern "C" fn scroll_void(this:Ptr,list:Ptr,mi:Mi) {
    let original:unsafe extern "C" fn(Ptr,Ptr,Mi)=std::mem::transmute(trampoline(&SCROLL));
    let _scope=Scope::enter();observe(||{snapshot("CreateScrollContents BEFORE",this);if let Some(r)=META.get(){emit(&format!("CreateScrollContents ARG {}",r.list(list,1)));}});
    original(this,list,mi);observe(||snapshot("CreateScrollContents AFTER",this));
}
unsafe extern "C" fn scroll_ref(this:Ptr,list:Ptr,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,Ptr,Mi)->Ptr=std::mem::transmute(trampoline(&SCROLL));
    let _scope=Scope::enter();observe(||{snapshot("CreateScrollContents BEFORE",this);if let Some(r)=META.get(){emit(&format!("CreateScrollContents ARG {}",r.list(list,1)));}});
    let result=original(this,list,mi);observe(||snapshot("CreateScrollContents AFTER",this));
    result
}
unsafe extern "C" fn init_next(this:Ptr,mi:Mi)->bool {
    let original:unsafe extern "C" fn(Ptr,Mi)->bool=std::mem::transmute(trampoline(&INIT));
    let _scope=Scope::enter();
    observe(||{if let Some(r)=META.get(){
        if r.read(this,"<>1__state").and_then(|v|r.int(v))==Some(0){
            if let Some(c)=r.read(this,"<>4__this"){snapshot("Initialize BEFORE",c);}
        }
    }});
    let result=original(this,mi);
    observe(||{if let Some(r)=META.get(){
        let state=r.read(this,"<>1__state").and_then(|v|r.int(v));
        if let Some(c)=r.read(this,"<>4__this"){
            if !result {snapshot("Initialize AFTER",c);}
            else if !c.is_null() && r.name((r.object_class)(c))=="Gallop.CharacterNoteSelectViewController" {
                let cache=r.read(c,"_availableCharaIdArrayCache").map(|v|r.list(v,1)).unwrap_or("<unavailable>".into());
                source_line(format!("Initialize yielded state={state:?} cache={cache}"));
            }
        }
    }});
    result
}
// The typed trampoline is selected only after the actual runtime types are
// verified. This avoids reading unspecified high bits of small ABI arguments.
trait TraceArg: Copy { unsafe fn label(self,r:&Reflection)->String; }
macro_rules! scalar_arg {($($t:ty),*)=>{$(impl TraceArg for $t{
    unsafe fn label(self,_:&Reflection)->String{self.to_string()}
})*};}
scalar_arg!(bool,i32,u32,i64,u64);
impl TraceArg for Ptr{
    unsafe fn label(self,r:&Reflection)->String{
        if self.is_null(){return "null".into();}
        if let Some(id)=r.master_id(self){format!("MasterCharaData.CharaData.Id={id}")}else{
            format!("<{}>",r.name((r.object_class)(self)))
        }
    }
}
unsafe extern "C" fn available<A:TraceArg,B:TraceArg>(a:A,b:B,mi:Mi)->bool {
    let original:unsafe extern "C" fn(A,B,Mi)->bool=std::mem::transmute(trampoline(&AVAILABLE));
    let result=original(a,b,mi);
    observe(||{if let Some(r)=META.get(){COUNTS.with(|c| c.borrow_mut().record(a.label(r),b.label(r),result));}});
    result
}
fn available_detour(a:i32,b:i32)->Option<Ptr>{
    fn second<A:TraceArg>(b:i32)->Option<Ptr>{
        match b{2=>Some(available::<A,bool> as Ptr),8=>Some(available::<A,i32> as Ptr),9=>Some(available::<A,u32> as Ptr),
            10=>Some(available::<A,i64> as Ptr),11=>Some(available::<A,u64> as Ptr),0x12=>Some(available::<A,Ptr> as Ptr),_=>None}
    }
    match a{2=>second::<bool>(b),8=>second::<i32>(b),9=>second::<u32>(b),10=>second::<i64>(b),11=>second::<u64>(b),0x12=>second::<Ptr>(b),_=>None}
}
unsafe extern "C" fn load_filter(tag:i32,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(i32,Mi)->Ptr=std::mem::transmute(trampoline(&FILTER_LOAD));
    let result=original(tag,mi);
    observe(||{emit(&format!("SortFilterSetting.Load tag={tag} (Trainer Notes scope)"));filters("Load",result);});
    result
}
unsafe extern "C" fn load_filter_instance(this:Ptr,tag:i32,mi:Mi) {
    let original:unsafe extern "C" fn(Ptr,i32,Mi)=std::mem::transmute(trampoline(&FILTER_LOAD));
    original(this,tag,mi);
    observe(||{emit(&format!("SortFilterSetting.Load tag={tag} (Trainer Notes scope)"));filters("Load",this);});
}
unsafe extern "C" fn load_filter_instance_ref(this:Ptr,tag:i32,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,i32,Mi)->Ptr=std::mem::transmute(trampoline(&FILTER_LOAD));
    let result=original(this,tag,mi);
    observe(||{emit(&format!("SortFilterSetting.Load tag={tag} (Trainer Notes scope)"));filters("Load",result);});
    result
}
// Read only actual results of original work-data calls occurring in the Notes scope.
fn source_line(line:String) {
    let status = SOURCE_SEEN.with(|seen| {
        let mut seen=seen.borrow_mut();
        if seen.contains(&line){return 0;}
        if seen.len()>=256{
            if seen.insert("<source limit reached>".into()){return 2;}else{return 0;}
        }
        seen.insert(line.clone());
        1
    });
    if status==1 {emit(&line);}
    else if status==2 {emit("source observation limit reached for this scope; remaining distinct rows omitted");}
}
unsafe fn release_snapshot(r:&Reflection,this:Ptr) {
    if RELEASE_READ.with(|v|v.get()) {return;}
    if !this.is_null() && r.name((r.object_class)(this))=="Gallop.WorkCardData" {
        RELEASE_READ.with(|v|v.set(true));
        let c=(r.object_class)(this);
        let data=r.get_field(c,"<ReleaseCardIdList>k__BackingField")
            .filter(|f|r.reference((r.field_type)(*f)))
            .map(|f|r.list((r.field_value)(f,this),1)).unwrap_or("<missing or non-reference field>".into());
        source_line(format!("source WorkCardData.ReleaseCardIdList (backing field; first instance per scope) {data}"));
    }
}
unsafe fn work_result(label:&str,this:Ptr,result:Ptr,arg:Option<i32>,cards:bool) {
    observe(||{if let Some(r)=META.get(){
        source_line(format!("source {label} arg={arg:?} RETURN {}",r.list(result,1).chars().take(24000).collect::<String>()));
        if cards {release_snapshot(r,this);}
    }});
}
unsafe extern "C" fn work_chara(this:Ptr,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,Mi)->Ptr=std::mem::transmute(trampoline(&WORK_CHARA));
    let result=original(this,mi);work_result("WorkCharaData.GetList",this,result,None,false);result
}
unsafe extern "C" fn work_support_chara(this:Ptr,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,Mi)->Ptr=std::mem::transmute(trampoline(&WORK_SUPPORT_CHARA));
    let result=original(this,mi);work_result("WorkSupportCardData.GetCharaIdList",this,result,None,false);result
}
unsafe extern "C" fn work_support_by_chara(this:Ptr,id:i32,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,i32,Mi)->Ptr=std::mem::transmute(trampoline(&WORK_SUPPORT_BY_CHARA));
    let result=original(this,id,mi);work_result("WorkSupportCardData.GetSupportCardListByCharaId",this,result,Some(id),false);result
}
unsafe extern "C" fn work_card(this:Ptr,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,Mi)->Ptr=std::mem::transmute(trampoline(&WORK_CARD));
    let result=original(this,mi);work_result("WorkCardData.GetCardList",this,result,None,true);result
}
unsafe extern "C" fn work_card_ids(this:Ptr,id:i32,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,i32,Mi)->Ptr=std::mem::transmute(trampoline(&WORK_CARD_IDS));
    let result=original(this,id,mi);work_result("WorkCardData.GetCardIdList",this,result,Some(id),true);result
}

unsafe extern "C" fn work_card_has(this:Ptr,id:i32,mi:Mi)->bool {
    let original:unsafe extern "C" fn(Ptr,i32,Mi)->bool=std::mem::transmute(trampoline(&WORK_CARD_HAS));
    let result=original(this,id,mi);
    observe(||{if let Some(r)=META.get(){
        source_line(format!("source WorkCardData.HasCardByCharaId arg={id} RETURN {result}"));
        release_snapshot(r,this);
    }});
    result
}

// Official mode has no Post, certificate or other redirect hooks. Bootstrap on
// the Notes-specific initializer; no managed invocation until the game calls it.
unsafe extern "C" fn official_bootstrap(this:Ptr,mi:Mi)->Ptr {
    let original:unsafe extern "C" fn(Ptr,Mi)->Ptr=std::mem::transmute(trampoline(&BOOTSTRAP));
    let _=std::panic::catch_unwind(||{
        if INSTALLED.get().is_none(){lifecycle("Notes initializer reached; installing diagnostics on game thread");install();}
    });
    let _scope=Scope::enter();
    original(this,mi)
}
fn try_official_bootstrap() {
    if !official_mode() || INSTALLED.get().is_some() {return;}
    let _guard=BOOTSTRAP_GUARD.lock().unwrap_or_else(|e|e.into_inner());
    if BOOTSTRAP.load(Ordering::Acquire)!=0 || INSTALLED.get().is_some(){return;}
    let result=std::panic::catch_unwind(||unsafe{
        if !cfg!(all(target_os="windows",target_arch="x86_64")){return Err("requires Windows x64".to_string());}
        let r=Reflection::resolve()?;
        let api=API.get().ok_or("no API")?;
        let image=api.get_image.ok_or("no image lookup")?(c"umamusume.dll".as_ptr());
        if image.is_null(){return Err("umamusume.dll not ready".into());}
        let c=api.get_class.ok_or("no class lookup")?(image,c"Gallop".as_ptr(),c"CharacterNoteSelectViewController".as_ptr());
        if c.is_null(){return Err("Notes controller not ready".into());}
        let m=r.find(c,"InitializeEachPlayIn",0,false,|_|true).ok_or("initializer missing/ambiguous")?;
        let t=(r.return_type)(m);
        let name=r.type_name(t);
        emit(&format!("official bootstrap signature static={} argc=0 return={name}",r.is_static(m)));
        if r.is_static(m) || !r.reference(t) || name!="System.Collections.IEnumerator" {
            return Err("unsupported initializer signature".into());
        }
        if !place(&r,c,m,"InitializeEachPlayIn",0,0x5081400,official_bootstrap as Ptr,&BOOTSTRAP){
            return Err("bootstrap hook rejected".into());
        }
        Ok(())
    });
    match result {Ok(Ok(()))=>lifecycle("official Notes-only bootstrap ready"),Ok(Err(e))=>emit(&format!("official bootstrap unavailable: {e}; callback may retry")),Err(_)=>emit("official bootstrap reflection panicked")}
}
unsafe extern "C" fn official_game_ready(_:Ptr) {
    let _=std::panic::catch_unwind(||{
        lifecycle("official game-initialized callback received");install();try_official_bootstrap();
    });
}
pub fn start_official() {
    lifecycle("official observation only: redirect, network, TLS, custom master, gameplay and menu hooks bypassed; restart to change mode");
    // The host may not have attached this thread yet, or may load late.
    // Avoid a premature one-shot install; only metadata is used by bootstrap.
    try_official_bootstrap();
    let registered=API.get().and_then(|a|a.on_game_init).map(|reg|unsafe{reg(Some(official_game_ready),std::ptr::null_mut())});
    lifecycle(&format!("official game-init callback registered={registered:?}"));
}
unsafe fn place(r:&Reflection,c:Ptr,m:Mi,n:&str,argc:i32,rva:usize,detour:Ptr,slot:&AtomicUsize)->bool{
    let Some(get)=API.get().and_then(|a|a.get_method_addr)else{return false;};
    let address=get(c,cstr(n).as_ptr(),argc) as usize;
    let base=export_module_base("GameAssembly.dll");
    // Match pointer resolved from MethodInfo as well as Hachimi name lookup.
    if base==0 || address==0 || address!=base.saturating_add(rva) || !writable_or_code(address as *const u8,1) || !writable_or_code(m.cast(),std::mem::size_of::<usize>()) || *(m as *const usize)!=address {
        emit(&format!("SKIP {n}: address/TSV mismatch"));return false;
    }
    let t=interceptor_hook(address,detour);
    if t==0{emit(&format!("SKIP {n}: interceptor refused"));return false;}
    slot.store(t,Ordering::Release);
    emit(&format!("installed {}.{n} argc={argc} return={}",r.name(c),r.type_name((r.return_type)(m))));
    true
}

pub fn install() {
    if !active() {
        if ENABLED.load(Ordering::Acquire) && !INACTIVE_REPORTED.swap(true, Ordering::AcqRel) {
            emit("installation deferred: requires Global + private redirect, or explicit official observation at startup with redirect off");
        }
        return;
    }
    if INSTALLED.get().is_some(){return;}
    // Hachimi may call game-init off the managed thread; retry on the first API call.
    if let Some(current)=il2cpp::<unsafe extern "C" fn()->Ptr>("il2cpp_thread_current"){
        if unsafe{current()}.is_null(){
            if !WAIT_REPORTED.swap(true, Ordering::AcqRel) {
                emit("installation deferred: current thread not attached to IL2CPP; will retry");
            }
            return;
        }
    }
    if INSTALLED.set(()).is_err(){return;}
    emit("installation attempt: validating IL2CPP reflection, types and addresses");
    let result=std::panic::catch_unwind(||unsafe{install_inner()});
    match result {Ok(Ok(()))=>{},Ok(Err(e))=>emit(&format!("disabled: {e}")),Err(_)=>emit("disabled: reflection panicked")}
}
unsafe fn install_inner()->Result<(),String> {
    if !cfg!(all(target_os="windows",target_arch="x86_64")){return Err("requires Windows x64".into());}
    let r=Reflection::resolve()?;
    emit("IL2CPP reflection exports resolved");
    if (r.thread_current)().is_null(){return Err("not on attached IL2CPP thread; restart game".into());}
    let api=API.get().ok_or("no API")?;
    let image=api.get_image.ok_or("no image lookup")?(c"umamusume.dll".as_ptr());
    if image.is_null(){return Err("umamusume.dll missing".into());}
    let class=|n:&str|api.get_class.map(|f|f(image,c"Gallop".as_ptr(),cstr(n).as_ptr())).unwrap_or(std::ptr::null_mut());
    let controller=class("CharacterNoteSelectViewController");
    let note=class("CharacterNoteInfo");
    if controller.is_null()||note.is_null(){return Err("Trainer Notes classes missing".into());}
    let cache=r.get_field(controller,"_availableCharaIdArrayCache").ok_or("cache field missing")?;
    let info=r.get_field(controller,"_infoList").ok_or("info field missing")?;
    if !r.reference((r.field_type)(cache))||!r.reference((r.field_type)(info)){return Err("unexpected collection field type".into());}
    let info_class=(r.from_type)((r.field_type)(info));let cache_class=(r.from_type)((r.field_type)(cache));
    let have=r.get_field(note,"<HaveChara>k__BackingField").ok_or("HaveChara field missing")?;
    if r.k((r.field_type)(have))!=2 || r.find(note,"get_Id",0,false,|m|!r.is_static(m)&&r.k((r.return_type)(m))==8).is_none(){
        return Err("CharacterNoteInfo signature mismatch".into());
    }
    emit(&format!("fields cache={} info={} HaveChara=Boolean",r.name(cache_class),r.name(info_class)));
    let _=META.set(r);let r=META.get().ok_or("reflection unavailable")?;
    let col=|t:Ty|{
        if !r.reference(t){return false;}
        let c=(r.from_type)(t);
        [info_class,cache_class].contains(&c) || (r.rank)(c)==1 ||
            matches!(r.name(c).as_str(),"System.Collections.Generic.List`1"|"System.Collections.Generic.IList`1"|"System.Collections.Generic.IEnumerable`1"|"System.Collections.Generic.IReadOnlyList`1")
    };
    // Discover even unsupported signatures to make the next diagnostic actionable.
    let candidate=|c:Ptr,n:&str,a:u32| {
        let found = r.find(c,n,a,false,|_|true);
        if found.is_none() { emit(&format!("SKIP {n}: candidate missing or ambiguous (argc={a})")); }
        found
    };
    let describe=|n:&str,m:Mi|{let args=(0..(r.param_count)(m)).map(|i|r.type_name((r.param)(m,i))).collect::<Vec<_>>();emit(&format!("signature {n} static={} args={args:?} return={}",r.is_static(m),r.type_name((r.return_type)(m))));};
    let mut scoped_hooks=0;
    if let Some(m)=candidate(controller,"CreateCharaList",0){
        describe("CreateCharaList",m);let t=(r.return_type)(m);
        let d=if r.is_static(m){None}else if r.k(t)==1{Some(create_void as Ptr)}else if col(t){Some(create_ref as Ptr)}else{None};
        if let Some(d)=d{if place(r,controller,m,"CreateCharaList",0,0x5081cb0,d,&CREATE){scoped_hooks+=1;}}else{emit("SKIP CreateCharaList: unsupported signature");}
    }
    if let Some(m)=candidate(controller,"CreateScrollContents",1){
        describe("CreateScrollContents",m);
        let t=(r.return_type)(m);
        let d=if r.is_static(m)||!col((r.param)(m,0)){None}else if r.k(t)==1{Some(scroll_void as Ptr)}else if r.reference(t){Some(scroll_ref as Ptr)}else{None};
        if let Some(d)=d{if place(r,controller,m,"CreateScrollContents",1,0x5081f60,d,&SCROLL){scoped_hooks+=1;}}
        else{emit("SKIP CreateScrollContents: unsupported signature");}
    }
    let init=r.nested_class(controller,"<InitializeEachPlayIn>d__12");
    if init.is_null(){emit("SKIP MoveNext: InitializeEachPlayIn state machine missing");}
    if !init.is_null(){if let Some(m)=candidate(init,"MoveNext",0){
        describe("InitializeEachPlayIn.MoveNext",m);
        if !r.is_static(m)&&r.k((r.return_type)(m))==2 {
            if place(r,init,m,"MoveNext",0,0x50839e0,init_next as Ptr,&INIT){scoped_hooks+=1;}
        }else{emit("SKIP MoveNext: unsupported signature");}
    }}
    if scoped_hooks==0{return Err("no validated scoped entry points".into());}
    let sources: [(&str,&str,u32,usize,Ptr,&AtomicUsize);5]=[
        ("WorkCharaData","GetList",0,0x4612740,work_chara as Ptr,&WORK_CHARA),
        ("WorkSupportCardData","GetCharaIdList",0,0x4702300,work_support_chara as Ptr,&WORK_SUPPORT_CHARA),
        ("WorkSupportCardData","GetSupportCardListByCharaId",1,0x47026c0,work_support_by_chara as Ptr,&WORK_SUPPORT_BY_CHARA),
        ("WorkCardData","GetCardList",0,0x4600190,work_card as Ptr,&WORK_CARD),
        ("WorkCardData","GetCardIdList",1,0x46006d0,work_card_ids as Ptr,&WORK_CARD_IDS),
    ];
    for (cn,n,argc,rva,d,slot) in sources {
        let c=class(cn);
        if c.is_null(){emit(&format!("SKIP source {cn}.{n}: class missing"));continue;}
        let full=format!("{cn}.{n}");
        if let Some(m)=candidate(c,n,argc) {
            describe(&full,m);
            if !r.is_static(m)&&col((r.return_type)(m))&&(argc==0||r.k((r.param)(m,0))==8) {
                place(r,c,m,n,argc as i32,rva,d,slot);
            }else{emit(&format!("SKIP source {full}: unsupported signature"));}
        }
    }
    let cards=class("WorkCardData");
    if !cards.is_null(){if let Some(m)=candidate(cards,"HasCardByCharaId",1){
        describe("WorkCardData.HasCardByCharaId",m);
        if !r.is_static(m)&&r.k((r.param)(m,0))==8&&r.k((r.return_type)(m))==2 {
            place(r,cards,m,"HasCardByCharaId",1,0x46005f0,work_card_has as Ptr,&WORK_CARD_HAS);
        }else{emit("SKIP WorkCardData.HasCardByCharaId: unsupported signature");}
    }}
    if !cards.is_null(){if let Some(m)=candidate(cards,"get_ReleaseCardIdList",0){
        describe("WorkCardData.get_ReleaseCardIdList",m);
        emit("SKIP get_ReleaseCardIdList: shared native RVA in TSV; observe backing field on actual WorkCardData instance");
    }}
    let master=class("MasterDataUtil");
    if master.is_null(){emit("SKIP IsAvailableChara: MasterDataUtil missing");}
    if !master.is_null(){if let Some(m)=candidate(master,"IsAvailableChara",2){
        describe("IsAvailableChara",m);
        let abi=|t:Ty|if r.reference(t){0x12}else{r.k(t)};
        let a=abi((r.param)(m,0));let b=abi((r.param)(m,1));
        if r.is_static(m)&&r.k((r.return_type)(m))==2&&[2,8,9,10,11,0x12].contains(&a)&&[2,8,9,10,11,0x12].contains(&b){
            if let Some(d)=available_detour(a,b){
                place(r,master,m,"IsAvailableChara",2,0x45b48f0,d,&AVAILABLE);
            }
        }else{emit("SKIP IsAvailableChara: unsupported signature");}
    }}
    let closure=r.nested_class(controller,"<>c");
    if closure.is_null(){emit("SKIP CreateCharaList lambda: closure class missing");}
    if !closure.is_null(){if let Some(m)=candidate(closure,"<CreateCharaList>b__19_0",1){
        describe("CreateCharaList mapping (dictionary entry -> CharacterNoteInfo)",m);
        emit("SKIP CreateCharaList mapping: KeyValuePair value-type native ABI not validated; observing resulting _infoList instead");
    }}
    let sort=class("SortFilterSetting");
    if sort.is_null(){emit("SKIP SortFilterSetting.Load: class missing");}
    if !sort.is_null(){let tag=r.nested_class(sort,"SaveTag");
        if let Some(m)=candidate(sort,"Load",1){
            describe("SortFilterSetting.Load",m);
            let p=(r.param)(m,0);let ret=(r.return_type)(m);
            if !tag.is_null()&&r.k(p)>=0&&(r.from_type)(p)==tag&&(r.is_enum)(tag)&&r.k((r.enum_base)(tag))==8{
                let sort_ref=r.reference(ret)&&(r.from_type)(ret)==sort;
                let d=if r.is_static(m)&&sort_ref{Some(load_filter as Ptr)}
                    else if !r.is_static(m)&&r.k(ret)==1{Some(load_filter_instance as Ptr)}
                    else if !r.is_static(m)&&sort_ref{Some(load_filter_instance_ref as Ptr)}else{None};
                if let Some(d)=d{place(r,sort,m,"Load",1,0x48bd510,d,&FILTER_LOAD);}
                else{emit("SKIP SortFilterSetting.Load return: unsupported signature");}
            }else{emit("SKIP SortFilterSetting.Load: unsupported signature");}
        }
    }
    emit("ready; scope only Trainer Notes; missing or SKIP means no detour installed for that method");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn disabled_by_default() { assert!(!ENABLED.load(Ordering::Acquire)); assert!(!ALLOW_OFFICIAL.load(Ordering::Acquire)); }
    #[test]
    fn official_mode_explicit_and_global_only() {
        for enabled in [false,true] { for allow in [false,true] { for global in [false,true] { for redirect in [false,true] {
            assert_eq!(choose_official(enabled,allow,global,redirect),enabled&&allow&&global&&!redirect);
        }}}}
    }
    #[test]
    fn availability_dispatch_rejects_non_scalar_slots() {
        for a in [2,8,9,10,11,0x12] { for b in [2,8,9,10,11,0x12] {
            assert!(available_detour(a,b).is_some());
        }}
        for k in [-1,1,0x0c,0x0d,0x10,0x11,0x15] {
            assert!(available_detour(k,8).is_none());
            assert!(available_detour(8,k).is_none());
        }
    }
}
