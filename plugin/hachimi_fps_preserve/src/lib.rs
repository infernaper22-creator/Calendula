//! Read-only diagnostic. No time setters, game state writes, network or server hooks.
use std::{
    collections::{HashMap, HashSet},
    ffi::{c_char, c_void, CStr, CString},
    fs::{self, File, OpenOptions},
    io::Write,
    path::PathBuf,
    ptr,
    sync::{
        atomic::{AtomicBool, AtomicUsize, Ordering},
        Mutex, OnceLock,
    },
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
type P = *mut c_void;
type GetApi = unsafe extern "C" fn(*const c_char) -> P;
const VOID: i32 = 1;
const BOOL: i32 = 2;
const I4: i32 = 8;
const R4: i32 = 12;
const CORE: &str = "UnityEngine.CoreModule.dll";
const UMA: &str = "umamusume.dll";
const MAX_WINDOWS: u32 = 7200;
unsafe fn sym<T: Copy>(get: GetApi, n: &str) -> Option<T> {
    let s = CString::new(n).ok()?;
    let p = get(s.as_ptr());
    if p.is_null() {
        None
    } else {
        Some(std::mem::transmute_copy(&p))
    }
}
unsafe fn c(s: &str) -> CString {
    CString::new(s).unwrap()
}
struct Api {
    image: unsafe extern "C" fn(*const c_char) -> P,
    class: unsafe extern "C" fn(P, *const c_char, *const c_char) -> P,
    addr: unsafe extern "C" fn(P, *const c_char, i32) -> P,
    instance: unsafe extern "C" fn() -> P,
    interceptor: unsafe extern "C" fn(P) -> P,
    hook: unsafe extern "C" fn(P, P, P) -> P,
    methods: unsafe extern "C" fn(P, *mut P) -> P,
    name: unsafe extern "C" fn(P) -> *const c_char,
    count: unsafe extern "C" fn(P) -> u32,
    flags: unsafe extern "C" fn(P, *mut u32) -> u32,
    generic: unsafe extern "C" fn(P) -> bool,
    ret: unsafe extern "C" fn(P) -> P,
    param: unsafe extern "C" fn(P, u32) -> P,
    kind: unsafe extern "C" fn(P) -> i32,
    byref: unsafe extern "C" fn(P) -> bool,
    field: unsafe extern "C" fn(P, *const c_char) -> P,
    field_ty: unsafe extern "C" fn(P) -> P,
    field_flags: unsafe extern "C" fn(P) -> i32,
    field_read: unsafe extern "C" fn(P, P, P),
    invoke: unsafe extern "C" fn(P, P, *mut P, *mut P) -> P,
    unbox: unsafe extern "C" fn(P) -> P,
    domain: unsafe extern "C" fn() -> P,
    assemblies: unsafe extern "C" fn(P, *mut usize) -> *const P,
    assembly_image: unsafe extern "C" fn(P) -> P,
    class_count: unsafe extern "C" fn(P) -> usize,
    image_class: unsafe extern "C" fn(P, usize) -> P,
    current: unsafe extern "C" fn() -> P,
    attach: unsafe extern "C" fn(P) -> P,
    detach: unsafe extern "C" fn(P),
}
impl Api {
    unsafe fn load(get: GetApi) -> Option<Self> {
        let resolve: unsafe extern "C" fn(*const c_char) -> P = sym(get, "il2cpp_resolve_symbol")?;
        macro_rules! a {
            ($n:literal) => {
                sym(get, $n)?
            };
        }
        macro_rules! e {
            ($n:literal) => {
                sym(resolve, $n)?
            };
        }
        Some(Self {
            image: a!("il2cpp_get_assembly_image"),
            class: a!("il2cpp_get_class"),
            addr: a!("il2cpp_get_method_addr"),
            instance: a!("hachimi_instance"),
            interceptor: a!("hachimi_get_interceptor"),
            hook: a!("interceptor_hook"),
            methods: e!("il2cpp_class_get_methods"),
            name: e!("il2cpp_method_get_name"),
            count: e!("il2cpp_method_get_param_count"),
            flags: e!("il2cpp_method_get_flags"),
            generic: e!("il2cpp_method_is_generic"),
            ret: e!("il2cpp_method_get_return_type"),
            param: e!("il2cpp_method_get_param"),
            kind: e!("il2cpp_type_get_type"),
            byref: e!("il2cpp_type_is_byref"),
            field: e!("il2cpp_class_get_field_from_name"),
            field_ty: e!("il2cpp_field_get_type"),
            field_flags: e!("il2cpp_field_get_flags"),
            field_read: e!("il2cpp_field_get_value"),
            invoke: e!("il2cpp_runtime_invoke"),
            unbox: e!("il2cpp_object_unbox"),
            domain: e!("il2cpp_domain_get"),
            assemblies: e!("il2cpp_domain_get_assemblies"),
            assembly_image: e!("il2cpp_assembly_get_image"),
            class_count: e!("il2cpp_image_get_class_count"),
            image_class: e!("il2cpp_image_get_class"),
            current: e!("il2cpp_thread_current"),
            attach: e!("il2cpp_thread_attach"),
            detach: e!("il2cpp_thread_detach"),
        })
    }
    unsafe fn ty(&self, t: P) -> i32 {
        if t.is_null() || (self.byref)(t) {
            -1
        } else {
            (self.kind)(t)
        }
    }
    unsafe fn class(&self, image: &str, ns: &str, name: &str) -> P {
        let i = (self.image)(c(image).as_ptr());
        if i.is_null() {
            ptr::null_mut()
        } else {
            (self.class)(i, c(ns).as_ptr(), c(name).as_ptr())
        }
    }
    // Return exact declaration, rejecting same-name/arity ambiguities even if only one matches type.
    unsafe fn find(&self, k: P, n: &str, arity: u32) -> Option<P> {
        if k.is_null() {
            return None;
        }
        let mut it = ptr::null_mut();
        let mut result = None;
        loop {
            let m = (self.methods)(k, &mut it);
            if m.is_null() {
                break;
            }
            let name = (self.name)(m);
            if !name.is_null()
                && CStr::from_ptr(name).to_bytes() == n.as_bytes()
                && (self.count)(m) == arity
            {
                if result.is_some() {
                    return None;
                }
                result = Some(m)
            }
        }
        result
    }
    unsafe fn signature(&self, m: P, static_: bool, ret: i32, args: &[i32]) -> bool {
        let mut impl_flags = 0;
        let flags = (self.flags)(m, &mut impl_flags);
        (flags & 0x10 != 0) == static_
            && flags & 0x400 == 0
            && !(self.generic)(m)
            && self.ty((self.ret)(m)) == ret
            && (self.count)(m) == args.len() as u32
            && args
                .iter()
                .enumerate()
                .all(|(i, t)| self.ty((self.param)(m, i as u32)) == *t)
    }
    unsafe fn field(&self, k: P, name: &str, kind: i32) -> usize {
        if k.is_null() {
            return 0;
        }
        let p = (self.field)(k, c(name).as_ptr());
        if p.is_null() || (self.field_flags)(p) & 0x10 != 0 || self.ty((self.field_ty)(p)) != kind {
            0
        } else {
            p as usize
        }
    }
    unsafe fn read<T: Copy + Default>(&self, obj: P, field: usize) -> Option<T> {
        if obj.is_null() || field == 0 || (self.current)().is_null() {
            return None;
        }
        let mut v = T::default();
        (self.field_read)(obj, field as P, &mut v as *mut T as P);
        Some(v)
    }
    unsafe fn scalar<T: Copy>(&self, m: usize) -> Option<T> {
        if m == 0 || (self.current)().is_null() {
            return None;
        }
        let mut exc = ptr::null_mut();
        let v = (self.invoke)(m as P, ptr::null_mut(), ptr::null_mut(), &mut exc);
        if !exc.is_null() || v.is_null() {
            return None;
        }
        let raw = (self.unbox)(v);
        if raw.is_null() {
            None
        } else {
            Some(ptr::read_unaligned(raw as *const T))
        }
    }
}
static API: OnceLock<Api> = OnceLock::new();
#[derive(Default, Clone, Copy)]
struct Stat {
    n: u64,
    sum: f64,
    min: f64,
    max: f64,
    invalid: u64,
}
impl Stat {
    fn add(&mut self, v: f64) {
        if !v.is_finite() {
            self.invalid += 1;
            return;
        }
        if self.n == 0 {
            self.min = v;
            self.max = v
        } else {
            self.min = self.min.min(v);
            self.max = self.max.max(v)
        }
        self.n += 1;
        self.sum += v
    }
    fn json(&self) -> String {
        if self.n == 0 {
            format!("{{\"n\":0,\"invalid\":{}}}", self.invalid)
        } else {
            format!("{{\"n\":{},\"mean\":{:.9},\"min\":{:.9},\"max\":{:.9},\"sum\":{:.9},\"invalid\":{}}}",self.n,self.sum/self.n as f64,self.min,self.max,self.sum,self.invalid)
        }
    }
}
const METRICS: [&str; 14] = [
    "fixed_delta_call",
    "fixed_unscaled_call",
    "home_delta_call",
    "home_unscaled_call",
    "model_delta_getter",
    "model_original_delta_getter",
    "race_main_delta",
    "race_cutin_delta",
    "live_delta",
    "live_current_time",
    "live_music_time",
    "fixed_interval",
    "time_scale",
    "unity_target_fps",
];
const COUNTS: [&str; 7] = [
    "fixed_update",
    "home_update",
    "frame_rate_reflection",
    "model_delta_getter",
    "model_original_getter",
    "race_update",
    "live_update",
];
#[derive(Default)]
struct Bucket {
    stats: [Stat; 14],
    counts: [u64; 7],
}
struct State {
    file: File,
    start: Instant,
    last: Instant,
    windows: u32,
    started_sampling: bool,
    bucket: Bucket,
    frame: Option<(i32, Instant)>,
    gallop: Option<(Option<i32>, Option<f32>, Instant)>,
    last_scope_sample: [Option<Instant>; 2],
    failed: bool,
}
static STATE: OnceLock<Mutex<State>> = OnceLock::new();
static DROPPED: AtomicUsize = AtomicUsize::new(0);
static RUN: AtomicBool = AtomicBool::new(false);
fn emit(s: &str) {
    if let Some(lock) = STATE.get() {
        if let Ok(mut st) = lock.lock() {
            if !st.failed && (writeln!(st.file, "{s}").and_then(|_| st.file.flush())).is_err() {
                st.failed = true;
                RUN.store(false, Ordering::Release)
            }
        }
    }
}
fn note(s: &str) {
    emit(&format!(
        "{{\"type\":\"status\",\"message\":\"{}\"}}",
        escape(s)
    ))
}
fn escape(s: &str) -> String {
    s.chars()
        .flat_map(|x| match x {
            '"' => "\\\"".chars().collect::<Vec<_>>(),
            '\\' => "\\\\".chars().collect(),
            '\n' => "\\n".chars().collect(),
            '\r' => "\\r".chars().collect(),
            x if x.is_control() => vec![' '],
            x => vec![x],
        })
        .collect()
}
fn numeric(v: Option<f64>) -> String {
    v.filter(|x| x.is_finite())
        .map(|x| format!("{x:.9}"))
        .unwrap_or("null".into())
}
fn fps(prev: i32, cur: i32, elapsed: f64) -> Option<f64> {
    if prev < 0 || cur < prev || elapsed <= 0.0 {
        None
    } else {
        Some((cur - prev) as f64 / elapsed)
    }
}
#[derive(Default)]
struct Reads {
    frame: usize,
    delta: usize,
    unscaled: usize,
    fixed: usize,
    scale: usize,
    target: usize,
    gallop_fps: usize,
    gallop_time: usize,
    race_main: usize,
    race_cutin: usize,
    live_delta: usize,
    live_current: usize,
    live_music: usize,
}
static READS: OnceLock<Reads> = OnceLock::new();
fn with_state(f: impl FnOnce(&mut State)) {
    if !RUN.load(Ordering::Acquire) {
        return;
    }
    if let Some(l) = STATE.get() {
        match l.try_lock() {
            Ok(mut s) => {
                if !s.failed {
                    f(&mut s)
                }
            }
            Err(_) => {
                DROPPED.fetch_add(1, Ordering::Relaxed);
            }
        }
    }
}
fn tick(kind: usize) {
    let (Some(a), Some(r)) = (API.get(), READS.get()) else {
        return;
    };
    with_state(|s| {
        s.bucket.counts[kind] += 1;
        let now = Instant::now();
        if !s.started_sampling {
            s.started_sampling = true;
            s.last = now;
            s.frame = unsafe { a.scalar::<i32>(r.frame) }.map(|v| (v, now));
        }
        let elapsed = now.duration_since(s.last).as_secs_f64();
        // Separate fixed and Home frame context: never mistake FixedUpdate deltaTime for render delta.
        if kind <= 1
            && s.last_scope_sample[kind].map_or(true, |x| {
                now.duration_since(x) >= Duration::from_millis(100)
            })
        {
            s.last_scope_sample[kind] = Some(now);
            unsafe {
                for (id, m) in [(kind * 2, r.delta), (kind * 2 + 1, r.unscaled)] {
                    if let Some(v) = a.scalar::<f32>(m) {
                        s.bucket.stats[id].add(v as f64)
                    }
                }
            }
        }
        if elapsed < 1.0 {
            return;
        }
        if s.windows >= MAX_WINDOWS {
            RUN.store(false, Ordering::Release);
            return;
        }
        let frame = unsafe { a.scalar::<i32>(r.frame) };
        let rendered_fps = match (s.frame, frame) {
            (Some((p, t)), Some(f)) => fps(p, f, now.duration_since(t).as_secs_f64()),
            _ => None,
        };
        s.frame = frame.map(|f| (f, now));
        unsafe {
            for (id, m) in [(11, r.fixed), (12, r.scale)] {
                if let Some(v) = a.scalar::<f32>(m) {
                    s.bucket.stats[id].add(v as f64)
                }
            }
            if let Some(v) = a.scalar::<i32>(r.target) {
                s.bucket.stats[13].add(v as f64)
            }
        }
        let (gf, gt, age) = s
            .gallop
            .map(|(f, t, at)| {
                (
                    f.map(|v| v as f64),
                    t.map(|v| v as f64),
                    Some(now.duration_since(at).as_secs_f64()),
                )
            })
            .unwrap_or((None, None, None));
        let counts = COUNTS
            .iter()
            .zip(s.bucket.counts)
            .map(|(n, v)| format!("\"{n}\":{v}"))
            .collect::<Vec<_>>()
            .join(",");
        let metrics = METRICS
            .iter()
            .zip(s.bucket.stats)
            .map(|(n, v)| format!("\"{n}\":{}", v.json()))
            .collect::<Vec<_>>()
            .join(",");
        let line=format!("{{\"type\":\"window\",\"t\":{:.6},\"elapsed\":{elapsed:.6},\"rendered_fps\":{},\"gallop_fps\":{},\"gallop_frame_time\":{},\"gallop_age_s\":{},\"dropped\":{},\"counts\":{{{counts}}},\"metrics\":{{{metrics}}}}}",now.duration_since(s.start).as_secs_f64(),numeric(rendered_fps),numeric(gf),numeric(gt),numeric(age),DROPPED.swap(0,Ordering::Relaxed));
        if writeln!(s.file, "{line}")
            .and_then(|_| s.file.flush())
            .is_err()
        {
            s.failed = true;
            RUN.store(false, Ordering::Release)
        }
        s.bucket = Bucket::default();
        s.last = now;
        s.windows += 1;
    })
}
fn stat(index: usize, count: usize, v: f32) {
    with_state(|s| {
        s.bucket.counts[count] += 1;
        s.bucket.stats[index].add(v as f64)
    })
}
// All hooks forward original object, arguments, trailing MethodInfo and return value unchanged.
// Publication: MinHook enables before its API returns; a racing detour waits for its own trampoline.
fn trampoline(slot: &AtomicUsize) -> usize {
    loop {
        let p = slot.load(Ordering::Acquire);
        if p != 0 {
            return p;
        }
        std::hint::spin_loop()
    }
}
static FIXED: AtomicUsize = AtomicUsize::new(0);
static HOME: AtomicUsize = AtomicUsize::new(0);
static REFLECT: AtomicUsize = AtomicUsize::new(0);
static MODEL: AtomicUsize = AtomicUsize::new(0);
static ORIGINAL: AtomicUsize = AtomicUsize::new(0);
static RACE: AtomicUsize = AtomicUsize::new(0);
static LIVE: AtomicUsize = AtomicUsize::new(0);
fn observe(f: impl FnOnce()) {
    let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(f));
}
unsafe extern "C" fn fixed(obj: P, mi: P) {
    let f: unsafe extern "C" fn(P, P) = std::mem::transmute(trampoline(&FIXED));
    f(obj, mi);
    observe(|| tick(0))
}
unsafe extern "C" fn home(obj: P, mi: P) {
    let f: unsafe extern "C" fn(P, P) = std::mem::transmute(trampoline(&HOME));
    f(obj, mi);
    observe(|| tick(1))
}
unsafe extern "C" fn reflection(obj: P, mi: P) {
    let f: unsafe extern "C" fn(P, P) = std::mem::transmute(trampoline(&REFLECT));
    f(obj, mi);
    observe(|| {
        if let (Some(a), Some(r)) = (API.get(), READS.get()) {
            with_state(|s| {
                s.bucket.counts[2] += 1;
                s.gallop = Some((
                    a.read::<i32>(obj, r.gallop_fps),
                    a.read::<f32>(obj, r.gallop_time),
                    Instant::now(),
                ))
            })
        }
    })
}
unsafe extern "C" fn model(obj: P, mi: P) -> f32 {
    let f: unsafe extern "C" fn(P, P) -> f32 = std::mem::transmute(trampoline(&MODEL));
    let v = f(obj, mi);
    observe(|| stat(4, 3, v));
    v
}
unsafe extern "C" fn original(obj: P, mi: P) -> f32 {
    let f: unsafe extern "C" fn(P, P) -> f32 = std::mem::transmute(trampoline(&ORIGINAL));
    let v = f(obj, mi);
    observe(|| stat(5, 4, v));
    v
}
unsafe extern "C" fn race(obj: P, mi: P) {
    let f: unsafe extern "C" fn(P, P) = std::mem::transmute(trampoline(&RACE));
    f(obj, mi);
    observe(|| {
        if let (Some(a), Some(r)) = (API.get(), READS.get()) {
            with_state(|s| {
                s.bucket.counts[5] += 1;
                for (i, p) in [(6, r.race_main), (7, r.race_cutin)] {
                    if let Some(v) = a.read::<f32>(obj, p) {
                        s.bucket.stats[i].add(v as f64)
                    }
                }
            })
        }
    })
}
unsafe fn live_observe(obj: P) {
    observe(|| {
        if let (Some(a), Some(r)) = (API.get(), READS.get()) {
            with_state(|s| {
                s.bucket.counts[6] += 1;
                for (i, p) in [(8, r.live_delta), (9, r.live_current), (10, r.live_music)] {
                    if let Some(v) = a.read::<f32>(obj, p) {
                        s.bucket.stats[i].add(v as f64)
                    }
                }
            })
        }
    })
}
unsafe extern "C" fn live_float(obj: P, v: f32, mi: P) {
    let f: unsafe extern "C" fn(P, f32, P) = std::mem::transmute(trampoline(&LIVE));
    f(obj, v, mi);
    live_observe(obj)
}
unsafe extern "C" fn live_bool(obj: P, v: bool, mi: P) {
    let f: unsafe extern "C" fn(P, bool, P) = std::mem::transmute(trampoline(&LIVE));
    f(obj, v, mi);
    live_observe(obj)
}
struct Candidate {
    label: &'static str,
    addr: usize,
    detour: usize,
    slot: &'static AtomicUsize,
}
unsafe fn candidate(
    a: &Api,
    k: P,
    name: &str,
    label: &'static str,
    ret: i32,
    args: &[i32],
    detour: usize,
    slot: &'static AtomicUsize,
) -> Option<Candidate> {
    let Some(m) = a.find(k, name, args.len() as u32) else {
        note(&format!("{label}: missing/ambiguous"));
        return None;
    };
    if !a.signature(m, false, ret, args) {
        note(&format!("{label}: signature rejected"));
        return None;
    }
    let addr = (a.addr)(k, c(name).as_ptr(), args.len() as i32) as usize;
    // Edge's audited MethodInfo begins with methodPointer. Confirm against host resolver before alias scan.
    if addr == 0 || ptr::read(m as *const usize) != addr {
        note(&format!("{label}: address/metadata mismatch"));
        return None;
    }
    Some(Candidate {
        label,
        addr,
        detour,
        slot,
    })
}
unsafe fn alias_scan(a: &Api, candidates: &[Candidate]) -> Option<HashMap<usize, usize>> {
    let domain = (a.domain)();
    if domain.is_null() {
        return None;
    }
    let mut n = 0usize;
    let assemblies = (a.assemblies)(domain, &mut n);
    if assemblies.is_null() || n == 0 || n > 4096 {
        return None;
    }
    let mut out: HashMap<usize, usize> = candidates.iter().map(|x| (x.addr, 0)).collect();
    let mut seen = HashSet::new();
    let mut visited = 0usize;
    for &assembly in std::slice::from_raw_parts(assemblies, n) {
        if assembly.is_null() {
            return None;
        }
        let img = (a.assembly_image)(assembly);
        if img.is_null() {
            return None;
        }
        let count = (a.class_count)(img);
        if count > 1_000_000 {
            return None;
        }
        for i in 0..count {
            let klass = (a.image_class)(img, i);
            if klass.is_null() {
                return None;
            }
            let mut it = ptr::null_mut();
            loop {
                let m = (a.methods)(klass, &mut it);
                if m.is_null() {
                    break;
                }
                visited += 1;
                if visited > 2_000_000 {
                    return None;
                }
                let p = ptr::read(m as *const usize);
                if let Some(count) = out.get_mut(&p) {
                    if seen.insert(m as usize) {
                        *count += 1
                    }
                }
            }
        }
    }
    note(&format!(
        "alias scan: {visited} declarations across {n} assemblies"
    ));
    Some(out)
}
unsafe fn initialize(a: &Api) {
    let fixed_k = a.class(UMA, "Gallop", "GameSystem");
    let home_k = a.class(UMA, "Gallop", "HomeViewController");
    let frame_k = a.class(UMA, "Gallop", "FrameRateController");
    let model_k = a.class(UMA, "Gallop", "ModelController");
    let race_k = a.class(UMA, "Gallop", "RaceTimeController");
    let live_k = a.class(UMA, "Gallop.Live", "LiveTimeController");
    let time_k = a.class(CORE, "UnityEngine", "Time");
    let app_k = a.class(CORE, "UnityEngine", "Application");
    let getter = |k, n, t| {
        let v = a
            .find(k, n, 0)
            .filter(|m| a.signature(*m, true, t, &[]))
            .map_or(0, |m| m as usize);
        if v == 0 {
            note(&format!("getter {n}: unavailable/signature rejected"))
        }
        v
    };
    let field = |k, n, t| {
        let v = a.field(k, n, t);
        if v == 0 {
            note(&format!("field {n}: unavailable/signature rejected"))
        }
        v
    };
    let reads = Reads {
        frame: getter(time_k, "get_renderedFrameCount", I4),
        delta: getter(time_k, "get_deltaTime", R4),
        unscaled: getter(time_k, "get_unscaledDeltaTime", R4),
        fixed: getter(time_k, "get_fixedDeltaTime", R4),
        scale: getter(time_k, "get_timeScale", R4),
        target: getter(app_k, "get_targetFrameRate", I4),
        gallop_fps: field(frame_k, "_currentFrameRate", I4),
        gallop_time: field(frame_k, "_currentFrameTime", R4),
        race_main: field(race_k, "<MainDelta>k__BackingField", R4),
        race_cutin: field(race_k, "<SkillCutInDelta>k__BackingField", R4),
        live_delta: field(live_k, "_deltaTime", R4),
        live_current: field(live_k, "_currentTime", R4),
        live_music: field(live_k, "<MusicTime>k__BackingField", R4),
    };
    if READS.set(reads).is_err() {
        return;
    }
    let mut candidates = Vec::new();
    macro_rules! add {
        ($k:expr,$name:literal,$label:literal,$ret:expr,$args:expr,$fn:ident,$slot:ident) => {
            if let Some(x) = candidate(
                a,
                $k,
                $name,
                $label,
                $ret,
                $args,
                $fn as *const () as usize,
                &$slot,
            ) {
                candidates.push(x)
            }
        };
    }
    add!(
        fixed_k,
        "FixedUpdate",
        "GameSystem.FixedUpdate",
        VOID,
        &[],
        fixed,
        FIXED
    );
    add!(
        home_k,
        "UpdateView",
        "HomeViewController.UpdateView",
        VOID,
        &[],
        home,
        HOME
    );
    add!(
        frame_k,
        "ReflectionFrameRate",
        "FrameRateController.ReflectionFrameRate",
        VOID,
        &[],
        reflection,
        REFLECT
    );
    add!(
        model_k,
        "get_DeltaTime",
        "ModelController.get_DeltaTime",
        R4,
        &[],
        model,
        MODEL
    );
    add!(
        model_k,
        "get_OriginalDeltaTime",
        "ModelController.get_OriginalDeltaTime",
        R4,
        &[],
        original,
        ORIGINAL
    );
    add!(
        race_k,
        "Update",
        "RaceTimeController.Update",
        VOID,
        &[],
        race,
        RACE
    );
    if let Some(m) = a.find(live_k, "Update", 1) {
        if a.signature(m, false, VOID, &[R4]) {
            add!(
                live_k,
                "Update",
                "LiveTimeController.Update",
                VOID,
                &[R4],
                live_float,
                LIVE
            )
        } else if a.signature(m, false, VOID, &[BOOL]) {
            add!(
                live_k,
                "Update",
                "LiveTimeController.Update",
                VOID,
                &[BOOL],
                live_bool,
                LIVE
            )
        } else {
            note("LiveTimeController.Update: unsupported signature; skipped")
        }
    } else {
        note("LiveTimeController.Update missing/ambiguous")
    }
    let time_util = a.class(UMA, "Gallop", "TimeUtil");
    if let Some(m) = a.find(time_util, "AddDeltaTimeWithFps", 5) {
        let types = (0..5)
            .map(|i| a.ty((a.param)(m, i)).to_string())
            .collect::<Vec<_>>()
            .join(",");
        note(&format!(
            "TimeUtil.AddDeltaTimeWithFps metadata only: ret={} args={types} static={}; no detour",
            a.ty((a.ret)(m)),
            {
                let mut flags = 0;
                (a.flags)(m, &mut flags) & 16 != 0
            }
        ))
    } else {
        note("TimeUtil.AddDeltaTimeWithFps missing/ambiguous")
    }
    let Some(aliases) = alias_scan(a, &candidates) else {
        note("alias scan failed; no hooks installed");
        return;
    };
    let inst = (a.instance)();
    if inst.is_null() {
        note("missing Hachimi instance");
        return;
    }
    let it = (a.interceptor)(inst);
    if it.is_null() {
        note("missing interceptor");
        return;
    }
    let mut installed = HashSet::new();
    // Install heartbeat before optional probes; no log probes when no heartbeat.
    for x in candidates {
        if aliases.get(&x.addr) != Some(&1) || !installed.insert(x.addr) {
            note(&format!(
                "{}: shared or duplicate address; skipped",
                x.label
            ));
            continue;
        }
        if x.label != "GameSystem.FixedUpdate"
            && x.label != "HomeViewController.UpdateView"
            && FIXED.load(Ordering::Acquire) == 0
            && HOME.load(Ordering::Acquire) == 0
        {
            note(&format!("{}: no heartbeat; skipped", x.label));
            continue;
        }
        let tr = (a.hook)(it, x.addr as P, x.detour as P) as usize;
        if tr == 0 {
            note(&format!(
                "{}: interceptor rejected (possibly already hooked); skipped",
                x.label
            ));
            continue;
        }
        x.slot.store(tr, Ordering::Release);
        note(&format!("{}: installed", x.label))
    }
    let ready = FIXED.load(Ordering::Acquire) != 0 || HOME.load(Ordering::Acquire) != 0;
    if let Some(l) = STATE.get() {
        if let Ok(mut st) = l.lock() {
            st.start = Instant::now();
            st.last = st.start;
        }
    }
    RUN.store(ready, Ordering::Release);
    note(if ready {
        "diagnostic active"
    } else {
        "no heartbeat; diagnostic inactive"
    });
}
#[derive(Default)]
struct Config {
    enabled: bool,
    label: String,
    allow_jp: bool,
}
fn config(s: &str) -> Config {
    let mut c = Config::default();
    for l in s.lines() {
        if let Some((k, v)) = l.trim().split_once('=') {
            match k.trim() {
                "enabled" => c.enabled = v.trim() == "true",
                "allow_jp" => c.allow_jp = v.trim() == "true",
                "label" => {
                    c.label = v
                        .trim()
                        .chars()
                        .filter(|x| x.is_ascii_alphanumeric() || *x == '_' || *x == '-')
                        .take(32)
                        .collect()
                }
                _ => {}
            }
        }
    }
    if c.label.is_empty() {
        c.label = "unlabelled".into()
    }
    c
}
static INIT: AtomicBool = AtomicBool::new(false);
#[no_mangle]
pub unsafe extern "C" fn hachimi_init_v3(get: GetApi, version: i32) -> i32 {
    std::panic::catch_unwind(|| init(get, version)).unwrap_or(0)
}
unsafe fn init(get: GetApi, version: i32) -> i32 {
    if version < 3 || !cfg!(all(target_os = "windows", target_arch = "x86_64")) {
        return 0;
    }
    if INIT.swap(true, Ordering::AcqRel) {
        return 1;
    }
    let Some(base): Option<unsafe extern "C" fn() -> *const c_char> =
        sym(get, "hachimi_get_base_dir")
    else {
        return 0;
    };
    let p = base();
    if p.is_null() {
        return 0;
    }
    let dir = PathBuf::from(CStr::from_ptr(p).to_string_lossy().into_owned());
    let cfg = config(&fs::read_to_string(dir.join("fps_preserve.cfg")).unwrap_or_default());
    if !cfg.enabled {
        return 1;
    }
    let exe = std::env::current_exe()
        .ok()
        .and_then(|p| {
            p.file_name()
                .map(|x| x.to_string_lossy().to_ascii_lowercase())
        })
        .unwrap_or_default();
    let jp = match exe.as_str() {
        "umamusumeprettyderby.exe" => false,
        "umamusumeprettyderby_jpn.exe" | "umamusume.exe" => true,
        _ => return 0,
    };
    if jp && !cfg.allow_jp {
        return 1;
    }
    let out = dir.join("fps_preserve");
    if fs::create_dir_all(&out).is_err() {
        return 0;
    }
    let stamp = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let Ok(file) = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(out.join(format!(
            "fps_{}_{}_{}_{}.jsonl",
            if jp { "jp" } else { "global" },
            cfg.label,
            stamp,
            std::process::id()
        )))
    else {
        return 0;
    };
    let t = Instant::now();
    if STATE
        .set(Mutex::new(State {
            file,
            start: t,
            last: t,
            windows: 0,
            started_sampling: false,
            bucket: Bucket::default(),
            frame: None,
            gallop: None,
            last_scope_sample: [None, None],
            failed: false,
        }))
        .is_err()
    {
        return 0;
    }
    note(&format!("FPS Preserve Diagnostic V1; api={version}; label={}; exe={exe}; region={}; JP experimental",cfg.label,if jp{"JP"}else{"Global"}));
    let Some(a) = Api::load(get) else {
        note("required API/reflection export unavailable; no hooks");
        return 0;
    };
    if API.set(a).is_err() {
        return 0;
    }
    let a = API.get().unwrap();
    let mut attached = ptr::null_mut();
    if (a.current)().is_null() {
        let d = (a.domain)();
        if d.is_null() {
            note("IL2CPP domain unavailable");
            return 0;
        }
        attached = (a.attach)(d);
        if attached.is_null() {
            note("IL2CPP attach failed");
            return 0;
        }
    }
    initialize(a);
    if !attached.is_null() {
        (a.detach)(attached)
    }
    1
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn aggregate() {
        let mut s = Stat::default();
        s.add(0.01);
        s.add(0.03);
        s.add(f64::NAN);
        assert_eq!(s.n, 2);
        assert_eq!(s.invalid, 1);
        assert!((s.sum - 0.04).abs() < 1e-8);
        assert_eq!(s.min, 0.01);
        assert_eq!(s.max, 0.03)
    }
    #[test]
    fn fps_math() {
        assert_eq!(fps(100, 160, 1.), Some(60.));
        assert_eq!(fps(100, 130, 1.), Some(30.));
        assert_eq!(fps(100, 90, 1.), None);
        assert_eq!(fps(0, 1, 0.), None)
    }
    #[test]
    fn disabled_by_default() {
        let c = config("");
        assert!(!c.enabled);
        assert!(!c.allow_jp);
        assert_eq!(c.label, "unlabelled")
    }
    #[test]
    fn config_label() {
        let c = config("enabled=true\nlabel= B/60 \nallow_jp=true");
        assert!(c.enabled && c.allow_jp);
        assert_eq!(c.label, "B60")
    }
    #[test]
    fn json_null() {
        assert_eq!(numeric(Some(f64::NAN)), "null");
        assert_eq!(numeric(None), "null");
        assert_eq!(escape("a\"b\n"), "a\\\"b\\n")
    }
}
