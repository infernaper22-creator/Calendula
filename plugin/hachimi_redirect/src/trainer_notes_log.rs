//! Independent, append-only Trainer Notes diagnostic sink. No Hachimi or IL2CPP dependencies.
use std::fs::{self, File, OpenOptions};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{SystemTime, UNIX_EPOCH};

#[cfg(test)]
const NAME: &str = "trainer_notes_trace.log";
fn session_name(mode: &str) -> String {
    let ts = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
    format!("trainer_notes_trace_{}_{:020}_{}.log", mode, ts.as_nanos(), std::process::id())
}
static SINK: OnceLock<Mutex<Sink>> = OnceLock::new();

fn paths(config: Option<&Path>, name: &str) -> Vec<PathBuf> {
    let mut result = Vec::new();
    if let Some(parent) = config.and_then(Path::parent) {
        result.push(parent.join(name));
    }
    if let Some(local) = std::env::var_os("LOCALAPPDATA").filter(|p| !p.is_empty()) {
        result.push(PathBuf::from(local).join("UmamusumePS").join(name));
    }
    result.push(std::env::temp_dir().join("UmamusumePS").join(name));
    let mut unique = Vec::new();
    for path in result {
        if !unique.contains(&path) { unique.push(path); }
    }
    unique
}

fn record(message: &str) -> String {
    let ts = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
    format!("[unix={}.{:03} pid={}] [TRAINER NOTES TRACE] {}\n",
        ts.as_secs(), ts.subsec_millis(), std::process::id(),
        message.replace('\r', "\\r").replace('\n', "\\n"))
}

fn append(file: &mut File, message: &str) -> io::Result<()> {
    file.write_all(record(message).as_bytes())?;
    // File is unbuffered; flush each record instead of waiting for shutdown.
    file.flush()
}

struct Sink {
    paths: Vec<PathBuf>,
    next: usize,
    file: Option<File>,
    selected: Option<PathBuf>,
    failures: Vec<String>,
}
impl Sink {
    fn new(paths: Vec<PathBuf>) -> Self {
        Self { paths, next: 0, file: None, selected: None, failures: Vec::new() }
    }

    // Return only NEW I/O failures. Never repeatedly retry broken destinations
    // on every detour. The next process will try the preferred path again.
    fn write(&mut self, message: &str) -> Vec<String> {
        let start = self.failures.len();
        loop {
            if let Some(file) = self.file.as_mut() {
                match append(file, message) {
                    Ok(()) => break,
                    Err(error) => {
                        let path = self.selected.take().unwrap_or_default();
                        self.failures.push(format!("write/flush failed at {}: {error}", path.display()));
                        self.file = None;
                    }
                }
            }
            let Some(path) = self.paths.get(self.next).cloned() else { break; };
            self.next += 1;
            let opened = (|| -> io::Result<File> {
                if let Some(parent) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
                    fs::create_dir_all(parent)?;
                }
                let mut file = OpenOptions::new().create(true).append(true).open(&path)?;
                append(&mut file, &format!("log destination={}", path.display()))?;
                for failure in &self.failures {
                    append(&mut file, &format!("fallback reason: {failure}"))?;
                }
                Ok(file)
            })();
            match opened {
                Ok(file) => { self.file = Some(file); self.selected = Some(path); }
                Err(error) => self.failures.push(format!("open/header failed at {}: {error}", path.display())),
            }
        }
        let mut warnings = self.failures[start..].to_vec();
        if self.file.is_none() && !warnings.is_empty() {
            warnings.push("all trace log destinations failed; relying on Hachimi/stderr".into());
        }
        warnings
    }
}

pub fn initialize(config: Option<&Path>, mode: &str) {
    SINK.get_or_init(|| Mutex::new(Sink::new(paths(config, &session_name(mode)))));
}

pub fn write(message: &str) -> Vec<String> {
    let sink = SINK.get_or_init(|| Mutex::new(Sink::new(paths(None, &session_name("unknown")))));
    sink.lock().unwrap_or_else(|e| e.into_inner()).write(message)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    static NEXT: AtomicUsize = AtomicUsize::new(0);
    struct Temp(PathBuf);
    impl Temp {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!("uma-trace-test-{}-{}-{}",
                std::process::id(), SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos(),
                NEXT.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir_all(&path).unwrap();
            Self(path)
        }
    }
    impl Drop for Temp { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }

    #[test]
    fn named_sessions_distinguish_mode() {
        let a = session_name("private");
        let b = session_name("official");
        assert!(a.starts_with("trainer_notes_trace_private_"));
        assert!(b.starts_with("trainer_notes_trace_official_"));
        assert_ne!(a, b);
    }

    #[test]
    fn primary_visible_before_drop_and_append_across_sessions() {
        let temp = Temp::new();
        let config = temp.0.join("redirect.cfg");
        let primary = temp.0.join(NAME);
        assert_eq!(paths(Some(&config), NAME)[0], primary);
        fs::write(&primary, "previous session\n").unwrap();
        let mut sink = Sink::new(vec![primary.clone()]);
        assert!(sink.write("startup A").is_empty());
        let content = fs::read_to_string(&primary).unwrap();
        assert!(content.starts_with("previous session\n"));
        assert!(content.contains("startup A\n"));
        drop(sink);
        let mut sink = Sink::new(vec![primary.clone()]);
        assert!(sink.write("startup B").is_empty());
        let content = fs::read_to_string(&primary).unwrap();
        assert!(content.contains("startup A\n") && content.contains("startup B\n"));
    }

    #[test]
    fn fallback_records_reason_and_keeps_writing() {
        let temp = Temp::new();
        let blocked = temp.0.join("file_not_directory");
        fs::write(&blocked, "not a directory").unwrap();
        let fallback = temp.0.join("fallback").join(NAME);
        let mut sink = Sink::new(vec![blocked.join(NAME), fallback.clone()]);
        assert_eq!(sink.write("startup").len(), 1);
        assert!(sink.write("trace").is_empty());
        let content = fs::read_to_string(fallback).unwrap();
        assert!(content.contains("fallback reason:") && content.contains("startup\n") && content.contains("trace\n"));
    }

    #[test]
    fn all_failed_warn_once() {
        let temp = Temp::new();
        let blocked = temp.0.join("file_not_directory");
        fs::write(&blocked, "not a directory").unwrap();
        let mut sink = Sink::new(vec![blocked.join(NAME)]);
        assert_eq!(sink.write("startup").len(), 2);
        assert!(sink.write("trace").is_empty());
    }

    #[test]
    fn serialized_concurrent_records() {
        let temp = Temp::new();
        let path = temp.0.join(NAME);
        let sink = Mutex::new(Sink::new(vec![path.clone()]));
        std::thread::scope(|s| {
            for i in 0..4 {
                let sink = &sink;
                s.spawn(move || {
                    for j in 0..25 {
                        assert!(sink.lock().unwrap().write(&format!("thread={i} record={j}")).is_empty());
                    }
                });
            }
        });
        let content = fs::read_to_string(path).unwrap();
        assert_eq!(content.lines().filter(|l| l.contains("thread=")).count(), 100);
        for i in 0..4 { for j in 0..25 {
            assert_eq!(content.lines().filter(|l| l.ends_with(&format!("thread={i} record={j}"))).count(), 1);
        }}
    }
}
