//! Knowing that what answers on the port is our daemon, and not whatever got there first.
//!
//! The daemon keeps a secret beside its settings, readable by its user alone. It answers a
//! fresh challenge with an HMAC-SHA256 of it. This app reads the same file, so it can check
//! the answer; a process that cannot read the file cannot give one.

use std::fs;
use std::io::{Read, Write};
use std::net::{Shutdown, TcpStream};
use std::path::Path;
use std::time::Duration;

use sha2::{Digest, Sha256};

pub const SECRET_FILE: &str = "app-identity";
pub const HEADER: &str = "X-Poolhouse-Challenge";
const BLOCK: usize = 64;
const SECRET_BYTES: usize = 32;
const CHALLENGE_BYTES: usize = 16;
const CONNECT_TIMEOUT: Duration = Duration::from_millis(500);
/// How long a daemon that accepted the connection has to answer. On macOS, and on a phone, the first `/health` after a
/// start reads the device, and on a loaded Mac has taken 17 s; giving up sooner starts a second daemon on a port that is already taken.
#[cfg(any(target_os = "macos", target_os = "android"))]
const ANSWER_TIMEOUT: Duration = Duration::from_secs(30);
#[cfg(not(any(target_os = "macos", target_os = "android")))]
const ANSWER_TIMEOUT: Duration = CONNECT_TIMEOUT;
const HEALTH_BYTES: u64 = 1024 * 1024;

/// A fresh unpredictable challenge, as lowercase hex.
pub fn challenge() -> Option<String> {
    let mut bytes = [0u8; CHALLENGE_BYTES];
    getrandom::fill(&mut bytes).ok()?;
    Some(hex(&bytes))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn unhex(text: &str) -> Option<Vec<u8>> {
    if text.len() % 2 != 0 || !text.is_ascii() {
        return None;
    }
    (0..text.len())
        .step_by(2)
        .map(|at| u8::from_str_radix(&text[at..at + 2], 16).ok())
        .collect()
}

/// The root's secret, if it is a plain file only its owner can read.
pub fn secret(root: &Path) -> Option<Vec<u8>> {
    let path = root.join(SECRET_FILE);
    let meta = fs::symlink_metadata(&path).ok()?;
    if !meta.is_file() || meta.len() > 256 {
        return None;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if meta.permissions().mode() & 0o077 != 0 {
            return None;
        }
    }
    let mut text = String::new();
    fs::File::open(&path).ok()?.take(256).read_to_string(&mut text).ok()?;
    let bytes = unhex(text.trim())?;
    (bytes.len() == SECRET_BYTES).then_some(bytes)
}

/// HMAC-SHA256 (RFC 2104).
pub fn hmac_sha256(key: &[u8], message: &[u8]) -> [u8; 32] {
    let mut block = [0u8; BLOCK];
    if key.len() > BLOCK {
        block[..32].copy_from_slice(&Sha256::digest(key));
    } else {
        block[..key.len()].copy_from_slice(key);
    }
    let inner: Vec<u8> = block.iter().map(|byte| byte ^ 0x36).collect();
    let outer: Vec<u8> = block.iter().map(|byte| byte ^ 0x5c).collect();
    let mut first = Sha256::new();
    first.update(&inner);
    first.update(message);
    let mut second = Sha256::new();
    second.update(&outer);
    second.update(first.finalize());
    second.finalize().into()
}

/// The proof the daemon owes for this challenge under this secret, as lowercase hex.
pub fn expected(secret: &[u8], challenge: &str) -> String {
    hex(&hmac_sha256(secret, challenge.as_bytes()))
}

/// Whether two proofs are equal, without stopping at the first byte that differs.
pub fn same(left: &str, right: &str) -> bool {
    left.len() == right.len()
        && left.bytes().zip(right.bytes()).fold(0u8, |seen, (a, b)| seen | (a ^ b)) == 0
}

/// Whether our daemon answers `/health` on this port: one that proves, from the secret kept
/// in `root`, that it is the daemon of this installation and not another process on the port.
pub fn healthy(port: u16, root: &Path) -> bool {
    let addr = format!("127.0.0.1:{port}").parse();
    let Ok(addr) = addr else { return false };
    let Some(challenge) = challenge() else {
        return false;
    };
    let Ok(mut sock) = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT) else {
        return false;
    };
    let _ = sock.set_read_timeout(Some(ANSWER_TIMEOUT));
    let request = format!(
        "GET /health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n{}: {challenge}\r\n\r\n",
        HEADER
    );
    if sock.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut response = Vec::new();
    let read = Read::by_ref(&mut sock).take(HEALTH_BYTES + 1).read_to_end(&mut response);
    let _ = sock.shutdown(Shutdown::Both);
    // the secret is read after the answer: the daemon makes it while handling the challenge
    let Some(secret) = secret(root) else {
        return false;
    };
    read.is_ok()
        && response.len() <= HEALTH_BYTES as usize
        && valid_health(&response, &expected(&secret, &challenge))
}

pub(crate) fn valid_health(response: &[u8], proof: &str) -> bool {
    let Some(split) = response.windows(4).position(|part| part == b"\r\n\r\n") else {
        return false;
    };
    let headers = String::from_utf8_lossy(&response[..split]);
    let status: Vec<_> = headers.lines().next().unwrap_or("").split_whitespace().collect();
    if status.len() < 2 || !matches!(status[0], "HTTP/1.0" | "HTTP/1.1") || status[1] != "200" {
        return false;
    }
    let Ok(body) = serde_json::from_slice::<serde_json::Value>(&response[split + 4..]) else {
        return false;
    };
    body["ok"].as_bool() == Some(true)
        && body["name"].as_str().is_some()
        && body["slots"].as_u64().is_some()
        && body["free"].as_u64().is_some()
        && body["busy"].as_bool().is_some()
        && body["proof"].as_str().is_some_and(|said| same(said, proof))
}

#[cfg(test)]
#[path = "identity_tests.rs"]
mod tests;
