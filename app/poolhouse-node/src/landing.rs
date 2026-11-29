//! Reviews of commits as board entries. A review names a commit, the branch it was written under and a
//! verdict, and the node stamps it with the reviewer's name and model. A review is advice; the push check asks
//! which reviews of the commit being pushed stand, and a runtime deployment of an unmerged commit asks for an accept.
//! Given a branch or a worktree, the node leaves out every session that ever held its claim, every session started by
//! one of those (through any number of subagents), and the caller itself.

use std::collections::BTreeMap;

use serde_json::{json, Map, Value};

use crate::error::{Error, Result};
use crate::fold::Entry;
use crate::grants::Scope;
use crate::node::Node;
use crate::row::{is_line, Kind};

pub const METHODS: [&str; 3] = ["land_review", "land_accepts", "device_trust"];
/// The grant a session needs, besides having no parent, to name another device whose entries count.
pub const TRUST: &str = "device_trust";
pub const REVIEW_KEYS: [&str; 5] = ["ev", "branch", "sha", "verdict", "standing"];

pub fn params_for(method: &str) -> Option<&'static [&'static str]> {
    Some(match method {
        "land_review" => &["branch", "sha", "verdict"],
        "land_accepts" => &["branch", "sha", "worktree"],
        "device_trust" => &["device", "trusted"],
        _ => return None,
    })
}

fn bad<T>(why: &str) -> Result<T> {
    Err(Error::Invalid(why.into()))
}

fn word(map: &Map<String, Value>, key: &str, most: usize) -> Result<String> {
    match map.get(key) {
        None => Ok(String::new()),
        Some(Value::String(s)) if s.len() <= most && is_line(s) => Ok(s.trim().to_string()),
        _ => bad(&format!("{key} is one line of at most {most} characters")),
    }
}

fn plain_branch(name: &str) -> bool {
    let first = name.bytes().next().is_some_and(|b| b.is_ascii_alphanumeric());
    first && name.len() <= 128 && name.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'/' | b'-')) && !matches!(name, "main" | "master")
}

fn full_sha(sha: &str) -> bool {
    sha.len() == 40 && sha.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Check the fields of one landing entry, with the rules a peer applies to a row it receives.
pub fn check(map: &Map<String, Value>) -> Result<()> {
    let ev = word(map, "ev", 16)?;
    if ev != "review" || map.keys().any(|k| !REVIEW_KEYS.contains(&k.as_str())) {
        return bad("a landing entry is a review of a branch, a commit and a verdict");
    }
    if !plain_branch(&word(map, "branch", 128)?) {
        return bad("a review names a plain branch, never main");
    }
    if !full_sha(&word(map, "sha", 64)?) || !matches!(word(map, "verdict", 8)?.as_str(), "accept" | "reject") {
        return bad("a review names the full commit and a verdict, accept or reject");
    }
    match map.get("standing") {
        None => Ok(()),
        Some(Value::Object(st)) if st.len() <= 4 && standing_fits(st) => Ok(()),
        _ => bad("a stamped standing is the sender's name, model and model state"),
    }
}

/// Whether a stamped standing holds only short lines.
fn standing_fits(st: &Map<String, Value>) -> bool {
    st.iter().all(|(k, v)| matches!(k.as_str(), "name" | "model" | "model_state" | "relationship_epoch") && v.as_str().is_some_and(|t| t.len() <= 256 && is_line(t)))
}

fn field(e: &Entry, key: &str) -> String {
    e.fields.get(key).and_then(Value::as_str).unwrap_or("").to_string()
}

fn text<'a>(p: &'a Map<String, Value>, key: &str) -> &'a str {
    p.get(key).and_then(Value::as_str).unwrap_or("")
}

/// What the node knows of ``name`` now, stamped on the entry it writes: the name, the model and how far it is believed.
fn stamp(node: &mut Node, board: &str, name: &str) -> Result<Value> {
    let ident = node.host(board)?.names.get(name).ok_or_else(|| Error::Denied("no such session".into()))?;
    Ok(json!({"name": name, "model": ident.model, "model_state": ident.model_state, "relationship_epoch": ident.relationship_epoch}))
}

fn write(node: &mut Node, board: &str, actor: &str, body: Value) -> Result<Value> {
    crate::fold::check_local(Kind::Landing, actor, &body, "")?;
    let row = node.host(board)?.board.append(Kind::Landing, actor, body, "")?;
    Ok(json!({"seq": row.seq, "id": row.id()}))
}

fn audit(node: &mut Node, board: &str, actor: &str, event: &str, subject: &str, detail: &str) -> Result<()> {
    let clip = |s: &str| s.chars().filter(|c| !c.is_control()).take(300).collect::<String>();
    node.host(board)?.board.append(Kind::Audit, actor, json!({"event": event, "subject": clip(subject), "detail": clip(detail)}), "")?;
    Ok(())
}

/// The session of this board behind ``token``, live; a retired or linked-in session does not use the reviews.
fn member(node: &mut Node, token: &str, board: &str) -> Result<String> {
    let access = node.access(token, board, true)?;
    let retired = node.host(board)?.names.get(&access.actor).is_none_or(|i| i.retired);
    if access.holder.board != board || retired {
        return Err(Error::Denied("only a live session of this board uses its reviews".into()));
    }
    Ok(access.actor)
}

/// Every session of this device that ever acquired the claim on ``branch`` (from the board's lease entries) or on the worktree
/// ``worktree`` (from this device's record of worktree claims, which write no entry).
fn creators(node: &mut Node, board: &str, branch: &str, worktree: &str) -> Result<Vec<String>> {
    let mut keys = Vec::new();
    if !branch.is_empty() {
        keys.push(format!("claim:branch:{board}/{branch}"));
    }
    if !worktree.is_empty() {
        keys.push(format!("claim:worktree:{worktree}"));
    }
    let mut who = crate::lease::merge::ever_held(&node.view(board)?, &keys);
    if !worktree.is_empty() {
        who.extend(node.leases.holders.of(board, worktree));
    }
    who.sort();
    who.dedup();
    Ok(who)
}

/// Whether ``name`` is one of ``creators`` or was started by one, through any number of subagents.
fn on_creator_side(node: &mut Node, board: &str, creators: &[String], name: &str) -> Result<bool> {
    Ok(node.host(board)?.names.line_of(name).iter().any(|up| creators.contains(up)))
}

fn review(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    if node.host(board)?.names.get(&actor).is_none_or(|i| i.relationship_unknown) {
        return Err(Error::Denied("independent review requires an established session relationship".into()));
    }
    let (branch, sha, verdict) = (text(p, "branch"), text(p, "sha"), text(p, "verdict"));
    let body = json!({"ev": "review", "branch": branch, "sha": sha, "verdict": verdict, "standing": stamp(node, board, &actor)?});
    let creators = creators(node, board, branch, "")?;
    if on_creator_side(node, board, &creators, &actor)? {
        return Err(Error::Denied("a session that held the claim on a branch, or one started by it, does not review it".into()));
    }
    write(node, board, &actor, body)?;
    audit(node, board, &actor, "land.review", &format!("{branch}@{sha}"), verdict)?;
    Ok(json!({"branch": branch, "sha": sha, "verdict": verdict}))
}

/// The reviews of ``sha`` written on this device under any branch name that stand for the caller: the last of each reviewer, left
/// out when the reviewer is the caller or, given ``branch`` or ``worktree``, ever held the claim on it or was started by a session
/// that did. The creators of record of ``branch`` and ``worktree`` come back with them.
fn accepts(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let caller = member(node, token, board)?;
    let (branch, sha, worktree) = (text(p, "branch"), text(p, "sha"), text(p, "worktree"));
    if (!branch.is_empty() && !plain_branch(branch)) || !full_sha(sha) || worktree.len() > 1024 || !is_line(worktree) {
        return bad("accepts names the full commit, and optionally a plain branch and one line for the worktree");
    }
    let own = node.host(board)?.board.origin().to_string();
    let creators = creators(node, board, branch, worktree)?;
    let entries = node.view(board)?;
    let mut last: BTreeMap<String, &Entry> = BTreeMap::new();
    for e in entries.iter().filter(|e| e.kind == Kind::Landing && e.origin == own && field(e, "ev") == "review") {
        if field(e, "sha") == sha {
            last.insert(e.sender.clone(), e);
        }
    }
    let mut barred = Vec::new();
    for (by, entry) in &last {
        let stamped = entry.fields.get("standing").and_then(|s| s.get("relationship_epoch")).and_then(Value::as_str);
        if on_creator_side(node, board, &creators, by)? || node.host(board)?.names.get(by)
            .is_none_or(|i| i.relationship_unknown || matches!(i.retired_reason.as_str(), "revoked" | "forged")
                || stamped != Some(i.relationship_epoch.as_str())) {
            barred.push(by.clone());
        }
    }
    let reviews: Vec<Value> = last.into_iter()
        .filter(|(by, _)| *by != caller && !barred.contains(by))
        .map(|(by, e)| json!({"by": by, "branch": field(e, "branch"), "verdict": field(e, "verdict"), "ts_ms": e.hlc.0, "standing": e.fields.get("standing").cloned().unwrap_or(Value::Null)}))
        .collect();
    Ok(json!({"sha": sha, "branch": branch, "reviews": reviews, "creators": creators}))
}

/// Name a device whose entries this device counts, or stop counting them: a session with no parent
/// that holds the grant ``device_trust``, recorded on the board.
fn trust(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let holder = node.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("the token is not known".into()))?;
    let top = node.host(board)?.names.get(&actor).is_some_and(|i| i.parent.is_empty() && !i.relationship_unknown);
    let message = "only a session with no parent that holds the grant device_trust names the devices whose entries count";
    let fingerprint = text(p, "device");
    if !top || !crate::grants::holds(node, &holder, TRUST, &Scope::on(fingerprint))? {
        return Err(crate::grants::refused_for(node, token, TRUST, fingerprint, message));
    }
    let on = p.get("trusted").and_then(Value::as_bool).ok_or_else(|| Error::Invalid("trusted is true or false".into()))?;
    let device = node.members.get(fingerprint).cloned();
    if on && !device.as_ref().is_some_and(|d| d.status == crate::membership::Status::Active) {
        return Err(Error::Invalid("only an active member of this pool is trusted".into()));
    }
    if fingerprint == node.cert.fingerprint() {
        return Err(Error::Invalid("this device's own entries always count".into()));
    }
    if !crate::grants::check(node, &holder, TRUST, &Scope::on(fingerprint))? {
        return Err(crate::grants::refused_for(node, token, TRUST, fingerprint, message));
    }
    let pool = node.members.id.clone();
    let changed = node.device_trust.set(&pool, fingerprint, on)?;
    let name = device.map(|d| d.name).unwrap_or_default();
    audit(node, board, &actor, if on { "device.trust" } else { "device.untrust" }, fingerprint, &name)?;
    Ok(json!({"device": fingerprint, "trusted": on, "changed": changed}))
}

pub fn call(node: &mut Node, method: &str, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    match method {
        "land_review" => review(node, board, token, p),
        "land_accepts" => accepts(node, board, token, p),
        _ => trust(node, board, token, p),
    }
}
