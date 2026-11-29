//! Node-owned, separate Git checkouts for review runs.
use std::ffi::OsStr;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use crate::error::{Error, Result};
use crate::review_supervisor::full_sha;

pub(crate) struct ReviewSnapshot {
    root: PathBuf,
    tree: PathBuf,
    base: String,
    head: String,
    branch: Option<(PathBuf, String)>,
    retained: bool,
}

impl ReviewSnapshot {
    pub(crate) fn for_branch(state: &Path, source: &Path, branch: &str, head: &str) -> Result<Self> {
        if branch.is_empty() || branch.starts_with('-') || branch.len() > 128 || !full_sha(head) {
            return Err(Error::Invalid("review needs a branch and full head commit".into()));
        }
        let source = source.canonicalize()?;
        let reference = format!("refs/heads/{branch}");
        git(state, &source, &["check-ref-format".as_ref(), reference.as_ref()])?;
        let resolved = git(state, &source, &["rev-parse".as_ref(), "--verify".as_ref(), reference.as_ref()])?;
        if resolved.trim() != head { return Err(Error::Denied("the branch head changed before review".into())); }
        let mut snapshot = Self::for_head(state, &source, head)?;
        snapshot.branch = Some((source, reference));
        snapshot.verify()?;
        Ok(snapshot)
    }

    pub(crate) fn for_head(state: &Path, source: &Path, head: &str) -> Result<Self> {
        if !full_sha(head) { return Err(Error::Invalid("review needs a full head commit".into())); }
        let source = source.canonicalize()?;
        let branch = git(state, &source, &["symbolic-ref".as_ref(), "--quiet".as_ref(), "HEAD".as_ref()])?;
        let branch = branch.trim();
        if !branch.starts_with("refs/heads/") || branch.contains('\n') {
            return Err(Error::Invalid("the registered checkout has no development branch".into()));
        }
        let base = git(state, &source, &["merge-base".as_ref(), branch.as_ref(), head.as_ref()])?;
        let base = base.trim();
        if !full_sha(base) || base == head {
            return Err(Error::Invalid("the requested commit has no change from the development branch".into()));
        }
        Self::create(state, &source, base, head)
    }

    pub(crate) fn create(state: &Path, source: &Path, base: &str, head: &str) -> Result<Self> {
        if !full_sha(base) || !full_sha(head) {
            return Err(Error::Invalid("review snapshot needs full base and head commits".into()));
        }
        let source = source.canonicalize()?;
        let parent = state.join("review-snapshots");
        if let Ok(metadata) = std::fs::symlink_metadata(&parent) {
            if !metadata.file_type().is_dir() || metadata.file_type().is_symlink() {
                return Err(Error::Denied("review snapshot storage is not a directory".into()));
            }
        }
        crate::sys::private_dir(&parent)?;
        let root = parent.join(crate::fsutil::random_hex(16)?);
        std::fs::create_dir(&root)?;
        let snapshot = Self { tree: root.join("tree"), root, base: base.into(), head: head.into(), branch: None, retained: false };
        crate::sys::private_dir(&snapshot.root)?;
        git(&snapshot.root, &snapshot.root, &["clone".as_ref(), "--local".as_ref(), "--no-hardlinks".as_ref(),
            "--no-checkout".as_ref(), "--".as_ref(), source.as_os_str(), snapshot.tree.as_os_str()])?;
        let alternates = snapshot.tree.join(".git").join("objects").join("info").join("alternates");
        if alternates.exists() {
            git(&snapshot.root, &snapshot.tree, &["repack".as_ref(), "-a".as_ref(), "-d".as_ref()])?;
            std::fs::remove_file(alternates)?;
        }
        git(&snapshot.root, &snapshot.tree, &["-c".as_ref(), "core.hooksPath=".as_ref(), "checkout".as_ref(),
            "--detach".as_ref(), head.as_ref(), "--".as_ref()])?;
        snapshot.verify()?;
        Ok(snapshot)
    }

    /// Keep the snapshot when reviewer descendant termination cannot be proven.
    pub(crate) fn retain(&mut self) { self.retained = true; }
    pub(crate) fn path(&self) -> &Path { &self.tree }
    pub(crate) fn base(&self) -> &str { &self.base }

    pub(crate) fn verify(&self) -> Result<()> {
        if let Some((source, reference)) = &self.branch {
            let current = git(&self.root, source, &["rev-parse".as_ref(), "--verify".as_ref(), reference.as_ref()])?;
            if current.trim() != self.head { return Err(Error::Denied("the branch head changed during review".into())); }
        }
        let head = git(&self.root, &self.tree, &["rev-parse".as_ref(), "HEAD".as_ref()])?;
        if head.trim() != self.head {
            return Err(Error::Denied("the review checkout changed its head".into()));
        }
        let index = git(&self.root, &self.tree, &["ls-files".as_ref(), "-v".as_ref(), "-z".as_ref()])?;
        if index.split('\0').any(|row| row.as_bytes().first().is_some_and(|flag| flag.is_ascii_lowercase() || *flag == b'S')) {
            return Err(Error::Denied("the review checkout index hides tracked changes".into()));
        }
        git(&self.root, &self.tree, &["merge-base".as_ref(), "--is-ancestor".as_ref(), self.base.as_ref(), self.head.as_ref()])?;
        let status = git(&self.root, &self.tree, &["status".as_ref(), "--porcelain".as_ref(),
            "--untracked-files=all".as_ref(), "--ignored=matching".as_ref()])?;
        if !status.is_empty() { return Err(Error::Denied("the review checkout changed".into())); }
        Ok(())
    }
}

impl Drop for ReviewSnapshot {
    fn drop(&mut self) { if !self.retained { let _ = std::fs::remove_dir_all(&self.root); } }
}

fn git(home: &Path, at: &Path, args: &[&OsStr]) -> Result<String> {
    let mut command = Command::new("git");
    command.args(args).current_dir(at).stdin(Stdio::null());
    for (key, _) in std::env::vars_os() {
        if key.to_string_lossy().to_ascii_uppercase().starts_with("GIT_") { command.env_remove(key); }
    }
    command.env("HOME", home).env("USERPROFILE", home).env("XDG_CONFIG_HOME", home)
        .env("GIT_CONFIG_NOSYSTEM", "1").env("GIT_ATTR_NOSYSTEM", "1").env("GIT_NO_REPLACE_OBJECTS", "1")
        .env("GIT_TERMINAL_PROMPT", "0").env("GIT_ALLOW_PROTOCOL", "file");
    let output = crate::owned_process::output_node(&mut command)?;
    if !output.status.success() {
        return Err(Error::Invalid(format!("review snapshot git failed: {}", String::from_utf8_lossy(&output.stderr).trim())));
    }
    Ok(String::from_utf8_lossy(&output.stdout).into_owned())
}
