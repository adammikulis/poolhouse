//! The local API for the pool: `pool_status`, `member_remove`, the governance calls, and the
//! network ones (`add_device`, `join_pool`, `sync_now`) which `net::Net` answers.
//!
//! Reading the pool needs no token (the socket is the owner's); changing it needs a registered
//! session that holds the grant (`grants::check`), which writes the use to the board.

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
        "owner_provision" => &["pool", "charter", "public", "proof", "sealed"],
        "owner_enrollment_draft" => &["person", "key_label"],
        "owner_enrollment_act" => &["entry"],
        "owner_claim_draft" => &["public", "person", "key_label"],
        "owner_claim_act" => &["entry"],
        "owner_claim" => &["act"],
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

/// `board/name` of the session behind ``token`` when the node turns its changes into cards for the computer's prompt: the person's own
/// session, which was registered with the secret the node keeps for the person, and a live main session where the prompt is the system's own
/// dialog (`presence::may_ask`).
pub fn asker_by(node: &mut Node, token: &str) -> Option<String> {
    let holder = node.tokens.resolve(token).cloned()?;
    crate::presence::may_ask(node, &holder).then(|| format!("{}/{}", holder.board, holder.name))
}

/// A live local session on a founding device or a vouched pool member.
fn draft_session(node: &mut Node, token: &str) -> Result<Holder> {
    let holder = node.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
    if node.host(&holder.board)?.names.get(&holder.name).is_none_or(|identity| identity.retired) {
        return Err(Error::Denied("a live session is needed".into()));
    }
    crate::grants::require_lineage(node, &holder)?;
    if !node.members.id.is_empty() && node.members.get(&node.cert.fingerprint()).is_none_or(|member| member.status != crate::membership::Status::Active || member.by == "open") {
        return Err(Error::Denied("an invited pool member is needed".into()));
    }
    Ok(holder)
}

/// The session behind ``token``, if it holds a grant for ``action`` on ``resource``; nothing is spent. For what can still fail
/// once it is allowed: `spend` the use after it was done.
pub fn require(node: &mut Node, token: &str, action: &str, resource: &str) -> Result<Holder> {
    let holder = node.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
    if !crate::grants::holds(node, &holder, action, &Scope::on(resource))? {
        return Err(crate::grants::refused_for(node, token, action, resource, &format!("this session does not hold the grant for {action}")));
    }
    Ok(holder)
}

/// Write the use of the grant ``holder`` holds for ``action`` on ``resource`` to its board.
pub fn spend(node: &mut Node, token: &str, holder: &Holder, action: &str, resource: &str) -> Result<()> {
    if !crate::grants::check(node, holder, action, &Scope::on(resource))? {
        return Err(crate::grants::refused_for(node, token, action, resource, &format!("this session does not hold the grant for {action}")));
    }
    Ok(())
}

/// The session behind ``token``, if it holds a grant for ``action`` on ``resource``; the use is written to its board.
pub fn authorize(node: &mut Node, token: &str, action: &str, resource: &str) -> Result<Holder> {
    let holder = require(node, token, action, resource)?;
    spend(node, token, &holder, action, resource)?;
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
            let who = authorize(node, token, method, fingerprint)?;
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
            let policy = if policy.is_empty() { Policy::Secure } else { Policy::parse(policy)? };
            let holder = draft_session(node, token)?;
            // Which founding this call is: a node that holds a signer (a test rig; installed nodes hold none) founds the pool with that signer's admin keys, under the
            // `pool_create` grant, whoever asks, so an agent there needs the grant and gets `NoGrant` without it. A node with no signer founds an agent's pool as the
            // device itself (`pool_create_device`: this device is the admission signer, nobody's key is made) and sends the person's session to the grant path, which
            // refuses it there: the person founds with `pool_draft_found` and `pool_found`. The test kit founds rig-signed pools through this method, hence the signer test.
            if node.signer.is_some() || crate::presence::person_session(node, &holder) {
                authorize(node, token, method, name)?;
                node.pool_create(name, policy, text(p, "project")?)
            } else {
                node.pool_create_device(name, policy, text(p, "project")?)
            }
        }
        "owner_provision" => node.owner_provision(token, text(p, "pool")?, text(p, "charter")?, text(p, "public")?, text(p, "proof")?, p.get("sealed").and_then(Value::as_bool).unwrap_or(false)),
        "owner_enrollment_draft" => {
            node.claim_person(token)?;
            node.owner_enrollment_draft(text(p, "person")?, text(p, "key_label")?)
        }
        "owner_enrollment_act" => {
            let holder = node.claim_person(token)?;
            node.owner_enrollment_act(Some(&format!("{}/{}", holder.board, holder.name)), p.get("entry").cloned().unwrap_or(Value::Null))
        }
        "owner_claim_draft" => node.owner_claim_draft(token, text(p, "public")?, text(p, "person")?, text(p, "key_label")?),
        "owner_claim_act" => node.owner_claim_act(token, p.get("entry").cloned().unwrap_or(Value::Null)),
        "owner_claim" => node.owner_claim(token, p.get("act").unwrap_or(&Value::Null)),
        "pool_leave" => {
            authorize(node, token, method, "*")?;
            node.pool_leave()
        }
        "pool_found" => {
            let act = crate::gov::ops::founding_act(p.get("act"), p.get("charter"))?;
            let (name, anchor) = crate::gov::ops::founding_name(&act)?;
            let holder = node.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
            let now = node.now_ms();
            // The person's yes at the computer's prompt for this very charter is the grant to found it, and the key the node made for it is enrolled when the pool
            // is founded and not before; otherwise the session needs the grant.
            let by = format!("{}/{}", holder.board, holder.name);
            let yes = node.firsts.founding_yes(&by, &anchor, now);
            if yes.is_none() {
                authorize(node, token, "pool_create", &name)?;
            }
            let made = node.pool_found_with(&act, yes.flatten().as_ref())?;
            node.firsts.founded(&by);
            Ok(made)
        }
        "pool_draft_found" => {
            let holder = draft_session(node, token)?;
            let keys = p.get("keys").unwrap_or(&Value::Null);
            if keys.as_array().is_some_and(|keys| keys.iter().any(|key| key["computer"] == true)) && !crate::presence::person_session(node, &holder) {
                return Err(Error::Denied("only the person's own session may create a person credential".into()));
            }
            let by = crate::presence::person_session(node, &holder).then(|| format!("{}/{}", holder.board, holder.name));
            node.pool_draft_found(by.as_deref(), text(p, "title")?, Policy::parse(text(p, "policy")?)?, text(p, "project")?, keys)
        }
        "pool_draft" => {
            let holder = draft_session(node, token)?;
            let by = crate::presence::person_session(node, &holder).then(|| format!("{}/{}", holder.board, holder.name));
            node.pool_draft(by.as_deref(), text(p, "kind")?, p.get("body").cloned().unwrap_or(Value::Null))
        }
        "op_draft" => {
            let holder = draft_session(node, token)?;
            let by = crate::presence::person_session(node, &holder).then(|| format!("{}/{}", holder.board, holder.name));
            node.op_draft(by.as_deref(), text(p, "op")?, p.get("args").unwrap_or(&Value::Null))
        }
        "pool_propose" => {
            let kind = text(p, "kind")?;
            authorize(node, token, "admin_manage", kind)?;
            node.pool_propose(kind, p.get("body").cloned().unwrap_or(Value::Null))
        }
        "pool_cosign" => {
            authorize(node, token, "admin_manage", "cosign")?;
            node.pool_cosign(text(p, "act")?)
        }
        "pool_submit" => {
            node.pool_submit(p.get("act").unwrap_or(&Value::Null))
        }
        "shard_consent" => crate::shard::consent_call(node, token, p),
        _ => Err(Error::Invalid("this node's network is not running".into())),
    }
}
