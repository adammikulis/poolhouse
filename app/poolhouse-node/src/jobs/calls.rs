//! The job calls: who may take each step, the entry it writes, and what the caller gets back.

use serde_json::{json, Map, Value};

use super::fold::{fold, verdict_refusal, Assign, Board, Job, ACCEPTED, BLOCKED, QUEUED, REVIEW, WORKING};
use super::show;
use super::{HEARTBEAT_S, MAX_JOBS};
use crate::error::{Error, Result};
use crate::lease::rpc;
use crate::lease::table::{Event, Why};
use crate::lease::types::{Resource, State};
use crate::node::Node;
use crate::row::Kind;

fn denied<T>(why: &str) -> Result<T> {
    Err(Error::Denied(why.into()))
}

fn invalid<T>(why: &str) -> Result<T> {
    Err(Error::Invalid(why.into()))
}

fn text<'a>(p: &'a Map<String, Value>, key: &str) -> &'a str {
    p.get(key).and_then(Value::as_str).unwrap_or("")
}

/// The live session of this board behind ``token``; a session of a linked board takes no part in its jobs.
fn member(node: &mut Node, token: &str, board: &str) -> Result<String> {
    let access = node.access(token, board, true)?;
    let retired = node.host(board)?.names.get(&access.actor).is_none_or(|i| i.retired);
    if access.holder.board != board || retired {
        return denied("only a live session of this board uses its jobs");
    }
    crate::grants::require_lineage(node, &access.holder)?;
    Ok(access.actor)
}

fn parent_of(node: &mut Node, board: &str, name: &str) -> Result<String> {
    Ok(node.host(board)?.names.get(name).map(|i| i.parent.clone()).unwrap_or_default())
}

fn write(node: &mut Node, board: &str, actor: &str, mut body: Map<String, Value>) -> Result<Value> {
    body.insert("at".into(), json!(node.leases.now()));
    let body = Value::Object(body);
    crate::fold::check_local(Kind::Job, actor, &body, "")?;
    let row = node.host(board)?.board.append(Kind::Job, actor, body, "")?;
    Ok(json!({"seq": row.seq, "id": row.id()}))
}

fn step(op: &str, job: &Job) -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("op".into(), json!(op));
    m.insert("job".into(), json!(job.id));
    m
}

fn tell(node: &mut Node, board: &str, from: &str, to: &str, subject: &str, body: &str) -> Result<()> {
    if !crate::row::valid_name(to) || !node.can_receive(board, to)? {
        return Ok(());
    }
    let clip = |s: &str, n: usize| s.chars().filter(|c| !c.is_control()).take(n).collect::<String>();
    let body = json!({"type": "status", "from": from, "to": to, "subject": clip(subject, 200), "body": clip(body, 400)});
    crate::fold::check_local(Kind::Message, from, &body, "")?;
    node.host(board)?.board.append(Kind::Message, from, body, "")?;
    Ok(())
}

fn watchers(t: &Job, but: &str) -> Vec<String> {
    t.watchers.iter().filter(|(w, on)| **on && w.as_str() != but).map(|(w, _)| w.clone()).collect()
}

/// Tell the followers of a job that its state changed from ``before``.
fn announce(node: &mut Node, board: &str, actor: &str, job: &str, before: &str) -> Result<()> {
    let b = fold(node, board)?;
    let Some(t) = b.find(job) else { return Ok(()) };
    if t.state == before {
        return Ok(());
    }
    let (subject, body) = (format!("Job {before}-{}: {}", t.state, t.shown), format!("Job {} is {}: {}", t.shown, t.state, t.text("title").chars().take(160).collect::<String>()));
    for who in watchers(t, actor) {
        tell(node, board, actor, &who, &subject, &body)?;
    }
    Ok(())
}

fn find<'b>(b: &'b Board, asked: &str) -> Result<&'b Job> {
    b.find(asked).ok_or_else(|| Error::Invalid(format!("{asked} is not a job of this board")))
}

fn person(node: &mut Node, board: &str, actor: &str) -> bool {
    crate::presence::person_session(node, &crate::identity::Holder { board: board.into(), name: actor.into() })
}

/// Whether ``actor`` keeps ``t``: it made it, it is the parent of its worker (``workers`` are those a job is being given to), or it is the
/// person's own session. These resume a job, say where it is checked out and record its landing; the worker and the reviewers do not.
fn keeps(node: &mut Node, board: &str, actor: &str, t: &Job, workers: &[&str]) -> Result<bool> {
    if t.by == actor {
        return Ok(true);
    }
    let allocated = t.assigns.iter().map(|a| a.worker.as_str());
    for worker in std::iter::once(t.worker.as_str()).chain(workers.iter().copied()).chain(t.list("assignees").iter().map(String::as_str)).chain(allocated) {
        if !worker.is_empty() && parent_of(node, board, worker)? == actor {
            return Ok(true);
        }
    }
    Ok(person(node, board, actor))
}

/// Whether ``actor`` has a hand in ``t``: it keeps it, or it is its worker, a worker it was assigned to, a reviewer it names or the one
/// that reviewed it. A session that is none of them changes nothing of the job.
fn hand(node: &mut Node, board: &str, actor: &str, t: &Job, workers: &[&str]) -> Result<bool> {
    let verifier = t.review().and_then(|r| r["verifier"].as_str()).unwrap_or("").to_string();
    let mut named: Vec<String> = vec![t.worker.clone(), verifier];
    named.extend(t.list("assignees").iter().cloned());
    named.extend(t.list("reviewers").iter().cloned());
    named.extend(workers.iter().map(|w| w.to_string()));
    named.extend(t.assigns.iter().map(|a| a.worker.clone()));
    if named.iter().any(|n| !n.is_empty() && n == actor) {
        return Ok(true);
    }
    keeps(node, board, actor, t, workers)
}

fn stranger<T>() -> Result<T> {
    denied("only the job's worker, the worker's parent, its maker, its reviewers or the person change it")
}

/// Whether ``new`` is the checkout ``old`` marked active, which the job's worker records once it has made it.
fn activates(old: &Value, new: &Value) -> bool {
    old.as_object().is_some_and(|old| {
        let mut marked = old.clone();
        marked.insert("state".into(), json!("active"));
        new.as_object() == Some(&marked)
    })
}

/// Whether ``who`` may do the work of ``t`` now: assigned to it, or the child of its maker, or nobody is assigned.
fn eligible(node: &mut Node, board: &str, who: &str, t: &Job) -> Result<bool> {
    let delegated = t.list("assignees").iter().any(|a| a == who);
    Ok(delegated || t.list("assignees").is_empty() || parent_of(node, board, who)? == t.by)
}

/// The assignment ``asked`` of ``t``, a number of this device or an entry id.
fn assignment<'t>(b: &Board, t: &'t Job, asked: &str) -> Option<&'t Assign> {
    let id = if !asked.is_empty() && asked.bytes().all(|c| c.is_ascii_digit()) { format!("{}:{}:{asked}", t.id.split(':').next().unwrap_or(""), b.own) } else { asked.to_string() };
    t.assigns.iter().find(|a| a.id == id)
}

/// Whether the worker holds a slot of its assignment's model now, as this device's table says.
fn grant_live(node: &mut Node, board: &str, worker: &str, a: &Assign) -> Result<()> {
    rpc::tick(node, &[board])?;
    let holder = format!("{board}/{worker}");
    let held = node.leases.table.leases.iter().any(|l| {
        l.state == State::Held && l.holder == holder && l.resources.iter().any(|r| matches!(r, Resource::ModelSlot { model, .. } if *model == a.model))
    });
    if held { Ok(()) } else { denied("the worker holds no active lease of the allocated model") }
}

fn drop_lease(node: &mut Node, board: &str, id: &str) -> Result<()> {
    rpc::tick(node, &[board])?;
    let Some(l) = node.leases.table.find(id).filter(|l| l.state == State::Held).cloned() else { return Ok(()) };
    let ended = node.leases.table.release(&l.id, &l.holder)?;
    node.leases.save()?;
    rpc::mirror(node, &[Event::Ended(ended, Why::Released)])?;
    rpc::tick(node, &[board])
}

/// The job a worker is working now with a live lease and a live grant, or why it is not.
fn working(node: &mut Node, board: &str, actor: &str, asked: &str) -> Result<(Job, Assign)> {
    let b = fold(node, board)?;
    let t = find(&b, asked)?.clone();
    if t.state != WORKING || t.worker != actor {
        return denied("only the current job worker may change a working job");
    }
    let lease = t.lease.clone().unwrap_or_default();
    if !(lease.active && b.held.contains(&lease.id)) {
        return denied("the job lease expired; it must be recovered before work continues");
    }
    if t.limit("max_wall_s").and_then(Value::as_u64).is_some_and(|m| b.now.saturating_sub(lease.at) > m * 1000) {
        return denied("job wall time budget exceeded");
    }
    let a = assignment(&b, &t, &lease.assign).cloned().ok_or_else(|| Error::Denied("the allocation belongs to another worker or job".into()))?;
    grant_live(node, board, actor, &a)?;
    Ok((t, a))
}

fn shown(node: &mut Node, board: &str, job: &str) -> Result<Value> {
    let b = fold(node, board)?;
    Ok(show::job(&b, find(&b, job)?))
}

/// The origin recorded for a job ``actor`` posts. `own` says its words are its maker's and hold no outside content: a session nobody
/// started (a main session) says so, and the person's own session, which is recorded as `person`. Everything else is `outside`.
fn origin_of(node: &mut Node, board: &str, actor: &str, asked: &str) -> Result<&'static str> {
    match asked {
        "" | "outside" => Ok("outside"),
        "own" if person(node, board, actor) => Ok("person"),
        "own" if parent_of(node, board, actor)?.is_empty() => Ok("own"),
        "own" => denied("only a main session or the person post a job as their own words: a session another started posts it as outside content"),
        _ => invalid("origin is own or outside"),
    }
}

fn spec_of(p: &Map<String, Value>, deps: Vec<String>, origin: &str) -> Map<String, Value> {
    let mut spec = Map::new();
    for key in ["title", "description", "acceptance", "capabilities", "limits", "source_key", "assignees", "reviewers"] {
        let default = match key {
            "description" | "source_key" => json!(""),
            "limits" => json!({}),
            _ => json!([]),
        };
        spec.insert(key.into(), p.get(key).cloned().unwrap_or(default));
    }
    spec.insert("deps".into(), json!(deps));
    spec.insert("origin".into(), json!(origin));
    spec
}

fn submit(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let b = fold(node, board)?;
    let deps = super::lines(p, "deps", 32, 128, true)?;
    let ids: Vec<String> = deps.iter().map(|d| find(&b, d).map(|t| t.id.clone())).collect::<Result<_>>().map_err(|_| Error::Invalid("dependencies must be jobs of this board".into()))?;
    let spec = spec_of(p, ids, origin_of(node, board, &actor, text(p, "origin"))?);
    for who in spec["assignees"].as_array().into_iter().flatten().chain(spec["reviewers"].as_array().into_iter().flatten()).filter_map(Value::as_str) {
        if !node.can_receive(board, who)? {
            return invalid("designated identities must be sessions of this board");
        }
    }
    let key = spec["source_key"].as_str().unwrap_or("");
    if let Some(old) = b.jobs.iter().find(|t| !key.is_empty() && t.text("source_key") == key) {
        if old.by != actor || old.spec != spec {
            return invalid("source key already belongs to another job specification");
        }
        return Ok(show::job(&b, old));
    }
    if b.jobs.len() >= MAX_JOBS {
        return Err(crate::limits::refuse("the job board is full", MAX_JOBS, "MAX_JOBS", "jobs/mod.rs"));
    }
    let mut body = spec;
    body.insert("op".into(), json!("submit"));
    let made = write(node, board, &actor, body)?;
    shown(node, board, made["id"].as_str().unwrap_or(""))
}

fn watch(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let on = p.get("on").and_then(Value::as_bool).ok_or_else(|| Error::Invalid("on is true or false".into()))?;
    let who = if text(p, "who").is_empty() { actor.clone() } else { text(p, "who").to_string() };
    let b = fold(node, board)?;
    let t = find(&b, text(p, "job"))?.clone();
    if who != actor && parent_of(node, board, &who)? != actor {
        return denied("job subscription requires the registered project worker parent");
    }
    let was = t.watchers.get(&who).copied().unwrap_or(false);
    let mut body = step("watch", &t);
    body.insert("who".into(), json!(who));
    body.insert("on".into(), json!(on));
    write(node, board, &actor, body)?;
    if was != on {
        let event = if on { "subscribed" } else { "unsubscribed" };
        let note = format!("{who} {event} job {}: {}", t.shown, t.text("title").chars().take(140).collect::<String>());
        for other in watchers(&t, &actor) {
            tell(node, board, &actor, &other, &format!("Job {event}: {}", t.shown), &note)?;
        }
    }
    Ok(json!({"job": t.shown, "subscriber": who, "subscribed": on}))
}

fn assign(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let worker = text(p, "worker").to_string();
    let b = fold(node, board)?;
    let t = find(&b, text(p, "job"))?.clone();
    let live = node.host(board)?.names.get(&worker).is_some_and(|i| !i.retired);
    if !live {
        return invalid("the worker is not a live session of this board");
    }
    if !hand(node, board, &actor, &t, &[&worker])? {
        return stranger();
    }
    if t.state != QUEUED || !eligible(node, board, &worker, &t)? {
        return denied("the worker must be eligible for the queued job");
    }
    let model = text(p, "model");
    let mut body = step("assign", &t);
    body.insert("worker".into(), json!(worker));
    body.insert("model".into(), json!(model));
    body.insert("capabilities".into(), p.get("capabilities").cloned().unwrap_or(json!([])));
    let made = write(node, board, &actor, body)?;
    Ok(json!({"allocation_id": made["id"], "job": t.shown, "worker": worker, "owner": actor, "model": model,
              "capabilities": p.get("capabilities").cloned().unwrap_or(json!([]))}))
}

fn claim(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let b = fold(node, board)?;
    let t = find(&b, text(p, "job"))?.clone();
    let a = assignment(&b, &t, text(p, "assign")).filter(|a| a.worker == actor).cloned().ok_or_else(|| Error::Denied("the allocation belongs to another worker or job".into()))?;
    if t.state != QUEUED {
        return denied("the job is already claimed or has an outcome");
    }
    if t.failures > t.retries() {
        return denied("job retry budget exhausted");
    }
    if t.list("deps").iter().any(|d| b.find(d).is_none_or(|d| d.state != super::fold::COMPLETED)) {
        return denied("job dependencies have not been independently accepted");
    }
    if !eligible(node, board, &actor, &t)? {
        return denied("the job requires an authorized registered worker");
    }
    if !t.list("capabilities").iter().all(|c| a.capabilities.contains(c)) {
        return denied("the worker allocation lacks a required capability");
    }
    if t.limit("model").and_then(Value::as_str).is_some_and(|m| m != a.model) {
        return denied("the allocated model does not match the job requirement");
    }
    grant_live(node, board, &actor, &a)?;
    let mut ask = Map::new();
    ask.insert("resources".into(), json!([{"type": "claim", "kind": "job", "name": t.id}]));
    ask.insert("wait".into(), json!(false));
    ask.insert("ttl_s".into(), json!(HEARTBEAT_S));
    let got = rpc::call(node, "lease_acquire", board, token, &ask)?;
    if got["state"] == "busy" {
        return denied("the job is already claimed or has an outcome");
    }
    let lease = got["id"].as_str().unwrap_or("").to_string();
    let mut body = step("claim", &t);
    body.insert("assign".into(), json!(a.id));
    body.insert("lease".into(), json!(lease));
    if let Err(e) = write(node, board, &actor, body) {
        drop_lease(node, board, &lease)?;
        return Err(e);
    }
    announce(node, board, &actor, &t.id, &t.state)?;
    let b = fold(node, board)?;
    Ok(show::job(&b, find(&b, &t.id)?)["lease"].clone())
}

fn beat(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let (t, _) = working(node, board, &actor, text(p, "job"))?;
    let mut renew = Map::new();
    renew.insert("id".into(), json!(t.lease.map(|l| l.id).unwrap_or_default()));
    renew.insert("ttl_s".into(), json!(HEARTBEAT_S));
    rpc::call(node, "lease_renew", board, token, &renew)?;
    Ok(shown(node, board, &t.id)?["lease"].clone())
}

fn checkpoint(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let (t, _) = working(node, board, &actor, text(p, "job"))?;
    let mut body = step("checkpoint", &t);
    for key in ["summary", "progress", "commit", "environment"] {
        if let Some(v) = p.get(key) {
            body.insert(key.into(), v.clone());
        }
    }
    body.insert("lease".into(), json!(t.lease.map(|l| l.id).unwrap_or_default()));
    let made = write(node, board, &actor, body)?;
    let b = fold(node, board)?;
    Ok(find(&b, &t.id)?.checkpoints.iter().find(|c| c["id"] == made["id"]).cloned().unwrap_or(Value::Null))
}

fn finish(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let (t, a) = working(node, board, &actor, text(p, "job"))?;
    let ident = node.host(board)?.names.get(&actor).cloned().ok_or_else(|| Error::Denied("no such session".into()))?;
    let lease = t.lease.clone().unwrap_or_default();
    let device: String = node.fingerprint().chars().take(16).collect();
    let mut body = step("finish", &t);
    for key in ["artifacts", "checks", "usage", "summary", "provenance"] {
        if let Some(v) = p.get(key) {
            body.insert(key.into(), v.clone());
        }
    }
    body.insert("observed".into(), json!({"actor": actor, "actor_source": "authenticated-job-worker", "model": a.model, "model_source": "verified-serving-resource",
        "alias": actor, "alias_source": "registered-session", "allocation_id": a.id, "runtime": ident.harness, "runtime_source": "registered-session-harness",
        "claimed_model": ident.model, "device_id": device}));
    body.insert("lease".into(), json!(lease.id));
    let made = write(node, board, &actor, body)?;
    drop_lease(node, board, &lease.id)?;
    announce(node, board, &actor, &t.id, &t.state)?;
    let b = fold(node, board)?;
    Ok(find(&b, &t.id)?.proposals.iter().find(|x| x["id"] == made["id"]).cloned().unwrap_or(Value::Null))
}

fn review(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let b = fold(node, board)?;
    let t = find(&b, text(p, "job"))?.clone();
    if t.state != REVIEW {
        return invalid("the job has no proposal awaiting independent review");
    }
    if let Some(why) = b.review_refusal(&t, &b.own, &actor) {
        return denied(why);
    }
    let accepted = p.get("accepted").and_then(Value::as_bool).ok_or_else(|| Error::Invalid("review requires a boolean accepted decision".into()))?;
    let outcome = if text(p, "outcome").is_empty() { if accepted { "accepted" } else { "rejected" } } else { text(p, "outcome") };
    if let Some(why) = verdict_refusal(&t, accepted, outcome, p.get("checks")) {
        return invalid(why);
    }
    let proposal = t.proposal().cloned().unwrap_or(Value::Null);
    let mut body = step("review", &t);
    for key in ["accepted", "reason", "checks", "verified_usage", "quality", "review"] {
        if let Some(v) = p.get(key) {
            body.insert(key.into(), v.clone());
        }
    }
    body.insert("outcome".into(), json!(outcome));
    body.insert("proposal".into(), proposal["id"].clone());
    body.insert("proposal_hash".into(), proposal["proposal_hash"].clone());
    let made = write(node, board, &actor, body)?;
    announce(node, board, &actor, &t.id, &t.state)?;
    let b = fold(node, board)?;
    Ok(find(&b, &t.id)?.reviews.iter().find(|x| x["id"] == made["id"]).cloned().unwrap_or(Value::Null))
}

fn block(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let b = fold(node, board)?;
    let t = find(&b, text(p, "job"))?.clone();
    let kind = if text(p, "kind").is_empty() { "infrastructure" } else { text(p, "kind") };
    if !hand(node, board, &actor, &t, &[])? {
        return stranger();
    }
    if !matches!(t.state.as_str(), WORKING | REVIEW) {
        return invalid("only an active job may be blocked");
    }
    let mut body = step("block", &t);
    body.insert("reason".into(), json!(text(p, "reason")));
    body.insert("kind".into(), json!(kind));
    write(node, board, &actor, body)?;
    if let Some(l) = &t.lease {
        drop_lease(node, board, &l.id)?;
    }
    announce(node, board, &actor, &t.id, &t.state)?;
    shown(node, board, &t.id)
}

fn ready(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let b = fold(node, board)?;
    let t = find(&b, text(p, "job"))?.clone();
    if !hand(node, board, &actor, &t, &[])? {
        return stranger();
    }
    if !keeps(node, board, &actor, &t, &[])? {
        return denied("only the job's maker, the parent of its worker or the person resume it");
    }
    let expired = p.get("expired").and_then(Value::as_bool).unwrap_or(false);
    let live = t.lease.as_ref().is_some_and(|l| l.active && b.held.contains(&l.id));
    if expired && t.state != WORKING {
        return invalid("only a working job can recover an expired lease");
    }
    if expired && live {
        return denied("a live job lease cannot be recovered");
    }
    if !expired && t.state != BLOCKED {
        return invalid("only an explicitly blocked job can resume");
    }
    if t.failures + u64::from(expired) > t.retries() {
        return denied("job retry budget exhausted");
    }
    let mut body = step("ready", &t);
    body.insert("reason".into(), json!(text(p, "reason")));
    body.insert("expired".into(), json!(expired));
    write(node, board, &actor, body)?;
    if let Some(l) = &t.lease {
        drop_lease(node, board, &l.id)?;
    }
    announce(node, board, &actor, &t.id, &t.state)?;
    shown(node, board, &t.id)
}

fn host_step(node: &mut Node, board: &str, token: &str, method: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = member(node, token, board)?;
    let b = fold(node, board)?;
    let t = find(&b, text(p, "job"))?.clone();
    if !hand(node, board, &actor, &t, &[])? {
        return stranger();
    }
    let mut body = step(&method["job_".len()..], &t);
    match method {
        "job_scope" => {
            let scope = p.get("scope").cloned().unwrap_or(Value::Null);
            if !(keeps(node, board, &actor, &t, &[])? || t.worker == actor && activates(&t.scope, &scope)) {
                return denied("only the job's maker, the parent of its worker or the person set its checkout; its worker marks it active");
            }
            body.insert("scope".into(), scope);
        }
        "job_record" => {
            for key in ["kind", "rid", "record"] {
                body.insert(key.into(), p.get(key).cloned().unwrap_or(Value::Null));
            }
        }
        _ => {
            if !keeps(node, board, &actor, &t, &[])? {
                return denied("only the job's maker, the parent of its worker or the person complete it");
            }
            if t.state != ACCEPTED {
                return invalid("only an accepted job is completed by its landing");
            }
            body.insert("landed".into(), json!(text(p, "landed")));
        }
    }
    write(node, board, &actor, body)?;
    announce(node, board, &actor, &t.id, &t.state)?;
    shown(node, board, &t.id)
}

pub fn call(node: &mut Node, method: &str, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    match method {
        "job_submit" => submit(node, board, token, p),
        "job_list" => {
            member(node, token, board)?;
            let b = fold(node, board)?;
            let mut jobs: Vec<Value> = b.jobs.iter().map(|t| show::job(&b, t)).collect();
            jobs.sort_by_key(|t| std::cmp::Reverse(t["created_at"].as_u64().unwrap_or(0)));
            Ok(json!({"jobs": jobs, "overview": show::overview(&b), "metrics": show::metrics(&b), "foreign_ignored": b.ignored}))
        }
        "job_get" => {
            member(node, token, board)?;
            shown(node, board, text(p, "job"))
        }
        "job_admit" => {
            let actor = member(node, token, board)?;
            let asked = super::line(p, "job", 128)?;
            let (job, _) = working(node, board, &actor, asked)?;
            if job.id != asked {
                return invalid("job admission requires the canonical job entry ID");
            }
            shown(node, board, asked)
        }
        "job_watchers" => {
            member(node, token, board)?;
            let b = fold(node, board)?;
            let mut w = watchers(find(&b, text(p, "job"))?, "");
            w.sort();
            Ok(json!({"watchers": w}))
        }
        "job_watch" => watch(node, board, token, p),
        "job_assign" => assign(node, board, token, p),
        "job_claim" => claim(node, board, token, p),
        "job_beat" => beat(node, board, token, p),
        "job_checkpoint" => checkpoint(node, board, token, p),
        "job_finish" => finish(node, board, token, p),
        "job_review" => review(node, board, token, p),
        "job_block" => block(node, board, token, p),
        "job_ready" => ready(node, board, token, p),
        _ => host_step(node, board, token, method, p),
    }
}
