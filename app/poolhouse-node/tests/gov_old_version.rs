//! A pool directory of another charter version is never read or converted: opening the pool says so in one plain sentence, and the node sets
//! the directory aside, byte for byte what it was, and starts in no pool (`set_aside`).
//!
//! The pool is made by this build (a real founded pool of the test kit) and then made over into a pool of charter version 3 in two ways:
//! only its version number changed, and a whole version 3 charter (`strength` for `claim`, no `floors`, no `first.admission_signer`) whose pool
//! id, directory and founding act agree with each other, so nothing but the version tells it from a pool of its own version.

mod kit;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use kit::gov::*;
use poolhouse_node::error::Error;
use poolhouse_node::fsutil::sha256_hex;
use poolhouse_node::gov::charter::{Unit, OTHER_VERSION};
use poolhouse_node::gov::pool::GovPool;
use poolhouse_node::membership::{Policy, Pool};
use poolhouse_node::node::Node;
use poolhouse_node::row::canonical;
use serde_json::{json, Value};
use tempfile::TempDir;

const A: u8 = 1;

/// A state directory holding the pool a real node of this build founds, and the directory of that pool.
fn founded() -> (TempDir, PathBuf) {
    let state = kit::short_dir();
    let charter = charter(&[phone_admin(A, "ann"), weak(2, "ann")], Policy::Secure, Unit::Person);
    let pool = GovPool::create(state.path(), found_act(&charter)).unwrap();
    let dir = pool.dir().to_path_buf();
    drop(pool);
    (state, dir)
}

fn read(file: &Path) -> Value {
    serde_json::from_slice(&std::fs::read(file).unwrap()).unwrap()
}

/// The pool made over into one whose founding charter is version 3 and whose only change is that number.
fn only_the_version(dir: &Path) {
    let mut found = read(&dir.join("charter.json"));
    found["body"]["v"] = json!(3);
    std::fs::write(dir.join("charter.json"), found.to_string()).unwrap();
}

/// The pool made over into a pool of charter version 3 as that version wrote one, with the id of its own anchor: the directory is renamed
/// to it and the founding act names it. The keys' acceptances stay what they were, for no member of this build could check them.
fn whole_version_three(dir: &Path) -> PathBuf {
    let mut found = read(&dir.join("charter.json"));
    let body = found["body"].as_object_mut().unwrap();
    body.insert("v".into(), json!(3));
    body.remove("floors");
    body["first"].as_object_mut().unwrap().remove("delegate");
    for key in body["admins"].as_array_mut().unwrap() {
        let key = key.as_object_mut().unwrap();
        let claim = key.remove("claim").unwrap();
        key.insert("strength".into(), json!(if claim["method"] == "phone-keystore" { "strong" } else { "weak" }));
    }
    let mut bare = found["body"].clone();
    bare["admins"].as_array_mut().unwrap().iter_mut().for_each(|k| k["acceptance"] = json!(""));
    let id = sha256_hex(canonical(&bare).as_bytes())[..32].to_string();
    found["pool"] = json!(id);
    found["nonce"] = json!(id);
    std::fs::write(dir.join("charter.json"), found.to_string()).unwrap();
    let renamed = dir.parent().unwrap().join(&id);
    std::fs::rename(dir, &renamed).unwrap();
    renamed
}

/// Every file under ``root`` with its bytes, by path relative to it, and every directory.
fn tree(root: &Path) -> BTreeMap<PathBuf, Option<Vec<u8>>> {
    fn walk(root: &Path, at: &Path, out: &mut BTreeMap<PathBuf, Option<Vec<u8>>>) {
        for entry in std::fs::read_dir(at).unwrap() {
            let path = entry.unwrap().path();
            let relative = path.strip_prefix(root).unwrap().to_path_buf();
            if path.is_dir() {
                out.insert(relative, None);
                walk(root, &path, out);
            } else {
                out.insert(relative, Some(std::fs::read(&path).unwrap()));
            }
        }
    }
    let mut out = BTreeMap::new();
    walk(root, root, &mut out);
    out
}

#[test]
fn a_pool_of_charter_version_three_is_set_aside_as_it_was_and_the_node_starts_in_no_pool() {
    for (what, make) in [("only its version number changed", only_the_version as fn(&Path)), ("a whole version 3 charter", |dir: &Path| drop(whole_version_three(dir)))] {
        let (state, dir) = founded();
        make(&dir);
        let before = tree(&state.path().join("pools"));
        assert_eq!(before.keys().filter(|p| p.components().count() == 1).count(), 1, "{what}: one pool directory is planted");
        assert!(matches!(Pool::load(state.path()), Err(Error::Invalid(ref m)) if m.as_str() == OTHER_VERSION), "{what}: the pool is not read as no pool");

        let node = Node::open(state.path()).unwrap_or_else(|e| panic!("{what}: the node does not start: {e}"));
        assert!(node.members.is_unfounded(), "{what}: it is in no pool");
        let say = node.pool_status()["set_aside"].as_str().unwrap().to_string();
        assert!(say.contains("another version of Poolhouse") || say.contains("this version of Poolhouse"), "{what}: {say}");
        drop(node);

        let aside: Vec<PathBuf> = std::fs::read_dir(state.path().join("pools-set-aside")).unwrap().map(|e| e.unwrap().path()).collect();
        assert_eq!(aside.len(), 1, "{what}");
        let kept = tree(&aside[0]);
        let (name, _) = before.iter().find(|(p, _)| p.components().count() == 1).unwrap();
        let was: BTreeMap<PathBuf, Option<Vec<u8>>> = before.iter().filter_map(|(p, b)| p.strip_prefix(name).ok().filter(|r| !r.as_os_str().is_empty()).map(|r| (r.to_path_buf(), b.clone()))).collect();
        assert_eq!(kept, was, "{what}: the old pool is byte for byte what it was, neither converted nor rebuilt");
        assert_eq!(std::fs::read_dir(state.path().join("pools")).unwrap().count(), 0, "{what}: and no pool was made beside it");
    }
}

#[test]
fn a_pool_of_its_own_version_beside_the_same_state_still_opens() {
    let (state, dir) = founded();
    let before = tree(&dir);
    let node = Node::open(state.path()).unwrap_or_else(|e| panic!("a pool of this version does not open: {e}"));
    assert!(node.members.gov().is_some(), "the pool is read");
    drop(node);
    assert_eq!(read(&dir.join("charter.json"))["body"]["v"], json!(4));
    assert_eq!(tree(&dir).keys().collect::<Vec<_>>(), before.keys().collect::<Vec<_>>());
}
