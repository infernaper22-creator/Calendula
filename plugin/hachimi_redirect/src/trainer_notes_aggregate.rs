//! Bounded, per-scope counters; no IL2CPP or I/O dependencies.
use std::collections::BTreeMap;

#[derive(Default)]
pub struct Availability {
    entries: BTreeMap<(String, bool), (u64, String, String)>,
    omitted: u64,
}
impl Availability {
    pub fn record(&mut self, id: String, time: String, result: bool) {
        let key = (id, result);
        if let Some((count, _, last)) = self.entries.get_mut(&key) {
            *count = count.saturating_add(1);
            *last = time;
        } else if self.entries.len() < 1024 {
            self.entries.insert(key, (1, time.clone(), time));
        } else {
            self.omitted = self.omitted.saturating_add(1);
        }
    }
    pub fn drain(&mut self) -> Vec<String> {
        let entries = std::mem::take(&mut self.entries);
        let mut lines = Vec::new();
        let omitted = std::mem::take(&mut self.omitted);
        let total = entries.values().fold(omitted, |n, (count, _, _)| n.saturating_add(*count));
        if total == 0 { return lines; }
        lines.push(format!("IsAvailableChara summary total={total} unique_id_result={} omitted={omitted}", entries.len()));
        // Chunk summaries, rather than consuming one log line per call.
        let mut batch = Vec::new();
        for ((id, result), (count, first, last)) in entries {
            batch.push(format!("id={id} result={result} calls={count} first_arg1={first} last_arg1={last}"));
            if batch.len() == 24 {
                lines.push(format!("IsAvailableChara groups [{}]", batch.join("; ")));
                batch.clear();
            }
        }
        if !batch.is_empty() { lines.push(format!("IsAvailableChara groups [{}]", batch.join("; "))); }
        lines
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn groups_repeats_and_distinguishes_false() {
        let mut a=Availability::default();
        for i in 0..500 { a.record("1007".into(),i.to_string(),true); }
        a.record("1007".into(),"501".into(),false);
        a.record("1008".into(),"501".into(),true);
        let lines=a.drain().join("\n");
        assert!(lines.contains("total=502 unique_id_result=3 omitted=0"));
        assert!(lines.contains("id=1007 result=true calls=500 first_arg1=0 last_arg1=499"));
        assert!(lines.contains("id=1007 result=false calls=1"));
        assert!(a.drain().is_empty());
    }
    #[test]
    fn bounded_and_counts_omitted() {
        let mut a=Availability::default();
        for i in 0..1100 { a.record(i.to_string(),"0".into(),true); }
        assert!(a.drain()[0].contains("total=1100 unique_id_result=1024 omitted=76"));
    }
}
