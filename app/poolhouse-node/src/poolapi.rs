//! The local API for the pool: `pool_status`, `member_remove`, the governance calls, and the
//! network ones (`add_device`, `join_pool`, `sync_now`) which `net::Net` answers.
//!
//! Reading the pool needs no token (the socket is the owner's); changing it needs a registered
//! session of this device, and no more. Only the test-shard calls also ask for a grant.

use serde_json::{json, Map, Value};

use crate::cert::valid_fingerprint;
use crate::error::{Error, Result};
use crate::grants::Scope;
use crate::identity::Holder;
use crate::lineage::{Asking, Peer};
use crate::membership::Policy;
use crate::node::Node;

/// The methods that act on the network and so run without the node lock held.
pub const NETWORK: [&str; 5] = ["add_device", "join_pool", "sync_now", "shard_call", "service_authorize"];

/// The params each pool method accepts; None for any other method.
pub fn params(method: &str) -> Option<&'static [&'static str]> {
    Some(match method {
        "pool_status" | "sync_now" => &[],
        "service_members" => &[],
        "service_authorize" => &["fingerprint"],
        "service_draft" => &["cert", "endpoint"],
        "service_bind" => &["cert", "endpoint", "challenge", "proof"],
        "member_remove" => &["fingerprint"],
        "board_share" => &["device", "board", "shared", "ticket"],
        "pool_create" => &["title", "policy", "project"],
        "pool_leave" => &[],
        "pool_propose" => &["kind", "body"],
        "pool_cosign" => &["act"],
        "pool_submit" => &["act"],
        "pool_draft" => &["kind", "body"],
        "pool_found" => &["act", "charter"],
        "pool_draft_found" => &["title", "policy", "project", "keys"],
        "op_draft" => &["op", "args"],
        "add_device" => &["passphrase", "ttl_s", "presigned", "ticket", "window"],
        "join_pool" => &["host", "port", "passphrase", "fingerprint", "ticket"],
        "shard_call" => &["device", "op", "args"],
        "shard_consent" => &["enabled", "python", "repo", "allow", "deny"],
        _ => return None,
    })
}

pub fn handles(method: &str) -> bool {
    params(method).is_some()
}

/// The session behind ``token``: what a change to the pool or to what it holds is made by.
pub fn session(node: &Node, token: &str) -> Result<Holder> {
    node.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("a registered session is needed".into()))
}

/// `board/name` of the session behind ``token``, if it is one of this device's.
pub fn label(node: &Node, token: &str) -> Option<String> {
    node.tokens.resolve(token).map(|h| format!("{}/{}", h.board, h.name))
}

/// The session behind ``token``, if it holds a grant for ``action`` on ``resource``; the use is written to its board. The test-shard
/// calls alone ask this.
pub fn authorize(node: &mut Node, token: &str, action: &str, resource: &str) -> Result<Holder> {
    let holder = session(node, token)?;
    if !crate::grants::check(node, &holder, action, &Scope::on(resource))? {
        return Err(crate::grants::refused_for(node, token, action, resource, &format!("this session does not hold the grant for {action}")));
    }
    Ok(holder)
}

/// `authorize` for a request the process ``peer`` made, outside the dispatch of the API (the methods that run without the node lock held).
pub fn authorize_from(node: &mut Node, token: &str, peer: &Peer, action: &str, resource: &str) -> Result<Holder> {
    node.asking = Asking::of(token, peer);
    let held = authorize(node, token, action, resource);
    node.asking = Asking::default();
    held
}

fn text<'a>(p: &'a Map<String, Value>, key: &str) -> Result<&'a str> {
    match p.get(key) {
        Some(Value::String(s)) => Ok(s),
        None => Ok(""),
        _ => Err(Error::Invalid(format!("{key} is text"))),
    }
}

pub fn dispatch(node: &mut Node, method: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    match method {
        "service_members" => node.service_members(),
        "service_authorize" => node.service_authorize_local(text(p, "fingerprint")?),
        "service_draft" | "service_bind" => crate::services::call(node, method, token, p),
        "pool_status" => {
            node.gov_tick()?;
            let now = node.now_ms();
            node.firsts.settle(now);
            Ok(node.pool_status())
        }
        "member_remove" => {
            let fingerprint = text(p, "fingerprint")?;
            let who = session(node, token)?;
            if !valid_fingerprint(fingerprint) {
                return Err(Error::Invalid("a device is named by its fingerprint, 64 hex digits".into()));
            }
            if fingerprint == node.cert.fingerprint() {
                return Err(Error::Denied("a device does not revoke itself; leave by removing its state".into()));
            }
            let device = node.remove_device(fingerprint)?;
            if crate::shard::consent::forget(&node.dir, fingerprint)? {
                node.record_event("shard_allow", fingerprint, &format!("removed: put out of the pool by {}/{}", who.board, who.name))?;
            }
            Ok(json!({"fingerprint": device.fingerprint, "status": device.status}))
        }
        "board_share" => crate::sharing::call(node, token, p),
        "pool_create" => {
            let (name, policy) = (text(p, "title")?, text(p, "policy")?);
            session(node, token)?;
            node.pool_create(name, if policy.is_empty() { Policy::Secure } else { Policy::parse(policy)? }, text(p, "project")?)
        }
        "pool_leave" => {
            session(node, token)?;
            node.pool_leave()
        }
        "pool_found" => {
            let act = crate::gov::ops::founding_act(p.get("act"), p.get("charter"))?;
            let (_, anchor) = crate::gov::ops::founding_name(&act)?;
            let by = label(node, token).ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
            let now = node.now_ms();
            // A key the node made for this very charter is enrolled when the pool is founded and not before.
            let yes = node.firsts.founding_yes(&by, &anchor, now);
            let made = node.pool_found_with(&act, yes.flatten().as_ref())?;
            node.firsts.founded(&by);
            Ok(made)
        }
        "pool_draft_found" => {
            let by = label(node, token);
            node.pool_draft_found(by.as_deref(), text(p, "title")?, Policy::parse(text(p, "policy")?)?, text(p, "project")?, p.get("keys").unwrap_or(&Value::Null))
        }
        "pool_draft" => {
            let by = label(node, token);
            node.pool_draft(by.as_deref(), text(p, "kind")?, p.get("body").cloned().unwrap_or(Value::Null))
        }
        "op_draft" => {
            let by = label(node, token).ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
            node.op_draft(&by, text(p, "op")?, p.get("args").unwrap_or(&Value::Null))
        }
        "pool_propose" => {
            let kind = text(p, "kind")?;
            session(node, token)?;
            node.pool_propose(kind, p.get("body").cloned().unwrap_or(Value::Null))
        }
        "pool_cosign" => {
            session(node, token)?;
            node.pool_cosign(text(p, "act")?)
        }
        "pool_submit" => {
            node.pool_submit(p.get("act").unwrap_or(&Value::Null))
        }
        "shard_consent" => crate::shard::consent_call(node, token, p),
        _ => Err(Error::Invalid("this node's network is not running".into())),
    }
}
