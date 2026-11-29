//! Native Codex session relationships from bounded session metadata.
use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::path::Path;

const MAX_ENTRIES: usize = 50_000;
const MAX_HEADER: u64 = 65_536;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Relationship { Root, Child(String), Unknown }

fn uuid(id: &str) -> bool {
    id.len() == 36 && id.bytes().enumerate().all(|(i, b)| {
        if [8, 13, 18, 23].contains(&i) { b == b'-' } else { b.is_ascii_digit() || (b'a'..=b'f').contains(&b) }
    })
}

fn metadata(path: &Path, id: &str) -> Relationship {
    let Some(file) = crate::sys::open_regular(path) else { return Relationship::Unknown };
    let mut reader = BufReader::new(file.take(MAX_HEADER + 1));
    let mut line = Vec::new();
    if reader.read_until(b'\n', &mut line).is_err() || line.len() as u64 > MAX_HEADER { return Relationship::Unknown; }
    let Ok(value) = serde_json::from_slice::<serde_json::Value>(&line) else { return Relationship::Unknown };
    let payload = &value["payload"];
    if value["type"] != "session_meta" || payload["id"] != id { return Relationship::Unknown; }
    let source = &payload["source"];
    if let Some(parent) = source.pointer("/subagent/thread_spawn/parent_thread_id").and_then(|v| v.as_str()) {
        if uuid(parent) && parent != id { return Relationship::Child(parent.into()); }
        return Relationship::Unknown;
    }
    match source.as_str() {
        Some("cli" | "vscode" | "exec" | "app_server") => Relationship::Root,
        _ => Relationship::Unknown,
    }
}

/// The relationship recorded in one unique native session header under `sessions`.
pub fn inspect(sessions: &Path, id: &str) -> Relationship {
    if !uuid(id) || !fs::symlink_metadata(sessions).is_ok_and(|m| m.file_type().is_dir()) { return Relationship::Unknown; }
    let mut todo = vec![(sessions.to_path_buf(), 0)];
    let mut count = 0usize;
    let mut found = None;
    while let Some((folder, depth)) = todo.pop() {
        let Ok(entries) = fs::read_dir(folder) else { return Relationship::Unknown };
        for item in entries {
            count += 1;
            if count > MAX_ENTRIES { return Relationship::Unknown; }
            let Ok(entry) = item else { return Relationship::Unknown };
            let Ok(kind) = entry.file_type() else { return Relationship::Unknown };
            let name = entry.file_name();
            let Some(name) = name.to_str() else { continue };
            if depth < 3 && kind.is_dir() && name.len() == if depth == 0 { 4 } else { 2 } && name.bytes().all(|b| b.is_ascii_digit()) {
                todo.push((entry.path(), depth + 1));
            } else if depth == 3 && kind.is_file() && name.starts_with("rollout-") && name.ends_with(&format!("-{id}.jsonl")) {
                if found.is_some() { return Relationship::Unknown; }
                found = Some(metadata(&entry.path(), id));
            }
        }
    }
    found.unwrap_or(Relationship::Unknown)
}
