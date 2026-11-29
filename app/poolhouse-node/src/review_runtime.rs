//! Locate the runtime paired with this node, without accepting an executable from a request.
//!
//! These checks validate the local installer records, not a signature: another writer with
//! access to the same account can replace runtime files or race their use after validation.
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};

fn invalid(message: &'static str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

fn record(path: &Path) -> io::Result<serde_json::Value> {
    let info = fs::symlink_metadata(path)?;
    if !info.is_file() || info.len() > 16_384 {
        return Err(invalid("invalid runtime record"));
    }
    let bytes = fs::read(path)?;
    serde_json::from_slice(&bytes).map_err(|_| invalid("invalid runtime record"))
}

fn hex(s: &str, n: usize) -> bool {
    s.len() == n
        && s.bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

pub(crate) fn paired(node: &Path) -> io::Result<PathBuf> {
    let expected_name = if cfg!(windows) {
        "poolhouse-node.exe"
    } else {
        "poolhouse-node"
    };
    if node.file_name().and_then(|s| s.to_str()) != Some(expected_name) {
        return Err(invalid("node is not an installed runtime binary"));
    }
    let directory = node
        .parent()
        .filter(|p| p.file_name().and_then(|s| s.to_str()) == Some("node"))
        .ok_or_else(|| invalid("node is not in a runtime"))?;
    let prefix = directory
        .parent()
        .ok_or_else(|| invalid("missing runtime prefix"))?;
    let prefix_name = prefix.file_name().and_then(|s| s.to_str()).unwrap_or("");
    let family = prefix
        .parent()
        .ok_or_else(|| invalid("missing runtime family"))?;
    let commit = family.file_name().and_then(|s| s.to_str()).unwrap_or("");
    if !hex(prefix_name, 32) || !hex(commit, 40) {
        return Err(invalid("invalid runtime prefix"));
    }
    // A symlink to a different tree must not make a caller-selected binary look installed.
    for path in [node, directory, prefix, family] {
        if fs::symlink_metadata(path)?.file_type().is_symlink() {
            return Err(invalid("runtime path is a symbolic link"));
        }
    }
    let node_record = record(&directory.join("node.json"))?;
    let marker = record(&prefix.join("verified.json"))?;
    let expected = node_record["sha256"]
        .as_str()
        .filter(|s| hex(s, 64))
        .ok_or_else(|| invalid("missing node checksum"))?;
    if node_record["commit"].as_str() != Some(commit)
        || marker["commit"].as_str() != Some(commit)
        || marker["node_sha256"].as_str() != Some(expected)
        || marker["verified_at"]
            .as_f64()
            .filter(|x| *x > 0.0)
            .is_none()
        || prefix.join("rejected").exists()
    {
        return Err(invalid("runtime records disagree"));
    }
    let mut file = File::open(node)?;
    let mut digest = Sha256::new();
    let mut buf = [0; 65536];
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        digest.update(&buf[..n]);
    }
    if format!("{:x}", digest.finalize()) != expected {
        return Err(invalid("node checksum does not match runtime"));
    }
    let config_path = prefix.join("pyvenv.cfg");
    let config_info = fs::symlink_metadata(&config_path)?;
    if !config_info.is_file() || config_info.len() > 16_384 {
        return Err(invalid("invalid runtime configuration"));
    }
    let config = fs::read_to_string(config_path)?;
    if config.len() > 16_384
        || config
            .lines()
            .filter_map(|line| line.split_once('='))
            .filter(|(key, _)| {
                key.trim()
                    .eq_ignore_ascii_case("include-system-site-packages")
            })
            .last()
            .map(|(_, value)| value.trim().eq_ignore_ascii_case("false"))
            != Some(true)
    {
        return Err(invalid("runtime environment is not isolated"));
    }
    let python = prefix.join(if cfg!(windows) {
        "Scripts/python.exe"
    } else {
        "bin/python"
    });
    if !python.is_file() {
        return Err(invalid("runtime interpreter is missing"));
    }
    Ok(python)
}

/// Return the interpreter installed beside this running node. The caller must launch it
/// with isolated Python mode and a clean environment, and must separately bind the result
/// to the owned reviewer run and exact review scope.
pub fn for_current_node() -> io::Result<PathBuf> {
    paired(&std::env::current_exe()?)
}
