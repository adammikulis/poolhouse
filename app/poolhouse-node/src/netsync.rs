//! Board sync over the peer connection: the client side of `peer`'s `pull`, `vector` and
//! `push`, built from the same `sync` logic the in-process exchange uses, so a row crossing the
//! wire meets the same checks (chain, hashes, heads, pinned key, size, quotas).
//!
//! A relay's copy never marks an origin damaged: the server and the client both store rows
//! through `sync::take`, which marks an origin damaged only when the sender is the device that
//! owns it.

use std::collections::BTreeMap;
use std::sync::Mutex;
use crate::node::update_activity::{Source, EffectFlow, AdmittedEffect};
use crate::net::{NodeWriteGuard, tracked_node, activity_error};

use serde_json::{json, Value};

use crate::board::Tip;
use crate::error::{Error, Result};
use crate::node::{Hosted, Node};
use crate::peer::PeerClient;
use crate::row::Row;
use crate::sync::{rows_since, seqs, take_from, Report, DIFFERENT_LOG, MAX_ROUNDS};

fn locked(node: &Mutex<Node>) -> Result<NodeWriteGuard<'_>> {
    tracked_node(node, Source::Sync)
}

fn removed() -> Error {
    Error::Denied("that device was put out of the pool; nothing more is exchanged with it".into())
}

/// The node's lock, taken only while the device ``peer`` is still an active member: once this device has recorded a removal, nothing more
/// is sent to or taken from the removed device, on a connection opened before it or from a reply that arrives after it.
fn locked_for<'a>(node: &'a Mutex<Node>, peer: &str) -> Result<NodeWriteGuard<'a>> {
    let n = locked(node)?;
    if !n.members.is_active(peer) {
        return Err(removed());
    }
    Ok(n)
}

/// The board ``id``, under the node's lock and only while this device shares it with ``peer``: the client sends and takes no more than
/// this device would serve.
fn with_board<T>(node: &Mutex<Node>, peer: &str, id: &str, f: impl FnOnce(&mut Hosted) -> Result<T>) -> Result<T> {
    let mut n = locked_for(node, peer)?;
    if !n.shares(id, peer) {
        return Err(Error::Denied("this device does not share that board with that device".into()));
    }
    let h = n.boards.get_mut(id).ok_or_else(|| Error::Denied("this device does not hold that board".into()))?;
    f(h)
}

fn tips(v: &Value, key: &str) -> Result<BTreeMap<String, Tip>> {
    serde_json::from_value(v.get(key).cloned().unwrap_or(json!({}))).map_err(|_| Error::Invalid(format!("{key} maps origins to tips")))
}

/// Swap the builds members report with the peer. The peer's pool record is not asked for: who is in the pool does not change by
/// what a member says.
pub fn sync_members(node: &Mutex<Node>, c: &mut PeerClient) -> Result<()> {
    let registry=locked(node)?.activity.clone();
    let effect=registry.admit_effect(Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
    sync_members_admitted(node,c,&effect)
}
pub(crate) fn sync_members_admitted(node: &Mutex<Node>, c: &mut PeerClient, effect: &AdmittedEffect) -> Result<()> {
    let registry=locked(node)?.activity.clone();
    let _child=registry.continue_effect(effect,Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
    let ask = {
        let n = locked_for(node, &c.fingerprint)?;
        json!({"op": "members", "pool": n.members.id, "builds": n.builds_known(), "service": n.own_service_binding()})
    };
    let reply = c.call(&ask)?;
    take_members(node, &c.fingerprint, &reply)
}

/// Take the builds in the reply of the member ``from``, if it is still a member.
pub fn take_members(node: &Mutex<Node>, from: &str, reply: &Value) -> Result<()> {
    let mut n = locked_for(node, from)?;
    if let Some(builds) = reply.get("builds") {
        n.take_builds(from, builds);
    }
    n.take_service_binding(from, reply.get("service").unwrap_or(&Value::Null))?;
    Ok(())
}

/// The boards the peer holds and gives this device. ``mine`` are those this device gives the peer, so that the peer knows what the two have
/// in common even when that is nothing.
pub fn peer_boards(c: &mut PeerClient, mine: &[String]) -> Result<Vec<String>> {
    let reply = c.call(&json!({"op": "boards", "mine": mine}))?;
    serde_json::from_value(reply["boards"].clone()).map_err(|_| Error::Invalid("boards is a list".into()))
}

/// Make this device's copy of board ``id`` and the peer's hold the same rows.
pub fn sync_board(node: &Mutex<Node>, c: &mut PeerClient, id: &str) -> Result<Report> {
    let registry=locked(node)?.activity.clone();
    let effect=registry.admit_effect(Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
    sync_board_admitted(node,c, id,&effect)
}
pub(crate) fn sync_board_admitted(node: &Mutex<Node>, c: &mut PeerClient, id: &str, effect: &AdmittedEffect) -> Result<Report> {
    let registry=locked(node)?.activity.clone();
    let _child=registry.continue_effect(effect,Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
    let mut report = Report::default();
    for _ in 0..MAX_ROUNDS {
        // a guest posts nothing: nothing is taken from one, and a guest offers nothing
        let (take, give) = {
            let n = locked_for(node, &c.fingerprint)?;
            (!n.members.is_guest(&c.fingerprint), !n.members.is_guest(&n.cert.fingerprint()))
        };
        let (origin, vector) = with_board(node, &c.fingerprint, id, |h| {
            h.board.seal()?;
            Ok((h.board.origin().to_string(), h.board.vector()))
        })?;
        let pulled = if !take { 0 } else {
        let reply = c.call(&json!({"op": "pull", "board": id, "origin": origin, "vector": vector}))?;
        with_board(node, &c.fingerprint, id, |h| {
            let remote = reply["origin"].as_str().unwrap_or("");
            if !crate::row::valid_origin(remote) || !h.board.peer_agrees(&c.board_fingerprint, remote) {
                return Err(Error::Denied(DIFFERENT_LOG.into()));
            }
            h.board.acknowledge(&c.board_fingerprint, &tips(&reply, "trusted_vector")?)?;
            let logs: BTreeMap<String, Vec<Row>> = serde_json::from_value(reply["logs"].clone()).map_err(|_| Error::Invalid("logs map origins to rows".into()))?;
            take_from(&mut h.board, &logs, &c.board_fingerprint, remote, &mut report)
        })?
        };
        report.pulled += pulled;
        let pushed = if give { push_once(node, c, id, &origin, &mut report)? } else { 0 };
        if pulled == 0 && pushed == 0 {
            break;
        }
    }
    Ok(report)
}

fn push_once(node: &Mutex<Node>, c: &mut PeerClient, id: &str, origin: &str, report: &mut Report) -> Result<usize> {
    let reply = c.call(&json!({"op": "vector", "board": id, "origin": origin}))?;
    let remote = tips(&reply, "vector")?;
    let reply_origin = reply["origin"].as_str().unwrap_or("").to_string();
    let (logs, trusted) = with_board(node, &c.fingerprint, id, |h| {
        h.board.acknowledge(&c.board_fingerprint, &remote)?;
        Ok((rows_since(&h.board, &seqs(&remote)), h.board.trusted_vector()))
    })?;
    if logs.is_empty() {
        return Ok(0);
    }
    let reply = c.call(&json!({"op": "push", "board": id, "origin": origin, "logs": logs, "trusted_vector": trusted}))?;
    let stored = reply["stored"].as_u64().unwrap_or(0) as usize;
    if let Some(refused) = reply["refused"].as_object() {
        report.refused.extend(refused.iter().map(|(k, v)| (k.clone(), v.as_str().unwrap_or("").to_string())));
    }
    report.pushed += stored;
    if stored > 0 {
        let remote = reply_origin.as_str();
        with_board(node, &c.fingerprint, id, |h| {
            if !crate::row::valid_origin(remote) || !h.board.peer_agrees(&c.board_fingerprint, remote) {
                return Err(Error::Denied(DIFFERENT_LOG.into()));
            }
            h.board.bind_peer(&c.board_fingerprint, remote).map(drop)
        })?;
    }
    Ok(stored)
}

/// One line naming the rows of other devices that a sync refused, as board/origin: code; empty when none were.
pub fn refused_note(reports: &BTreeMap<String, Report>) -> String {
    let all: Vec<String> = reports.iter()
        .flat_map(|(board, r)| r.refused.iter().map(move |(origin, code)| format!("{board}/{origin}: {code}"))).collect();
    if all.is_empty() {
        return String::new();
    }
    let more = if all.len() > 3 { format!(" and {} more", all.len() - 3) } else { String::new() };
    format!("synced, but these logs were refused (damaged, a gap or past a limit): {}{more}", all[..all.len().min(3)].join(", "))
}

/// Swap builds, then sync every board both devices hold and share with each other; origin to refusal code per board.
pub fn sync_all(node: &Mutex<Node>, c: &mut PeerClient) -> Result<BTreeMap<String, Report>> {
    let registry=locked(node)?.activity.clone();
    let effect=registry.admit_effect(Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
    sync_all_admitted(node,c,&effect)
}
pub(crate) fn sync_all_admitted(node: &Mutex<Node>, c: &mut PeerClient, effect: &AdmittedEffect) -> Result<BTreeMap<String, Report>> {
    sync_pool_admitted(node, c, effect)?;
    sync_shared_admitted(node, c, effect)
}

/// The first part of `sync_all`: the builds and the pool's acts, with which this device hears of a removal the peer holds.
pub(crate) fn sync_pool_admitted(node: &Mutex<Node>, c: &mut PeerClient, effect: &AdmittedEffect) -> Result<()> {
    let registry=locked(node)?.activity.clone();
    let _child=registry.continue_effect(effect,Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
    sync_members_admitted(node, c, effect)?;
    crate::gov::wire::sync_acts(node, c).map(drop)
}

/// The rest of `sync_all`: every board both devices hold and share with each other.
pub(crate) fn sync_shared_admitted(node: &Mutex<Node>, c: &mut PeerClient, effect: &AdmittedEffect) -> Result<BTreeMap<String, Report>> {
    let registry=locked(node)?.activity.clone();
    let _child=registry.continue_effect(effect,Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
    let mine = locked_for(node, &c.fingerprint)?.boards_shared_with(&c.fingerprint);
    let theirs = peer_boards(c, &mine)?;
    let mut out = BTreeMap::new();
    for id in mine.into_iter().filter(|b| theirs.contains(b)) {
        let report = sync_board_admitted(node, c, &id, effect)?;
        out.insert(id, report);
    }
    Ok(out)
}
