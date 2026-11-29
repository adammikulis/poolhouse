//! Test shards on the node: run a tree's tests on another device of the pool.
//!
//! A shard rides the node because the node already knows who is in the pool: peer ops reach a
//! device only over TLS 1.3 pinned to the certificate the pool record holds for it, and a revoked
//! device is refused at its next request. A device takes tests from, and sends them to, every member
//! a person vouched for (`Pool::vouched`: founded the pool or joined with a code, a tap, a delegate's
//! window or a handoff, never as `open`), with no grant and no approval, unless the person at it
//! turned it `off` (`shard_consent`, written to the pool board), and the receiver builds the one
//! command it runs. See docs/test-farm.md.
//!
//! | piece | does |
//! |---|---|
//! | `consent` | `<state>/shards.json`: on or off (`on` by default), the Python 3.13 and the checkout that run shards |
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
use crate::poolops::wall_ms;

pub use host::Shards;

/// The peer ops a pool member may send.
pub const OPS: [&str; 5] = ["shard_caps", "shard_put", "shard_start", "shard_status", "shard_cancel"];

/// `shard_consent`: show the state; with `mode` (`on` or `off`), `python` or `repo`, change it and write it to the pool board. Any registered session may
/// change it: a member takes tests with no grant, so turning a device off needs none either. What it shows is the mode, the interpreter and checkout in
/// force, and `accepts`: the members whose tests this device takes now.
pub fn consent_call(node: &mut Node, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let mut saved = consent::load(&node.dir)?;
    let named = |k: &str| p.get(k).map(|v| v.as_str().map(String::from).ok_or_else(|| Error::Invalid(format!("{k} is text")))).transpose();
    let (python, repo) = (named("python")?, named("repo")?);
    let mode = p.get("mode").map(|m| m.as_str().ok_or_else(|| Error::Invalid("mode is on or off".into())).and_then(consent::Mode::parse)).transpose()?;
    let places_named = python.is_some() || repo.is_some();
    if mode.is_some() || places_named {
        let who = node.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("a registered session is needed to change test shards".into()))?;
        let by = format!("{}/{}", who.board, who.name);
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
        saved.mode = mode.unwrap_or(saved.mode);
        (saved.by, saved.at_ms) = (by.clone(), wall_ms());
        consent::save(&node.dir, &saved)?;
        let placed = saved.clone().placed(&node.shard_places);
        node.record_event("shard_consent", saved.mode.word(), &format!("by {by}; python {}; repo {}", placed.python, placed.repo))?;
    }
    let mut accepts = Vec::new();
    for device in node.members.active() {
        if node.shard_places.boxed && saved.reaches(node, &device.fingerprint) && device.fingerprint != node.cert.fingerprint() {
            accepts.push(device.fingerprint);
        }
    }
    let placed = saved.clone().placed(&node.shard_places);
    Ok(json!({"mode": saved.mode.word(), "python": placed.python, "repo": placed.repo, "accepts": accepts, "by": saved.by, "at_ms": saved.at_ms}))
}
