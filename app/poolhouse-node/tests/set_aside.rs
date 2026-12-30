//! A pool this build cannot read for what its files say is set aside: moved whole and unchanged, with the device in no pool, told of
//! it and able to make a pool again. A pool that cannot be read for any other reason stops the node, with nothing moved.

mod kit;

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use kit::gov::person;
use kit::govnode::{found, ANN};
use kit::grants::Spec;
use kit::netkit::*;
use poolhouse_node::error::Error;
use poolhouse_node::membership::Policy;
use poolhouse_node::node::Node;
use poolhouse_node::row::Kind;
use serde_json::{json, Value};
use tempfile::TempDir;

/// Every file under ``at`` with its bytes.
fn tree(at: &Path) -> BTreeMap<PathBuf, Vec<u8>> {
    let mut out = BTreeMap::new();
    for entry in std::fs::read_dir(at).unwrap() {
        let path = entry.unwrap().path();
        out.insert(path.strip_prefix(at).unwrap().to_path_buf(), std::fs::read(&path).unwrap());
    }
    out
}

fn copy(from: &Path, to: &Path) {
    poolhouse_node::fsutil::private_dir(to).unwrap();
    for entry in std::fs::read_dir(from).unwrap() {
        let entry = entry.unwrap();
        if entry.file_type().unwrap().is_dir() {
            copy(&entry.path(), &to.join(entry.file_name()));
        } else {
            let _ = std::fs::copy(entry.path(), to.join(entry.file_name())); // a lock held by the running node is not part of the state
        }
    }
}

/// The state of a founder whose pool has a second member, as its node left it; the directory of the pool; the member.
fn stopped_founder() -> (TempDir, PathBuf, Dev) {
    let (a, b) = (device(), device());
    found(&a, person(ANN, "ann"), "secure");
    a.join_with_code(&b);
    let state = kit::short_dir();
    copy(a.dir.path(), state.path());
    let pool = std::fs::read_dir(state.path().join("pools")).unwrap().next().unwrap().unwrap().path();
    (state, pool, b)
}

/// ``edit`` made to the first admit act saved in ``pool``.
fn edit_admit(pool: &Path, edit: impl FnOnce(&mut Value)) {
    let file = pool.join("acts.json");
    let mut held: Value = serde_json::from_slice(&std::fs::read(&file).unwrap()).unwrap();
    edit(held["acts"].as_array_mut().unwrap().iter_mut().find(|a| a["kind"] == "admit").expect("an admit"));
    std::fs::write(file, held.to_string()).unwrap();
}

fn kept(state: &Path) -> Vec<PathBuf> {
    std::fs::read_dir(state.join("pools-set-aside")).map(|d| d.map(|e| e.unwrap().path()).collect()).unwrap_or_default()
}

fn said(node: &Node) -> String {
    node.pool_status()["set_aside"].as_str().unwrap().to_string()
}

fn audit_lines(node: &mut Node) -> usize {
    let entries = node.view("pool").unwrap();
    entries.iter().filter(|e| e.fields.get("event").and_then(Value::as_str) == Some("pool.set_aside")).count()
}

#[test]
fn a_pool_whose_saved_files_do_not_parse_or_verify_is_set_aside_unchanged_and_the_device_starts_in_no_pool() {
    let cases: [(&str, fn(&Path)); 3] = [
        ("an admit of the build before roles", |pool| edit_admit(pool, |act| drop(act["body"].as_object_mut().unwrap().remove("person")))),
        ("a signature that does not verify", |pool| edit_admit(pool, |act| act["signatures"][0]["sig"] = json!("00".repeat(64)))),
        ("bytes that are not JSON", |pool| std::fs::write(pool.join("seen.json"), "{").unwrap()),
    ];
    for (what, damage) in cases {
        let (state, pool, member) = stopped_founder();
        damage(&pool);
        let (name, before) = (pool.file_name().unwrap().to_string_lossy().to_string(), tree(&pool));

        let mut a = kit::node(state.path());
        let status = a.pool_status();
        assert_eq!((status["pool"].as_str(), status["governance"]["mode"].as_str()), (Some(""), Some("unfounded")), "{what}");
        let members = status["members"].as_array().unwrap();
        assert!(members.len() == 1 && members[0]["self"] == true && status["join_code_open"] == false, "{what}: nothing is admitted: {status}");
        assert_eq!(std::fs::read_dir(state.path().join("pools")).unwrap().count(), 0, "{what}");
        let aside = kept(state.path());
        assert!(aside.len() == 1 && aside[0].file_name().unwrap().to_string_lossy().starts_with(&name), "{what}: {aside:?}");
        assert_eq!(tree(&aside[0]), before, "{what}: moved whole and unchanged");
        let say = said(&a);
        assert!(say.contains("set aside") && say.contains("pool again") && say.contains("add your devices again"), "{what}: {say}");
        assert_eq!(audit_lines(&mut a), 1, "{what}");
        assert!(a.members.get(&member.fp()).is_none(), "{what}: the former member is nobody here");

        // the next start says the same and moves and records nothing more; a pool can then be made again
        drop(a);
        let mut again = kit::node(state.path());
        assert!(said(&again).contains("set aside"), "{what}");
        assert_eq!((kept(state.path()).len(), audit_lines(&mut again)), (1, 1), "{what}");
        again.rig_bind_device_key();
        again.pool_create_device("home", Policy::Secure, "").unwrap_or_else(|e| panic!("{what}: no pool can be made again: {e}"));
        assert_eq!(said(&again), "", "{what}: a pool made again ends the notice");
        assert_eq!(kept(state.path()).len(), 1, "{what}: the old one is still kept");
    }
}

#[test]
fn a_pool_file_that_cannot_be_read_or_is_missing_stops_the_node_and_nothing_is_moved() {
    let cases: [(&str, fn(&Path), fn(&Error) -> bool); 2] = [
        // a directory where the file was: the read is refused by the system (access denied on Windows), whoever runs the test
        ("a file the system does not let be read", |pool| {
            std::fs::remove_file(pool.join("acts.json")).unwrap();
            std::fs::create_dir(pool.join("acts.json")).unwrap();
        }, |e| matches!(e, Error::Io(_))),
        ("a file that is missing", |pool| std::fs::remove_file(pool.join("seen.json")).unwrap(), |e| matches!(e, Error::Damaged(_))),
    ];
    for (what, damage, expected) in cases {
        let (state, pool, _member) = stopped_founder();
        damage(&pool);
        let error = Node::open(state.path()).err().unwrap_or_else(|| panic!("{what}: the node started"));
        assert!(expected(&error), "{what}: {error:?}");
        assert!(pool.is_dir() && kept(state.path()).is_empty() && !state.path().join("set-aside.json").exists(), "{what}: nothing is moved");
    }
}

#[cfg(unix)]
#[test]
fn a_pool_file_without_read_permission_stops_the_node_and_nothing_is_moved() {
    use std::os::unix::fs::PermissionsExt;
    let (state, pool, _member) = stopped_founder();
    let file = pool.join("acts.json");
    std::fs::set_permissions(&file, std::fs::Permissions::from_mode(0o000)).unwrap();
    if std::fs::read(&file).is_ok() {
        return; // an account that reads whatever its permissions say
    }
    assert!(matches!(Node::open(state.path()), Err(Error::Io(_))));
    assert!(pool.is_dir() && kept(state.path()).is_empty());
}

/// A grant entry the pool never honoured (no approval on the admin's phone), written on the board.
fn waiting_row(pool: &kit::pool::Founded, gid: &str) {
    let mut row = pool.typed.issue_params("demo", gid, &Spec::session(&pool.name, "sync_now")).as_object().unwrap().clone();
    row.insert("op".into(), json!("issue"));
    row.insert("board".into(), json!("demo"));
    pool.rig.node.lock().unwrap().host("demo").unwrap().board.append_person(Kind::Grant, &pool.name, Value::Object(row)).unwrap();
}

#[test]
fn a_grant_entry_older_than_the_set_aside_counts_for_nothing_at_this_start_or_any_later_one() {
    let pool = kit::pool::found();
    let gid = "g-00000000000000e1";
    waiting_row(&pool, gid);
    assert_ne!(pool.state(gid).0, "live", "the pool did not honour it");
    let dir = pool.pool_dir();
    let reopened = pool.restarted(|_| std::fs::write(dir.join("charter.json"), "{").unwrap());
    assert_eq!(reopened.state(gid).0, "absent", "{}", reopened.grants());
    let again = reopened.restarted(|_| {});
    assert_eq!(again.state(gid).0, "absent", "{}", again.grants());
    std::thread::sleep(std::time::Duration::from_millis(30));
    waiting_row(&again, "g-00000000000000e2");
    assert_eq!(again.state("g-00000000000000e2").0, "live", "what is written after it counts as on a device in no pool");
}
