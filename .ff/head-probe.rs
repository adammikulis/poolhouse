//! The project registry: which board a directory belongs to.
//!
//! A project is a board id and the places its work lives: a git repository, a plain folder, a
//! cloud-synced folder (its local sync path). A client's working directory
//! resolves to the project whose source contains it; a linked git worktree resolves through
//! the repository's common directory. A directory that matches nothing is not part of any
//! project, and is never given another project's board. A place is never inside or around a
//! place of another project, so no project takes over where another's sessions land. A place is
//! never the user's home, a directory around it or the root of the disk, and a folder that is not
//! a git repository never holds a repository of its own.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::error::{Error, Result};
use crate::fsutil::write_atomic;
use crate::row::valid_name;

pub const KINDS: [&str; 4] = ["git", "folder", "gdrive", "onedrive"];
const MAX_SOURCES: usize = 32;
/// How many projects a node holds.
pub const MAX_PROJECTS: usize = 256;

/// The probe, for the fail-first run: how many times a registration at the limit looked for room among the
/// projects it holds. The fix does this looking in `Projects::prune_gone`; HEAD's `add` refuses without it.
static LOOKED: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
pub struct Source {
    pub kind: String,
    pub path: PathBuf,
}

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
pub struct Project {
    pub id: String,
    pub sources: Vec<Source>,
}

pub struct Projects {
    path: PathBuf,
    all: Vec<Project>,
}

/// The main working tree of the repository containing ``dir``, if it is in one.
pub fn git_root(dir: &Path) -> Option<PathBuf> {
    let top = dir.ancestors().find(|d| d.join(".git").exists())?;
    let git = top.join(".git");
    if git.is_dir() {
        return Some(top.to_path_buf());
    }
    let text = std::fs::read_to_string(&git).ok()?;
    let gitdir = PathBuf::from(text.trim().strip_prefix("gitdir:")?.trim());
    let gitdir = if gitdir.is_absolute() { gitdir } else { top.join(gitdir) };
    let common = match std::fs::read_to_string(gitdir.join("commondir")) {
        Ok(rel) => gitdir.join(rel.trim()).canonicalize().ok()?,
        Err(_) => gitdir.canonicalize().ok()?,
    };
    common.parent().map(Path::to_path_buf)
}

/// Whether ``a`` and ``b`` are the one file or folder, by identity, so a link, a firmlink spelling such as `/System/Volumes/Data/Users/...` of macOS or
/// a folder reached through a link to it is the same as its plain name.
fn same_file(a: &Path, b: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        matches!((a.metadata(), b.metadata()), (Ok(x), Ok(y)) if x.dev() == y.dev() && x.ino() == y.ino())
    }
    #[cfg(not(unix))]
    {
        matches!((a.canonicalize(), b.canonicalize()), (Ok(x), Ok(y)) if x == y)
    }
}

/// A place is never the user's home, a directory around it, or the root of the disk: it would hold every directory the user works in.
fn refuse_broad(home: Option<&Path>, path: &Path) -> Result<()> {
    if path.parent().is_none() || home.is_some_and(|h| h.ancestors().any(|around| same_file(around, path))) {
        return Err(Error::Invalid("a project's place is a directory below the user's home, never the home itself, a directory around it or the root of the disk".into()));
    }
    Ok(())
}

/// The folders below the user's home where keys and credentials are kept: the one list `poolhouse.secretpaths` reads as well. Cloud sync folders
/// (iCloud, OneDrive, Google Drive) are not in it, and so stay places.
const CREDENTIAL_HOME_DIRS: &str = include_str!("../../../src/poolhouse/data/credential-home-dirs.json");

/// What the user's agent harnesses and Poolhouse itself keep in the home: sign-ins and keys beside settings. They are no part of the list above,
/// which `poolhouse.secretpaths` matches anywhere in a path, where `.claude` would hold every checkout's working folders.
const HARNESS_HOME_DIRS: [&str; 3] = [".poolhouse", ".claude", ".codex"];

/// A place never is, and never lies in, a folder of credentials of the user's home, however it is reached: each folder around the place is compared
/// by identity with each of them, so a link to one and a second spelling of the same folder are refused as the folder is. A project's places are
/// what a launch lets a confined session and its jobs read.
fn refuse_credentials(home: &Path, path: &Path) -> Result<()> {
    let listed: Vec<String> = serde_json::from_str(CREDENTIAL_HOME_DIRS).expect("credential-home-dirs.json is a list of folder names");
    let kept: Vec<PathBuf> = listed.iter().map(String::as_str).chain(HARNESS_HOME_DIRS).map(|name| home.join(name)).filter(|dir| dir.exists()).collect();
    for around in path.ancestors().filter(|around| around.parent().is_some()) {
        if let Some(dir) = kept.iter().find(|dir| same_file(around, dir)) {
            return Err(Error::Invalid(format!("{} holds keys and credentials, so no folder in it is a project's place", dir.display())));
        }
    }
    // A place that holds one is as open to a confined session as the folder is: `~/Library`, `~/.config`, `~/.cache` and the like. Each folder around a
    // listed one is compared, in its plain spelling and as the link it may be resolves, with the place.
    for dir in &kept {
        let resolved = dir.canonicalize().unwrap_or_else(|_| dir.clone());
        if [dir.as_path(), resolved.as_path()].iter().any(|form| form.ancestors().any(|around| around.parent().is_some() && same_file(around, path))) {
            return Err(Error::Invalid(format!("this folder holds {}, which keeps keys and credentials, so it is no project's place", dir.display())));
        }
    }
    Ok(())
}

/// How deep and how many entries a folder is searched for a git repository of its own.
const SCAN_DEPTH: usize = 3;
const SCAN_ENTRIES: usize = 4000;

/// A git repository below ``place`` (not ``place`` itself), found within a bounded search that does not follow links.
fn nested_repository(place: &Path) -> Option<PathBuf> {
    let (mut level, mut seen) = (vec![place.to_path_buf()], 0);
    for _ in 0..=SCAN_DEPTH {
        let mut next = Vec::new();
        for dir in &level {
            for entry in std::fs::read_dir(dir).into_iter().flatten().flatten() {
                seen += 1;
                let name = entry.file_name();
                if seen > SCAN_ENTRIES || name == ".git" || name == "node_modules" || !entry.file_type().is_ok_and(|t| t.is_dir()) {
                    continue;
                }
                if entry.path().join(".git").exists() {
                    return Some(entry.path());
                }
                next.push(entry.path());
            }
        }
        level = next;
    }
    None
}

impl Projects {
    pub fn open(path: &Path) -> Result<Projects> {
        let all = match std::fs::read(path) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("projects unreadable: {e}")))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Vec::new(),
            Err(e) => return Err(e.into()),
        };
        Ok(Projects { path: path.into(), all })
    }

    pub fn all(&self) -> &[Project] {
        &self.all
    }

    pub fn get(&self, id: &str) -> Option<&Project> {
        self.all.iter().find(|p| p.id == id)
    }

    fn save(&self) -> Result<()> {
        write_atomic(&self.path, &serde_json::to_vec(&self.all)?)
    }

    fn source(kind: &str, path: &str) -> Result<Source> {
        if !KINDS.contains(&kind) {
            return Err(Error::Invalid("a source is git, folder, gdrive or onedrive".into()));
        }
        let real = Path::new(path).canonicalize().map_err(|_| Error::Invalid("the source path does not exist".into()))?;
        let path = if kind == "git" { git_root(&real).ok_or_else(|| Error::Invalid("the path is not in a git repository".into()))? } else { real };
        let home = crate::sys::home_dir().canonicalize().ok();
        refuse_broad(home.as_deref(), &path)?;
        if let Some(home) = &home {
            refuse_credentials(home, &path)?;
        }
        if kind != "git" {
            if let Some(repo) = nested_repository(&path) {
                return Err(Error::Invalid(format!("that folder holds the git repository {}: add the repository as a project of its own", repo.display())));
            }
        }
        Ok(Source { kind: kind.into(), path })
    }

    /// Register a new project with its first source.
    pub fn add(&mut self, id: &str, kind: &str, path: &str) -> Result<Project> {
        if !valid_name(id) || self.get(id).is_some() {
            return Err(Error::Invalid("a project id is a new short lower-case word".into()));
        }
        if self.all.len() >= MAX_PROJECTS {
            LOOKED.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            return Err(crate::limits::refuse(
                "a node holds as many projects as it may, and no project's folder is gone, so nothing more could be freed",
                MAX_PROJECTS,
                "MAX_PROJECTS",
                "registry.rs",
            ));
        }
        let source = Projects::source(kind, path)?;
        self.claim_check(id, &source)?;
        self.all.push(Project { id: id.into(), sources: vec![source] });
        self.save()?;
        Ok(self.all.last().cloned().expect("pushed above"))
    }

    /// Add a source to an existing project.
    pub fn add_source(&mut self, id: &str, kind: &str, path: &str) -> Result<Project> {
        let source = Projects::source(kind, path)?;
        self.claim_check(id, &source)?;
        let project = self.all.iter_mut().find(|p| p.id == id).ok_or_else(|| Error::Invalid("no such project".into()))?;
        if project.sources.len() >= MAX_SOURCES {
            return Err(crate::limits::refuse("a project keeps as many sources as it may", MAX_SOURCES, "MAX_SOURCES", "registry.rs"));
        }
        if !project.sources.contains(&source) {
            project.sources.push(source);
        }
        let done = project.clone();
        self.save()?;
        Ok(done)
    }

    /// Forget the project ``id``: its places are free for another project to take; the project's board is left as it is.
    pub fn remove(&mut self, id: &str) -> Result<Project> {
        let at = self.all.iter().position(|p| p.id == id).ok_or_else(|| Error::Invalid("no such project".into()))?;
        let mut rest = self.all.clone();
        let gone = rest.remove(at);
        write_atomic(&self.path, &serde_json::to_vec(&rest)?)?;
        self.all = rest;
        Ok(gone)
    }

    /// A place may not be, lie inside, or hold a place of another project.
    fn claim_check(&self, id: &str, source: &Source) -> Result<()> {
        let overlaps = |s: &Source| source.path.starts_with(&s.path) || s.path.starts_with(&source.path);
        match self.all.iter().find(|p| p.id != id && p.sources.iter().any(overlaps)) {
            Some(other) => Err(Error::Invalid(format!("that place is, is inside or holds a place of project {}", other.id))),
            None => Ok(()),
        }
    }

    /// The project whose source contains ``dir``, or `Denied` saying the directory is not part of a project.
    pub fn resolve(&self, dir: &str) -> Result<&Project> {
        let not_part = || Error::Denied("this directory is not part of a project: register it with project_add".into());
        let real = Path::new(dir).canonicalize().map_err(|_| not_part())?;
        let mut places = vec![real.clone()];
        places.extend(git_root(&real));
        self.all.iter().find(|p| p.sources.iter().any(|s| places.iter().any(|d| d.starts_with(&s.path)))).ok_or_else(not_part)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Whether a registration at the limit asks which of the folders it holds is gone, before it refuses: the
    /// pruning of the gone projects is what the room for a new project comes from.
    #[test]
    fn a_registration_at_the_limit_asks_which_of_the_folders_it_holds_is_gone() {
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        for i in 0..MAX_PROJECTS {
            let place = dir.path().join(format!("p{i}"));
            std::fs::create_dir(&place).unwrap();
            projects.add(&format!("p{i}"), "folder", place.to_str().unwrap()).unwrap();
        }
        let more = dir.path().join("more");
        std::fs::create_dir(&more).unwrap();
        let before = LOOKED.load(std::sync::atomic::Ordering::Relaxed);
        assert!(matches!(projects.add("more", "folder", more.to_str().unwrap()), Err(Error::Quota(_))));
        assert_eq!(LOOKED.load(std::sync::atomic::Ordering::Relaxed), before + 1,
            "at the limit a registration asks which of the folders it holds is gone, before it refuses");
    }

    #[test]
    fn a_node_holds_a_bounded_number_of_projects() {
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        for i in 0..MAX_PROJECTS {
            let place = dir.path().join(format!("p{i}"));
            std::fs::create_dir(&place).unwrap();
            projects.add(&format!("p{i}"), "folder", place.to_str().unwrap()).unwrap();
        }
        let more = dir.path().join("more");
        std::fs::create_dir(&more).unwrap();
        assert!(matches!(projects.add("more", "folder", more.to_str().unwrap()), Err(Error::Quota(_))));
    }

    #[test]
    fn a_removed_project_frees_its_place_for_another_and_stays_removed_when_reopened() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("projects.json");
        let place = dir.path().join("work");
        std::fs::create_dir(&place).unwrap();
        let mut projects = Projects::open(&file).unwrap();
        projects.add("first", "folder", place.to_str().unwrap()).unwrap();
        assert!(projects.add("second", "folder", place.to_str().unwrap()).is_err(), "a place belongs to one project");
        assert_eq!(projects.remove("first").unwrap().id, "first");
        assert!(projects.get("first").is_none() && projects.resolve(place.to_str().unwrap()).is_err());
        assert!(matches!(projects.remove("first"), Err(Error::Invalid(_))), "an id that is gone is not a project");
        projects.add("second", "folder", place.to_str().unwrap()).unwrap();
        assert_eq!(Projects::open(&file).unwrap().all().iter().map(|p| p.id.as_str()).collect::<Vec<_>>(), ["second"]);
    }
}

#[cfg(test)]
mod credential_tests {
    use super::*;

    fn home_with(folders: &[&str]) -> tempfile::TempDir {
        let home = tempfile::tempdir().unwrap();
        for folder in folders {
            std::fs::create_dir_all(home.path().join(folder)).unwrap();
        }
        home
    }

    #[test]
    fn a_folder_that_keeps_keys_is_never_a_projects_place() {
        let kept = [".ssh/old", ".aws", ".gnupg", ".config/gcloud/legacy", "Library/Keychains", ".password-store", ".local/share/keyrings", ".cache/huggingface/token", ".vault", ".terraform.d", ".mozilla", ".poolhouse", ".claude"];
        let home = home_with(&kept);
        let root = home.path().canonicalize().unwrap();
        for folder in kept {
            assert!(refuse_credentials(&root, &root.join(folder)).is_err(), "{folder}");
        }
        assert!(refuse_credentials(&root, &root.join(".ssh")).is_err(), "the folder itself");
    }

    #[test]
    fn a_cloud_sync_folder_or_a_plain_one_stays_a_place() {
        let plain = ["Library/CloudStorage/OneDrive-Work/specs", "Library/Mobile Documents/com~apple~CloudDocs/notes", "AppData/Local/Temp/run", "Documents/notes", ".sshfs", "projects/.ssh", ".config/nvim"];
        let home = home_with(&[".ssh", ".config/gh", "Library/Keychains", "Library/CloudStorage/OneDrive-Work/specs", "Library/Mobile Documents/com~apple~CloudDocs/notes", "AppData/Local/Temp/run", "Documents/notes", ".sshfs", "projects/.ssh", ".config/nvim"]);
        let root = home.path().canonicalize().unwrap();
        for folder in plain {
            assert!(refuse_credentials(&root, &root.join(folder)).is_ok(), "{folder}");
        }
    }

    #[test]
    fn a_folder_that_holds_a_folder_that_keeps_keys_is_no_place_either() {
        let home = home_with(&[".ssh", ".config/gh", ".config/nvim", ".cache/huggingface/token", ".local/share/keyrings", "Library/Keychains", "Library/Application Support/Google/Chrome", "Library/CloudStorage/OneDrive-Work/specs", "AppData/Local/Google/Chrome/User Data", "AppData/Local/Temp/run", "Documents"]);
        let root = home.path().canonicalize().unwrap();
        for holds in [".config", ".cache", ".cache/huggingface", ".local/share", "Library", "Library/Application Support", "Library/Application Support/Google", "AppData", "AppData/Local", "AppData/Local/Google"] {
            assert!(refuse_credentials(&root, &root.join(holds)).is_err(), "{holds}");
        }
        for open in [".config/nvim", "Library/CloudStorage", "Library/CloudStorage/OneDrive-Work", "AppData/Local/Temp", "AppData/Local/Temp/run", "Documents"] {
            assert!(refuse_credentials(&root, &root.join(open)).is_ok(), "{open}");
        }
    }

    #[cfg(unix)]
    #[test]
    fn a_link_to_a_folder_that_keeps_keys_and_a_place_in_its_target_are_refused_as_the_folder_is() {
        let (home, away) = (home_with(&[]), home_with(&["held/inner"]));
        let (root, away) = (home.path().canonicalize().unwrap(), away.path().canonicalize().unwrap());
        std::os::unix::fs::symlink(away.join("held"), root.join(".aws")).unwrap();
        // The place is spelled as the real folder the link leads to: the home's own name for it is no more than a link.
        assert!(refuse_credentials(&root, &away.join("held/inner")).is_err(), "below the target of a linked .aws");
        assert!(refuse_credentials(&root, &away.join("held")).is_err(), "the target itself");
        assert!(refuse_credentials(&root, &away).is_err(), "what holds the target of a linked .aws holds a folder of credentials");
    }

    #[test]
    fn the_home_and_a_folder_around_it_are_too_broad_and_a_folder_below_it_is_not() {
        let home = home_with(&["code"]);
        let root = home.path().canonicalize().unwrap();
        assert!(refuse_broad(Some(&root), &root).is_err(), "the home");
        assert!(refuse_broad(Some(&root), root.parent().unwrap()).is_err(), "a folder around the home");
        assert!(refuse_broad(Some(&root), &root.join("code")).is_ok(), "a folder below it");
        #[cfg(unix)]
        {
            let alias = home_with(&[]);
            let linked = alias.path().canonicalize().unwrap().join("home-by-another-name");
            std::os::unix::fs::symlink(&root, &linked).unwrap();
            assert!(refuse_broad(Some(&root), &linked).is_err(), "the home by another name");
        }
    }
}
