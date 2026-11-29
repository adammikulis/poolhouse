//! Private snapshot plumbing; no model is simulated.
use std::path::Path;
use std::process::Command;

use crate::review_snapshot::ReviewSnapshot;

fn git(at: &Path, args: &[&str]) -> String {
    let out = Command::new("git").arg("-C").arg(at).args(args)
        .env("GIT_CONFIG_NOSYSTEM", "1").env("GIT_CONFIG_GLOBAL", if cfg!(windows) { "NUL" } else { "/dev/null" })
        .output().unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    String::from_utf8(out.stdout).unwrap().trim().into()
}

#[test]
fn snapshot_owns_a_separate_copy_of_the_requested_commits() {
    let tmp = tempfile::tempdir().unwrap();
    let repo = tmp.path().join("repo");
    std::fs::create_dir(&repo).unwrap();
    git(&repo, &["init", "-b", "development"]);
    git(&repo, &["config", "user.name", "Fixture"]);
    git(&repo, &["config", "user.email", "fixture@example.invalid"]);
    std::fs::write(repo.join("one"), "base").unwrap();
    git(&repo, &["add", "one"]);
    git(&repo, &["commit", "-m", "base"]);
    let base = git(&repo, &["rev-parse", "HEAD"]);
    std::fs::write(repo.join("one"), "head").unwrap();
    git(&repo, &["commit", "-am", "head"]);
    let head = git(&repo, &["rev-parse", "HEAD"]);
    let state = tmp.path().join("state");
    std::fs::create_dir(&state).unwrap();
    let snapshot = ReviewSnapshot::create(&state, &repo, &base, &head).unwrap();
    let path = snapshot.path().to_path_buf();
    assert_eq!(std::fs::read_to_string(path.join("one")).unwrap(), "head");
    std::fs::write(repo.join("one"), "active work").unwrap();
    assert_eq!(std::fs::read_to_string(path.join("one")).unwrap(), "head");
    snapshot.verify().unwrap();
    std::fs::write(path.join("one"), "changed").unwrap();
    assert!(snapshot.verify().is_err());
    drop(snapshot);
    assert!(!path.exists());
    let mut retained = ReviewSnapshot::create(&state, &repo, &base, &head).unwrap();
    let retained_path = retained.path().to_path_buf();
    retained.retain();
    drop(retained);
    assert_eq!(std::fs::read_to_string(retained_path.join("one")).unwrap(), "head");
    assert_eq!(std::fs::read_to_string(repo.join("one")).unwrap(), "active work");
}

#[test]
fn snapshot_materializes_borrowed_git_objects() {
    let tmp = tempfile::tempdir().unwrap();
    let origin = tmp.path().join("origin");
    std::fs::create_dir(&origin).unwrap();
    git(&origin, &["init", "-b", "development"]);
    git(&origin, &["config", "user.name", "Fixture"]);
    git(&origin, &["config", "user.email", "fixture@example.invalid"]);
    std::fs::write(origin.join("one"), "content").unwrap();
    git(&origin, &["add", "one"]);
    git(&origin, &["commit", "-m", "fixture"]);
    let commit = git(&origin, &["rev-parse", "HEAD"]);
    let borrowed = tmp.path().join("borrowed");
    git(tmp.path(), &["clone", "--shared", origin.to_str().unwrap(), borrowed.to_str().unwrap()]);
    let state = tmp.path().join("state");
    std::fs::create_dir(&state).unwrap();
    let snapshot = ReviewSnapshot::create(&state, &borrowed, &commit, &commit).unwrap();
    assert!(!snapshot.path().join(".git/objects/info/alternates").exists());
    std::fs::rename(&origin, tmp.path().join("origin-moved")).unwrap();
    snapshot.verify().unwrap();
}

#[test]
fn snapshot_derives_the_base_from_the_registered_checkout() {
    let tmp = tempfile::tempdir().unwrap();
    let repo = tmp.path().join("repo");
    let feature = tmp.path().join("feature");
    let state = tmp.path().join("state");
    std::fs::create_dir(&repo).unwrap();
    std::fs::create_dir(&state).unwrap();
    git(&repo, &["init", "-b", "development"]);
    git(&repo, &["config", "user.name", "Fixture"]);
    git(&repo, &["config", "user.email", "fixture@example.invalid"]);
    std::fs::write(repo.join("one"), "base").unwrap();
    git(&repo, &["add", "one"]);
    git(&repo, &["commit", "-m", "base"]);
    let base = git(&repo, &["rev-parse", "HEAD"]);
    git(&repo, &["worktree", "add", "-b", "feature", feature.to_str().unwrap()]);
    std::fs::write(feature.join("one"), "feature").unwrap();
    git(&feature, &["commit", "-am", "feature"]);
    let head = git(&feature, &["rev-parse", "HEAD"]);
    let snapshot = ReviewSnapshot::for_head(&state, &repo, &head).unwrap();
    assert_eq!(snapshot.base(), base);
    assert!(ReviewSnapshot::for_head(&state, &repo, &base).is_err());
    let reviewed = ReviewSnapshot::for_branch(&state, &repo, "feature", &head).unwrap();
    assert!(ReviewSnapshot::for_branch(&state, &repo, "feature", &base).is_err());
    std::fs::write(feature.join("one"), "new head").unwrap();
    git(&feature, &["commit", "-am", "new head"]);
    assert!(reviewed.verify().is_err());
}

#[cfg(unix)]
#[test]
fn snapshot_does_not_follow_a_replaced_storage_directory() {
    use std::os::unix::fs::{symlink, PermissionsExt};
    let tmp = tempfile::tempdir().unwrap();
    let state = tmp.path().join("state");
    let outside = tmp.path().join("outside");
    std::fs::create_dir(&state).unwrap();
    std::fs::create_dir(&outside).unwrap();
    std::fs::set_permissions(&outside, std::fs::Permissions::from_mode(0o755)).unwrap();
    symlink(&outside, state.join("review-snapshots")).unwrap();
    let _ = ReviewSnapshot::create(&state, tmp.path(), &"a".repeat(40), &"b".repeat(40));
    assert_eq!(std::fs::metadata(&outside).unwrap().permissions().mode() & 0o777, 0o755);
    assert_eq!(std::fs::read_dir(&outside).unwrap().count(), 0);
}
