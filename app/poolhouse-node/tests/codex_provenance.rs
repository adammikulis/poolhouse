use poolhouse_node::codex_provenance::{inspect, Relationship};
use std::fs;

const ROOT: &str = "01234567-89ab-4cde-8fab-0123456789ab";
const CHILD: &str = "12345678-9abc-4def-8abc-123456789abc";

fn header(root: &std::path::Path, id: &str, source: serde_json::Value) {
    let dir = root.join("2026/11/29");
    fs::create_dir_all(&dir).unwrap();
    let row = serde_json::json!({"type": "session_meta", "payload": {"id": id, "source": source}});
    fs::write(dir.join(format!("rollout-test-{id}.jsonl")), format!("{row}\n")).unwrap();
}

#[test]
fn native_session_relationship_needs_a_valid_unique_header() {
    let temp = tempfile::tempdir().unwrap();
    assert_eq!(inspect(temp.path(), ROOT), Relationship::Unknown);
    header(temp.path(), ROOT, serde_json::json!("cli"));
    header(temp.path(), CHILD, serde_json::json!({"subagent": {"thread_spawn": {"parent_thread_id": ROOT}}}));
    assert_eq!(inspect(temp.path(), ROOT), Relationship::Root);
    assert_eq!(inspect(temp.path(), CHILD), Relationship::Child(ROOT.into()));
    header(temp.path(), ROOT, serde_json::json!({"subagent": {"thread_spawn": {"parent_thread_id": ROOT}}}));
    assert_eq!(inspect(temp.path(), ROOT), Relationship::Unknown);
}

#[test]
fn conflicting_headers_and_unrecognized_sources_are_unknown() {
    let temp = tempfile::tempdir().unwrap();
    header(temp.path(), ROOT, serde_json::json!("other"));
    assert_eq!(inspect(temp.path(), ROOT), Relationship::Unknown);
    header(temp.path(), ROOT, serde_json::json!("cli"));
    let dir = temp.path().join("2026/11/28");
    fs::create_dir_all(&dir).unwrap();
    fs::write(dir.join(format!("rollout-duplicate-{ROOT}.jsonl")), "{}\n").unwrap();
    assert_eq!(inspect(temp.path(), ROOT), Relationship::Unknown);
    assert_eq!(inspect(temp.path(), "../../arbitrary"), Relationship::Unknown);
}

#[cfg(unix)]
#[test]
fn session_files_and_directories_cannot_be_symlinks() {
    use std::os::unix::fs::symlink;
    let temp = tempfile::tempdir().unwrap();
    let other = tempfile::tempdir().unwrap();
    header(other.path(), ROOT, serde_json::json!("cli"));
    symlink(other.path().join("2026"), temp.path().join("2026")).unwrap();
    assert_eq!(inspect(temp.path(), ROOT), Relationship::Unknown);
}
