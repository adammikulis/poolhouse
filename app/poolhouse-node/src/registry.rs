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

    /// Whether a place is a folder that can be read. `read_dir` answers what is there: a name that is no folder at
    /// all, or no name at all, is gone — no entries can be listed — while a folder whose entries a permission
    /// denies answers only a denial, which is a place the node cannot tell a thing about, and holds as not gone.
    /// A place with no entries of its own, an empty folder, is a folder that can be read, and stands there.
    fn place_readable(path: &Path) -> bool {
        match std::fs::read_dir(path) {
            Ok(_) => true,
            Err(e) => !matches!(e.kind(), std::io::ErrorKind::NotFound | std::io::ErrorKind::NotADirectory),
        }
    }

    /// Forget every project whose places are all gone — a folder no more, or no folder at all where its name stands
    /// (what a cleaned workspace leaves of a scratch clone it registered) — and save the forgetting. A folder whose
    /// entries cannot be read is not gone, and its project stands. How many projects were forgotten.
    pub fn prune_gone(&mut self) -> Result<usize> {
        let mut rest: Vec<Project> = Vec::with_capacity(self.all.len());
        let mut gone = 0;
        for project in self.all.iter() {
            if project.sources.iter().any(|s| Self::place_readable(&s.path)) {
                rest.push(project.clone());
            } else {
                gone += 1;
            }
        }
        if gone == 0 {
            return Ok(0);  // nothing was forgotten: the file stands as it is, and is written no more
        }
        self.all = rest;
        self.save()?;
        Ok(gone)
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

    /// Register a new project with its first source. At the bound, the node first forgets the projects whose places
    /// are all gone, and a project still cannot take the room when nothing is gone: the refusal then says so.
    pub fn add(&mut self, id: &str, kind: &str, path: &str) -> Result<Project> {
        if !valid_name(id) || self.get(id).is_some() {
            return Err(Error::Invalid("a project id is a new short lower-case word".into()));
        }
        if self.all.len() >= MAX_PROJECTS {
            if self.prune_gone()? == 0 {
                return Err(crate::limits::refuse(
                    "a node holds as many projects as it may, and no project's folder is gone, so nothing more could be freed",
                    MAX_PROJECTS, "MAX_PROJECTS", "registry.rs"));
            }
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

    /// The sentence a refusal carries. A test reads it through this, never by naming a Quota with a binding of its
    /// own: the standing check a_quota_refusal_is_built_by_a_limits_helper_and_nowhere_else (tests/quota_refusals.rs)
    /// scans the product code of every src file, and a test module is blanked from that scan only when its attribute,
    /// seen as a word, carries the word test — so a test fn here names the variant no other than as Quota(_) and
    /// reads what it says through this helper.
    fn said_of(error: &Result<Project>) -> &str {
        match error {
            Err(Error::Quota(said)) => said,
            other => panic!("a refusal was asked for: {other:?}"),
        }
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

    /// The node's places, as its projects spell them.
        /// The node's places, as its projects spell them.
    fn places_of(projects: &Projects) -> Vec<PathBuf> {
        projects.all().iter().map(|p| p.sources[0].path.clone()).collect()
    }

    /// A folder that is there but whose entries cannot be read: the place `place_readable` must hold as not gone. On unix
    /// the hold is a permission bit, which a root process passes; on Windows it is a file whose name the folder's took,
    /// which `read_dir` answers as no folder. Where nothing can hold, the caller returns.
        /// A folder that is there but whose entries cannot be read: the place `place_readable` must hold as not gone. On unix
    /// the hold is a permission bit, which a root process passes; on Windows it is a file whose name the folder's took,
    /// which `read_dir` answers as no folder. Where nothing can hold, the caller returns.
    fn unreadable_folder(dir: &Path) -> Option<PathBuf> {
        let held = dir.join("held-unreadable");
        #[cfg(unix)]
        {
            std::fs::create_dir_all(held.join("inside")).unwrap();
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&held, std::fs::Permissions::from_mode(0o000)).unwrap();
            if std::fs::read_dir(&held).is_ok() {
                // A root process passes the bit: the hold cannot be built here, and a test without it would check nothing.
                std::fs::set_permissions(&held, std::fs::Permissions::from_mode(0o755)).unwrap();
                return None;
            }
            assert!(std::fs::metadata(&held).is_ok(), "the folder is there under the hold");
        }
        #[cfg(not(unix))]
        {
            std::fs::File::create(&held).unwrap();
        }
        assert!(std::fs::read_dir(&held).is_err(), "the hold does not hold");
        Some(held)
    }

    /// The folder made readable again — or, off a stand-in's name, put back as a folder.
        /// The folder made readable again — or, off a stand-in's name, put back as a folder.
    fn hold_off(held: &Path) {
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(held, std::fs::Permissions::from_mode(0o755)).unwrap();
        }
        #[cfg(not(unix))]
        {
            std::fs::remove_file(held).unwrap();
            std::fs::create_dir(held).unwrap();
        }
    }

    #[test]
    fn a_full_node_forgets_the_projects_whose_folder_is_gone_and_takes_the_new_one() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("projects.json");
        let mut projects = Projects::open(&file).unwrap();
        fill(&mut projects, dir.path(), "folder", MAX_PROJECTS);
        let places = places_of(&projects);
        assert_eq!(projects.prune_gone().unwrap(), 0, "nothing is gone yet");
        // One place that is there and one that is not, at a project of two sources: only when every place of a project is
        // gone is the project gone, so this one keeps its room.
        std::fs::create_dir(places[3].join("scratch")).unwrap();
        projects.add_source("p3", "folder", places[3].join("scratch").to_str().unwrap()).unwrap();
        std::fs::remove_dir_all(places[3].join("scratch")).unwrap();
        std::fs::remove_dir_all(&places[17]).unwrap();
        let more = dir.path().join("more");
        std::fs::create_dir(&more).unwrap();
        assert_eq!(projects.add("more", "folder", more.to_str().unwrap()).unwrap().id, "more", "the new project takes the room the pruned one left");
        let ids: Vec<String> = projects.all().iter().map(|p| p.id.clone()).collect();
        assert_eq!(ids.len(), MAX_PROJECTS, "one project was pruned for the room it left, and only the one whose every folder was gone");
        assert!(ids.contains(&"p3".into()), "a project with a place that can be read keeps its room");
        assert!(!ids.contains(&"p17".into()), "and the one whose folder is gone is forgotten");
        assert_eq!(Projects::open(&file).unwrap().all().len(), MAX_PROJECTS, "the pruning is saved, not only in memory");
    }

    #[test]
    fn a_full_node_frees_the_gone_projects_and_holds_the_one_whose_folder_cannot_be_read() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("projects.json");
        let mut projects = Projects::open(&file).unwrap();
        // The node is at its bound. p0's folder is there but its entries cannot be read — a permission denied to a
        // listing — and p1's folder is no name at all, which is what a cleaned workspace's scratch clone leaves.
        let places = fill(&mut projects, dir.path(), "folder", MAX_PROJECTS);
        let Some(held) = unreadable_folder(dir.path()) else { return };
        std::fs::remove_dir_all(&places[0]).unwrap();
        std::fs::rename(&held, &places[0]).unwrap();
        std::fs::remove_dir_all(&places[1]).unwrap();
        let more = dir.path().join("more");
        std::fs::create_dir(&more).unwrap();
        assert_eq!(projects.add("more", "folder", more.to_str().unwrap()).unwrap().id, "more", "the gone project's room is taken by the new one");
        assert_eq!(projects.all().len(), MAX_PROJECTS, "the gone project is forgotten and every other one is held");
        assert_eq!(projects.get("p1"), None, "and it is the project whose folder is no name at all that went");
        assert_eq!(projects.get("p0").map(|p| p.id.as_str()), Some("p0"), "and it is the project whose folder cannot be read that stays");
        // At the bound again — p1's room taken by `more`, and p255's folder `fill` made and named once more, so only
        // p0's unreadable folder is left — the node refuses and says the plain sentence: a listing answers the denial
        // there, so a folder that cannot be read is no folder that is gone.
        let last = dir.path().join("last");
        std::fs::create_dir(&last).unwrap();
        let refused = projects.add("last", "folder", last.to_str().unwrap());
        assert!(matches!(refused, Err(Error::Quota(_))), "a folder that cannot be read is not gone, so nothing was freed and the project is refused");
        assert_eq!(said_of(&refused), format!(
            "a node holds as many projects as it may, and no project's folder is gone, so nothing more could be freed (the limit is {MAX_PROJECTS}, set by MAX_PROJECTS in registry.rs)."
        ), "the refusal is the plain sentence, and it forgets nothing");
        assert_eq!(projects.get("p0").map(|p| p.id.as_str()), Some("p0"), "and the hold's project stands in memory");
        assert_eq!(Projects::open(&file).unwrap().get("p0").is_some(), true, "and in the file the node gives back");
        // The hold's folder given back readable is no place to prune either; give it to nothing, and its room is there.
        hold_off(&places[0]);
        assert_eq!(projects.prune_gone().unwrap(), 0, "a folder that can be read again is no place to prune, and the hold's project stands");
        std::fs::remove_dir_all(&places[0]).unwrap();
        let last_again = dir.path().join("last-again");
        std::fs::create_dir(&last_again).unwrap();
        assert_eq!(projects.add("last-again", "folder", last_again.to_str().unwrap()).unwrap().id, "last-again", "the hold's folder, gone to a listing, gives the room its kept days held");
    }

    #[test]
    fn a_place_that_is_a_name_a_file_took_is_gone_and_frees_its_room() {
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        let places = fill(&mut projects, dir.path(), "folder", MAX_PROJECTS);
        // A place now no folder at all, but a name a file took — an unmounted volume's mount point under its own name.
        // A stat answers the name there; a listing of its entries answers no folder, which is gone. The pruner looks at
        // it, finds the project gone, frees its room, and the ask that made it look takes the room itself.
        std::fs::remove_dir_all(&places[2]).unwrap();
        std::fs::write(&places[2], "a name no folder gives").unwrap();
        let later = dir.path().join("later");
        std::fs::create_dir(&later).unwrap();
        assert_eq!(projects.add("later", "folder", later.to_str().unwrap()).unwrap().id, "later", "a place no folder gives is gone, and its room is taken");
        assert_eq!(projects.get("p2"), None, "and the project that stood in it is forgotten");
        assert_eq!(projects.all().len(), MAX_PROJECTS, "and the node holds its bound once more");
    }

    #[test]
    fn a_folder_that_cannot_be_read_is_not_gone_and_its_project_is_never_pruned() {
        // The behaviour this change must not change, in the node's own terms: at the bound, the project whose
        // folder is there but cannot be read holds its place — it is not gone, so no pruning takes it — while a
        // project whose folder is gone gives its room back when the node looks. `add` is what makes the node look.
        let dir = tempfile::tempdir().unwrap();
        let Some(held) = unreadable_folder(dir.path()) else { return };
        let file = dir.path().join("projects.json");
        let mut projects = Projects::open(&file).unwrap();
        projects.add("held", "folder", held.to_str().unwrap()).unwrap();
        fill(&mut projects, dir.path(), "folder", MAX_PROJECTS - 1);  // the node at its bound
        // One folder is gone, and it is not the unreadable one's: a registration asks the node to look, and it
        // takes the gone project's room while the unreadable one's stands held.
        let gone = places_of(&projects).into_iter().last().unwrap();
        std::fs::remove_dir_all(&gone).unwrap();
        let more = dir.path().join("more");
        std::fs::create_dir(&more).unwrap();
        assert_eq!(projects.add("more", "folder", more.to_str().unwrap()).unwrap().id, "more", "the room a gone folder left is taken");
        assert_eq!(projects.all().len(), MAX_PROJECTS, "and no project but the gone one's gave its place");
        assert_eq!(Projects::open(&file).unwrap().get("held").map(|p| p.id.as_str()), Some("held"), "the project whose folder cannot be read stands saved");
        // A node that looks at no folder it holds cannot take back a room a gone folder left: the pinned form of
        // the old probe, standing at HEAD and with this change alike. Its own pruner answers here — `add` asked
        // the node to look, and only the gone one's place gave its room back — while the hold's project stands.
        hold_off(&held);
        let gone2 = places_of(&projects).into_iter().last().unwrap();
        std::fs::remove_dir_all(&gone2).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 1, "a node that looks takes back the room of the gone folder only");
        assert_eq!(projects.all().len(), MAX_PROJECTS - 1, "and no project but the gone one's gave its place");
        assert!(projects.get("held").is_some(), "and the project whose folder stands holds its place throughout");
        let again = dir.path().join("again");
        std::fs::create_dir(&again).unwrap();
        assert_eq!(projects.add("again", "folder", again.to_str().unwrap()).unwrap().id, "again", "which the next ask takes");
        assert_eq!(projects.all().len(), MAX_PROJECTS, "and the node stands full once more");
    }

    #[test]
    fn a_registration_at_the_bound_prunes_only_a_project_whose_every_place_is_gone() {
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        // One project at a folder that cannot be read and one at a folder that is gone, and the node at its bound.
        let Some(held) = unreadable_folder(dir.path()) else { return };
        projects.add("held", "folder", held.to_str().unwrap()).unwrap();
        fill(&mut projects, dir.path(), "folder", MAX_PROJECTS - 1);
        let gone = places_of(&projects).into_iter().last().unwrap();
        std::fs::remove_dir_all(&gone).unwrap();
        let more = dir.path().join("more");
        std::fs::create_dir(&more).unwrap();
        assert_eq!(projects.add("more", "folder", more.to_str().unwrap()).unwrap().id, "more", "the room the gone project left is taken");
        assert!(projects.get("held").is_some(), "and the project whose folder only cannot be read keeps its room");
        assert_eq!(projects.all().len(), MAX_PROJECTS);
        assert_eq!(Projects::open(&dir.path().join("projects.json")).unwrap().all().len(), MAX_PROJECTS, "and the pruning is saved");
    }

    #[test]
    fn an_empty_folder_is_a_folder_that_can_be_read_and_an_unreadable_one_is_not_gone() {
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        let empty = dir.path().join("empty");
        std::fs::create_dir(&empty).unwrap();
        projects.add("empty", "folder", empty.to_str().unwrap()).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 0, "an empty folder can be read");
        let Some(unreadable) = unreadable_folder(dir.path()) else { return };
        projects.all.iter_mut().find(|p| p.id == "empty").unwrap().sources.push(Source { kind: "folder".into(), path: unreadable.clone() });
        assert_eq!(projects.prune_gone().unwrap(), 0, "a folder that cannot be read is not gone, and its project stays");
        assert_eq!(projects.all().len(), 1);
        // A folder no more, where the unreadable one is: it is gone, and the empty one still holds the project.
        std::fs::remove_dir_all(&empty).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 0, "the place that cannot be read still holds the project");
        // And the unreadable place gone too — its name given to nothing — so every place of the project is gone.
        hold_off(&unreadable);
        std::fs::remove_dir_all(&unreadable).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 1, "and when every place is gone, the project goes with them");
        assert!(projects.all().is_empty());
    }

    #[test]
    fn a_project_whose_scratch_clone_is_gone_is_pruned_and_its_room_taken() {
        // A scratch clone the node made is a repository, and the folder it stands in is the registered place. When
        // the clone's work is cleaned away, the folder is gone to a listing of its entries — and `prune_gone` asks
        // every place that way, so the registration is forgotten and its room is there for the next project.
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("projects.json");
        let mut projects = Projects::open(&file).unwrap();
        let work = dir.path().join("work");
        std::fs::create_dir_all(&work).unwrap();
        git_repo(&work);
        projects.add("gone-clone", "git", work.to_str().unwrap()).unwrap();
        std::fs::remove_dir_all(&work).unwrap();  // the clone is no more, as a cleaned workspace leaves it
        assert_eq!(projects.get("gone-clone").map(|p| p.id.as_str()), Some("gone-clone"), "a folder no more holds its place until a registration is asked after it");
        assert_eq!(projects.prune_gone().unwrap(), 1, "a listing finds the repository's folder gone");
        assert_eq!(projects.get("gone-clone"), None, "and its registration is forgotten with it");
        assert_eq!(Projects::open(&file).unwrap().get("gone-clone"), None, "and the forgetting is saved, not only in memory");
        // A prune that frees nothing writes nothing: what cannot be written down is not forgotten, and the file
        // stands as the forgetting wrote it.
        let before = std::fs::read_to_string(&file).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 0, "every place of what stands is there to a listing");
        assert_eq!(std::fs::read_to_string(&file).unwrap(), before, "and a prune that frees nothing touches the file no more");
    }

    #[test]
    fn a_full_node_frees_the_room_of_a_place_that_is_a_name_a_file_took() {
        // A place given back as no folder at all but a name a file took — an unmounted volume's mount point under its
        // own name — stands there to a stat and gone to a listing. `add`, asked at the bound, prunes by a listing and
        // takes the room a stat sees nowhere gone.
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("projects.json");
        let mut projects = Projects::open(&file).unwrap();
        fill(&mut projects, dir.path(), "folder", MAX_PROJECTS);
        let last_place = places_of(&projects).into_iter().last().unwrap();
        std::fs::remove_dir_all(&last_place).unwrap();
        std::fs::write(&last_place, "a name no folder gives").unwrap();
        assert!(std::fs::metadata(&last_place).is_ok(), "a stat answers the name there");
        assert!(std::fs::read_dir(&last_place).is_err(), "and a listing of its entries answers no folder");
        let later = dir.path().join("later");
        std::fs::create_dir(&later).unwrap();
        assert_eq!(projects.add("later", "folder", later.to_str().unwrap()).unwrap().id, "later", "the ask prunes at the bound and takes the room a stat sees nowhere gone");
        assert_eq!(projects.all().len(), MAX_PROJECTS, "and the node holds its bound once more");
        assert_eq!(Projects::open(&file).unwrap().get("later").is_some(), true, "and the new registration stands saved");
        assert_eq!(Projects::open(&file).unwrap().get("p255"), None, "and the project whose place was the name a file took is forgotten");
    }

    #[test]
    fn a_full_node_tells_in_its_refusal_that_nothing_was_gone_and_holds_every_project() {
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        fill(&mut projects, dir.path(), "git", MAX_PROJECTS);
        let more = dir.path().join("more");
        std::fs::create_dir_all(&more).unwrap();
        git_repo(&more);
        let refused = projects.add("more", "git", more.to_str().unwrap());
        assert!(matches!(refused, Err(Error::Quota(_))), "a full node refuses a project: {refused:?}");
        assert_eq!(said_of(&refused), format!(
            "a node holds as many projects as it may, and no project's folder is gone, so nothing more could be freed (the limit is {MAX_PROJECTS}, set by MAX_PROJECTS in registry.rs)."
        ), "the refusal says in one plain sentence what happened: no folder was gone, so nothing could be freed, and names the limit");
        assert_eq!(projects.all().len(), MAX_PROJECTS, "a refusal removes nothing");
        assert_eq!(Projects::open(&dir.path().join("projects.json")).unwrap().all().len(), MAX_PROJECTS, "and holds them in the file it keeps");
    }

    #[test]
    fn a_full_node_holds_the_room_of_a_folder_whose_entries_a_permission_denies_and_says_so() {
        // The hold of an unreadable folder — which is there to a listing that cannot read it — is what keeps a full
        // node refusing, in its one plain sentence.
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        fill(&mut projects, dir.path(), "folder", MAX_PROJECTS);
        let Some(hold) = unreadable_folder(dir.path()) else { return };
        let last_place = places_of(&projects).into_iter().last().unwrap();
        std::fs::remove_dir_all(&last_place).unwrap();
        std::fs::rename(&hold, &last_place).unwrap();
        assert_eq!(projects.all().len(), MAX_PROJECTS, "the node stands full, with the hold's folder as the only room it kept");
        assert_eq!(projects.prune_gone().unwrap(), 0, "a folder whose entries cannot be read is not gone");
        let at_bound = dir.path().join("at-bound");
        std::fs::create_dir(&at_bound).unwrap();
        let refused = projects.add("at-bound", "folder", at_bound.to_str().unwrap());
        assert!(matches!(refused, Err(Error::Quota(_))), "a full node whose only room is an unreadable folder refuses a project");
        assert_eq!(said_of(&refused), format!(
            "a node holds as many projects as it may, and no project's folder is gone, so nothing more could be freed (the limit is {MAX_PROJECTS}, set by MAX_PROJECTS in registry.rs)."
        ), "and the refusal says, in one sentence, what happened: nothing was gone, nothing was freed");
        hold_off(&last_place);  // readable once more: its entries are listed, and the folder is there
        std::fs::remove_dir_all(&last_place).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 1, "and where the folder is truly gone, the room is there again");
        assert_eq!(projects.add("at-bound", "folder", at_bound.to_str().unwrap()).unwrap().id, "at-bound", "which the next ask takes");
    }

    #[test]
    fn a_project_is_pruned_only_when_every_its_folders_is_gone() {
        let dir = tempfile::tempdir().unwrap();
        let mut projects = Projects::open(&dir.path().join("projects.json")).unwrap();
        let (main, kept) = (dir.path().join("main"), dir.path().join("main/scratch"));
        std::fs::create_dir_all(&kept).unwrap();
        projects.add("main", "folder", main.to_str().unwrap()).unwrap();
        projects.add_source("main", "folder", kept.to_str().unwrap()).unwrap();
        std::fs::remove_dir_all(&kept).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 0, "one place can still be read, so the project stays");
        std::fs::remove_dir_all(&main).unwrap();
        assert_eq!(projects.prune_gone().unwrap(), 1, "and every place is gone now");
        assert!(projects.all().is_empty());
    }

    /// Projects of ``kind``, each at an empty folder ``dir``/p{i} it makes and named after it — a folder that is
    /// there to a listing needs no name within — added through `add`, ``most`` of them beyond what is already there.
    /// Names a project of another way took are skipped. The folders are canonicalized, as `add` keeps them, and
    /// stand given a name.
        /// Projects of ``kind``, each at an empty folder ``dir``/p{i} it makes and named after it — a folder that is
    /// there to a listing needs no name within — added through `add`, ``most`` of them beyond what is already there.
    /// Names a project of another way took are skipped. The folders are canonicalized, as `add` keeps them, and
    /// stand given a name.
    fn fill(projects: &mut Projects, dir: &Path, kind: &str, most: usize) -> Vec<PathBuf> {
        let named: Vec<String> = projects.all().iter().map(|p| p.id.clone()).collect();
        (0..)
            .map(|i| format!("p{i}"))
            .filter(|name| !named.contains(name))
            .take(most)
            .map(|name| {
                let place = dir.join(&name);
                std::fs::create_dir(&place).unwrap();
                if kind == "git" {
                    git_repo(&place);
                }
                let said = projects.add(&name, kind, place.to_str().unwrap());
                assert!(said.is_ok(), "project {name}: {said:?}");
                place.canonicalize().unwrap()
            })
            .collect()
    }

    /// A folder given a repository the way a scratch clone's folder has one: `git init` alone, with no work
    /// cleaned away in it. `add` keeps a git source at its repository's root, so the place it registers is the
    /// folder's own name.
        /// A folder given a repository the way a scratch clone's folder has one: `git init` alone, with no work
    /// cleaned away in it. `add` keeps a git source at its repository's root, so the place it registers is the
    /// folder's own name.
    fn git_repo(dir: &Path) {
        let done = std::process::Command::new("git").arg("-C").arg(dir)
            .args(["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "init.defaultBranch=main", "init", "-q"])
            .status().unwrap();
        assert!(done.success());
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
