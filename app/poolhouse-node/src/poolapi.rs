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

/// The session behind ``token``: what a change to the pool or to what it holds is made by.
pub fn session(node: &Node, token: &str) -> Result<Holder> {
    let holder = node.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
    crate::grants::require_lineage(node, &holder)?;
    Ok(holder)
}

/// `session` for a request the process ``peer`` made, outside the dispatch of the API (the methods that run without the node lock held).
pub fn session_from(node: &mut Node, token: &str, peer: &Peer) -> Result<Holder> {
    node.asking = Asking::of(token, peer);
    let held = session(node, token);
    node.asking = Asking::default();
    held
}

/// The live main session behind ``token``: what lets a device in or takes this one out of its pool is asked of a main session, and a subagent or task
/// worker that registered with its parent's token is told to ask the session that started it. "Main" is a claim (a registration with no parent token, which any
/// process of the account can make: `presence::main_session`), so this keeps a helper that registered honestly from doing what a main session does and
/// does not stop one that registers fresh; what only a person does is `person_only`.
pub fn main_session(node: &mut Node, token: &str, peer: Option<&Peer>) -> Result<Holder> {
    let holder = match peer {
        Some(peer) => session_from(node, token, peer)?,
        None => session(node, token)?,
    };
    if node.host(&holder.board)?.names.get(&holder.name).is_none_or(|identity| identity.retired) {
        return Err(Error::Denied("a live session is needed".into()));
    }
    if !crate::presence::main_session(node, &holder) {
        return Err(Error::say("denied", "Only a main session does this without the person; a subagent or task worker asks the session that started it.", "none", "stop"));
    }
    Ok(holder)
}

/// The person's own session behind ``token``, for what only a person does: ending another device's place in the pool, changing who governs it, widening which
/// devices count and changing which devices get this computer's boards. Any other session is refused at once, with the reason, and the refusal is
/// audited with who asked. Nothing is asked of the person: their own session does it with no grant and no approval step.
pub fn person_only(node: &mut Node, token: &str, action: &str, why: &str) -> Result<Holder> {
    let holder = session(node, token)?;
    if !crate::presence::person_session(node, &holder) {
        node.record_event("person_only_refused", action, &format!("{}/{} asked: {why}", holder.board, holder.name))?;
        return Err(Error::say("denied", &format!("Only the person's own session does this, because {why}; an agent asks the person to run it in a terminal of their own."), "none", "stop"));
    }
    Ok(holder)
}

/// `board/name` of the session behind ``token``, if it is one of this device's.
pub fn label(node: &Node, token: &str) -> Option<String> {
    node.tokens.resolve(token).map(|h| format!("{}/{}", h.board, h.name))
}

/// A live local session on a founding device or an invited pool member: what a draft of a pool's founding or change is made by. A device
/// that `open` admitted is no member to draft for.
fn draft_session(node: &mut Node, token: &str) -> Result<Holder> {
    let holder = session(node, token)?;
    if node.host(&holder.board)?.names.get(&holder.name).is_none_or(|identity| identity.retired) {
        return Err(Error::Denied("a live session is needed".into()));
    }
    crate::grants::require_lineage(node, &holder)?;
    if !node.members.id.is_empty() && node.members.get(&node.cert.fingerprint()).is_none_or(|member| member.status != crate::membership::Status::Active || member.by == "open") {
        return Err(Error::Denied("an invited pool member is needed".into()));
    }
    Ok(holder)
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
            let who = person_only(node, token, method, "it ends another device's place in the pool")?;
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
            draft_session(node, token)?;
            // Which founding this call is: a node that holds a signer (a test rig; installed nodes hold none) founds the pool with that signer's admin keys. A node
            // with no signer founds the pool as the device itself (`pool_create_device`: this device is the admission signer, nobody's key is made).
            if node.signer.is_some() {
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
            main_session(node, token, None)?;
            node.pool_leave()
        }
        "pool_found" => {
            let holder = session(node, token)?;
            let by = format!("{}/{}", holder.board, holder.name);
            let act = crate::gov::ops::founding_act(p.get("act"), p.get("charter"))?;
            let (_, anchor) = crate::gov::ops::founding_name(&act)?;
            let now = node.now_ms();
            // A key the node made for this very charter is enrolled when the pool is founded and not before.
            let yes = node.firsts.founding_yes(&by, &anchor, now);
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
            person_only(node, token, method, "it changes who governs the pool")?;
            node.pool_propose(kind, p.get("body").cloned().unwrap_or(Value::Null))
        }
        "pool_cosign" => {
            person_only(node, token, method, "it changes who governs the pool")?;
            node.pool_cosign(text(p, "act")?)
        }
        "pool_submit" => {
            node.pool_submit(p.get("act").unwrap_or(&Value::Null))
        }
        "shard_consent" => crate::shard::consent_call(node, token, p),
        _ => Err(Error::Invalid("this node's network is not running".into())),
    }
}
