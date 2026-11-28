//! Test shards on the node: run a tree's tests on another device of the pool.
//!
//! A shard rides the node because the node already knows who is in the pool: peer ops reach a
//! device only over TLS 1.3 pinned to the certificate the pool record holds for it, and a revoked
//! device is refused at its next request. A device takes tests from the members a person vouched
//! for (`Pool::vouched`: joined a secure pool with a code, a tap or by founding it, never as `open`),
//! unless the person at it chose `gated` (asks first, one device at a time) or `off`
//! (`shard_consent`, written to the pool board), and the receiver builds the one command it runs.
//! See docs/test-farm.md.
//!
//! | piece | does |
//! |---|---|
//! | `consent` | `<state>/shards.json`: the mode (`on` by default, `gated`, `off`), who a person allowed or refused, the Python 3.13 and the checkout that run shards |
//! | `spec` | every check on a request before anything is stored or run |
//! | `host` | the five peer ops, the lease for CPU slots, the run and its kill |
//! | `proc` | the executor's process group: start, ask to stop, kill |
//! | `runtime` | this device's platform, the Python check, the result file |

pub mod consent;
pub mod host;
pub mod proc;
pub mod runtime;
pub mod spec;
#[allow(dead_code)] // Owned envelope dependency; host launch/settlement integration is a separate reviewed batch.
mod worker;

use serde_json::{json, Map, Value};

use crate::error::{Error, Result};
use crate::node::Node;
use crate::poolapi::authorize;
use crate::poolops::wall_ms;

pub use host::Shards;

/// The peer ops a pool member may send.
pub const OPS: [&str; 5] = ["shard_caps", "shard_put", "shard_start", "shard_status", "shard_cancel"];

/// The list of fingerprints a `shard_consent` param holds (empty when absent).
fn fingerprints(p: &Map<String, Value>, key: &str) -> Result<Vec<String>> {
    let Some(v) = p.get(key) else { return Ok(Vec::new()) };
    let list: Vec<String> = serde_json::from_value(v.clone()).map_err(|_| Error::Invalid(format!("{key} is a list of device fingerprints")))?;
    if list.len() > 64 || list.iter().any(|f| !crate::cert::valid_fingerprint(f)) {
        return Err(Error::Invalid(format!("{key} is up to 64 device fingerprints, 64 hex digits each")));
    }
    Ok(list)
}

/// `shard_consent`: show the state; with `mode` (`on`, `gated` or `off`), `python`, `repo`, `allow` or `deny`, change it and write it to the pool board.
/// What it shows is the mode, the interpreter and checkout in force, the accept list (`allowed`), the refused (`denied`), and `accepts`: the
/// members whose tests this device takes now.
pub fn consent_call(node: &mut Node, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let mut saved = consent::load(&node.dir)?;
    let (allow, deny) = (fingerprints(p, "allow")?, fingerprints(p, "deny")?);
    let named = |k: &str| p.get(k).map(|v| v.as_str().map(String::from).ok_or_else(|| Error::Invalid(format!("{k} is text")))).transpose();
    let (python, repo) = (named("python")?, named("repo")?);
    let mode = p.get("mode").map(|m| m.as_str().ok_or_else(|| Error::Invalid("mode is on, gated or off".into())).and_then(consent::Mode::parse)).transpose()?;
    let places_named = python.is_some() || repo.is_some();
    let changes = mode.is_some() || places_named || !allow.is_empty() || !deny.is_empty();
    let by = if changes {
        let who = authorize(node, token, "shard_consent", "*")?;
        format!("{}/{}", who.board, who.name)
    } else {
        String::new()
    };
    if places_named {
        let placed = saved.clone().placed(&node.shard_places);
        let (use_python, use_repo) = (python.clone().unwrap_or(placed.python), repo.clone().unwrap_or(placed.repo));
        consent::check_places(&use_python, &use_repo)?;
        runtime::python_version(&use_python)?;
        if let Some(own) = python {
            saved.python = own;
        }
        if let Some(own) = repo {
            saved.repo = own;
        }
    }
    for fp in &allow {
        if *fp == node.cert.fingerprint() || !node.members.is_active(fp) {
            return Err(Error::Invalid("only another active member of this pool is allowed".into()));
        }
    }
    if changes {
        saved.mode = mode.unwrap_or(saved.mode);
        saved.allowed.retain(|a| !deny.contains(a));
        saved.denied.retain(|d| !allow.contains(d));
        for fp in &allow {
            if !saved.allowed.contains(fp) {
                saved.allowed.push(fp.clone());
            }
        }
        for fp in &deny {
            if node.members.get(fp).is_some() && !saved.denied.contains(fp) {
                saved.denied.push(fp.clone());
            }
        }
        (saved.by, saved.at_ms) = (by.clone(), wall_ms());
        consent::save(&node.dir, &saved)?;
        if mode.is_some() || places_named {
            let placed = saved.clone().placed(&node.shard_places);
            node.record_event("shard_consent", saved.mode.word(), &format!("by {by}; python {}; repo {}", placed.python, placed.repo))?;
        }
        for (word, list) in [("allowed", &allow), ("denied", &deny)] {
            for fp in list {
                let name = node.members.get(fp).map(|d| d.name.clone()).unwrap_or_default();
                node.record_event("shard_allow", fp, &format!("{by} {word} {name}"))?;
            }
        }
    }
    let me = node.cert.fingerprint();
    let mut accepts = Vec::new();
    for device in node.members.active() {
        if device.fingerprint != me && saved.takes_from(node, &device.fingerprint) {
            accepts.push(device.fingerprint);
        }
    }
    let placed = saved.clone().placed(&node.shard_places);
    Ok(json!({"mode": saved.mode.word(), "python": placed.python, "repo": placed.repo, "allowed": saved.allowed, "denied": saved.denied,
              "accepts": accepts, "by": saved.by, "at_ms": saved.at_ms}))
}
