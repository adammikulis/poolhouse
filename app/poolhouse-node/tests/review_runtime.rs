//! Plumbing fixtures only; no model or production runtime is used.
#[path = "../src/review_runtime.rs"]
mod review_runtime;
use sha2::{Digest, Sha256};
use std::{fs, path::PathBuf};

fn installed() -> (tempfile::TempDir, PathBuf, PathBuf) {
    let temp = tempfile::tempdir().unwrap();
    let commit = "a".repeat(40);
    let prefix = temp.path().join(commit.clone()).join("b".repeat(32));
    let node_dir = prefix.join("node");
    fs::create_dir_all(&node_dir).unwrap();
    let node = node_dir.join(if cfg!(windows) {
        "poolhouse-node.exe"
    } else {
        "poolhouse-node"
    });
    fs::write(&node, b"node fixture").unwrap();
    let sha = format!("{:x}", Sha256::digest(b"node fixture"));
    fs::write(
        node_dir.join("node.json"),
        serde_json::json!({"sha256": sha, "commit": commit}).to_string(),
    )
    .unwrap();
    fs::write(
        prefix.join("verified.json"),
        serde_json::json!({"node_sha256": sha, "commit": commit, "verified_at": 1}).to_string(),
    )
    .unwrap();
    fs::write(
        prefix.join("pyvenv.cfg"),
        "include-system-site-packages = false\n",
    )
    .unwrap();
    let python = prefix.join(if cfg!(windows) {
        "Scripts/python.exe"
    } else {
        "bin/python"
    });
    fs::create_dir_all(python.parent().unwrap()).unwrap();
    fs::write(&python, b"interpreter fixture").unwrap();
    let package = prefix.join(if cfg!(windows) {
        "Lib/site-packages/poolhouse"
    } else {
        "lib/python3.13/site-packages/poolhouse"
    });
    fs::create_dir_all(&package).unwrap();
    fs::write(package.join("__init__.py"), b"fixture").unwrap();
    (temp, node, python)
}

#[test]
fn accepts_only_matching_installed_interpreter() {
    let (_tmp, node, python) = installed();
    assert_eq!(review_runtime::matching(&node).unwrap(), python);
    fs::write(&node, b"different node").unwrap();
    assert!(review_runtime::matching(&node).is_err());
}

#[test]
fn rejects_rejected_or_mismatched_runtime() {
    let (_tmp, node, _) = installed();
    let prefix = node.parent().unwrap().parent().unwrap();
    fs::write(prefix.join("rejected"), "rejected").unwrap();
    assert!(review_runtime::matching(&node).is_err());
    fs::remove_file(prefix.join("rejected")).unwrap();
    fs::write(prefix.join("verified.json"), "{}").unwrap();
    assert!(review_runtime::matching(&node).is_err());
}

#[test]
fn rejects_system_site_packages() {
    let (_tmp, node, _) = installed();
    let prefix = node.parent().unwrap().parent().unwrap();
    fs::write(
        prefix.join("pyvenv.cfg"),
        "include-system-site-packages = true\n",
    )
    .unwrap();
    assert!(review_runtime::matching(&node).is_err());
}

#[test]
fn development_binary_is_not_an_installed_runtime() {
    assert!(review_runtime::for_current_node().is_err());
}

#[cfg(target_os = "macos")]
#[test]
fn signed_bundle_finds_the_runtime_of_its_source() {
    let (temp, node, python) = installed();
    let runtimes = temp
        .path()
        .join("runtimes")
        .join("darwin-arm64-cpython-313");
    fs::create_dir_all(&runtimes).unwrap();
    let family = node.parent().unwrap().parent().unwrap().parent().unwrap();
    let family_name = family.file_name().unwrap();
    fs::rename(family, runtimes.join(family_name)).unwrap();
    let python = runtimes
        .join(family_name)
        .join(python.strip_prefix(family).unwrap());
    let bundle = temp.path().join("apps/Poolhouse.app/Contents");
    fs::create_dir_all(bundle.join("MacOS")).unwrap();
    fs::create_dir_all(bundle.join("Resources")).unwrap();
    let source = serde_json::json!({"sha256": format!("{:x}", Sha256::digest(b"node fixture")), "runtime": python.parent().unwrap().parent().unwrap()});
    fs::write(bundle.join("Resources/source.json"), source.to_string()).unwrap();
    let executable = bundle.join("MacOS/poolhouse-node");
    fs::write(&executable, b"signed node fixture").unwrap();
    assert_eq!(review_runtime::bundled(&executable).unwrap(), python);
}
