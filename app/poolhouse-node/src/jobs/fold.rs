//! The fold of a board's `job` entries into its jobs: who made each, what state it is in, who holds it and what has
//! been proposed and decided about it. Only this device's own entries and those of a device it trusts count; the
//! others are kept and counted for nothing, as in the landing queue. A trusted device's entry still counts only for
//! what its writer may do: a review by the worker, by a session the worker started or by the device that posted work
//! another device did is not a review, nor is one whose verdict its checks do not carry; an allocation is claimed by
//! the device that made it; and which worker of this device takes a job, where it is checked out here and whether it
//! landed are not for a device that did not do the work to say. A device is the key that signs its logs, whichever of
//! its logs an entry is in. A job's `origin` is what its maker claimed, on this device only: a job from elsewhere, or
//! one another device has written into, is outside content, and its run is sandboxed (`Board::boxed`).

use std::collections::{BTreeMap, BTreeSet};

use serde_json::{json, Map, Value};

use crate::error::Result;
use crate::fold::Entry;
use crate::fsutil::sha256_hex;
use crate::node::Node;
use crate::row::{canonical, Kind};

pub const QUEUED: &str = "queued";
pub const WORKING: &str = "working";
pub const REVIEW: &str = "review";
pub const ACCEPTED: &str = "accepted";
pub const COMPLETED: &str = "completed";
pub const REJECTED: &str = "rejected";
pub const BLOCKED: &str = "blocked";

/// What a worker's claim holds: the node lease of the job and the assignment it rests on.
#[derive(Clone, Debug, Default)]
pub struct Lease {
    pub id: String,
    pub assign: String,
    pub at: u64,
    pub active: bool,
    pub model: String,
    pub capabilities: Vec<String>,
    pub worker: String,
    pub claim: String,
}

#[derive(Clone, Debug)]
pub struct Assign {
    pub id: String,
    pub by: String,
    /// The device that made it.
    pub device: String,
    pub at: u64,
    pub worker: String,
    pub model: String,
    pub capabilities: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct Job {
    pub id: String,
    pub shown: String,
    pub by: String,
    /// The device that posted it.
    pub device: String,
    /// Whether another device has written what a run reads: a claim, checkpoint, proposal, review, block, resumption or record.
    pub written_elsewhere: bool,
    pub at: u64,
    pub spec: Map<String, Value>,
    pub state: String,
    pub failures: u64,
    pub blocked_ms: u64,
    pub blocked_at: Option<u64>,
    pub blocked_reason: String,
    pub blocked_kind: String,
    pub worker: String,
    /// The device that claimed it, and the session name as that device's log writes it.
    pub claimant: (String, String),
    pub started_at: u64,
    pub lease: Option<Lease>,
    pub assigns: Vec<Assign>,
    pub proposals: Vec<Value>,
    pub reviews: Vec<Value>,
    pub proposal_id: String,
    pub review_id: String,
    pub checkpoints: Vec<Value>,
    pub watchers: BTreeMap<String, bool>,
    /// Where it is checked out on this device.
    pub scope: Value,
    /// The other devices that have said their work on it is checked out; each one's path is its own.
    pub scoped: BTreeSet<String>,
    pub records: Vec<Value>,
    pub landed: String,
    pub resumed_by: String,
    pub resume_reason: String,
    pub changed_at: u64,
}

impl Job {
    pub fn list(&self, key: &str) -> Vec<String> {
        self.spec.get(key).and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).map(String::from).collect()
    }

    pub fn text(&self, key: &str) -> &str {
        self.spec.get(key).and_then(Value::as_str).unwrap_or("")
    }

    pub fn limit(&self, key: &str) -> Option<&Value> {
        self.spec.get("limits").and_then(|l| l.get(key))
    }

    /// The most failures the job may have before it stops being retried.
    pub fn retries(&self) -> u64 {
        self.limit("max_retries").and_then(Value::as_u64).unwrap_or(3)
    }

    pub fn proposal(&self) -> Option<&Value> {
        self.proposals.iter().find(|p| p["id"] == self.proposal_id.as_str())
    }

    pub fn review(&self) -> Option<&Value> {
        self.reviews.iter().find(|r| r["id"] == self.review_id.as_str())
    }
}

/// The jobs of one board and what was left out of the count.
#[derive(Default)]
pub struct Board {
    pub jobs: Vec<Job>,
    pub ignored: usize,
    pub own: String,
    pub now: u64,
    /// Lease ids held right now, by this device's table and by the board's lease entries.
    pub held: Vec<String>,
    /// When each lease of this device's table ends.
    pub deadlines: BTreeMap<String, u64>,
    /// Who started each session, as the first of its identity entries to name a parent says: (device, name) to that name on the device.
    pub parents: BTreeMap<(String, String), String>,
    /// The key that signs each log held, by the log's origin.
    pub devices: BTreeMap<String, String>,
}

fn field<'a>(e: &'a Entry, key: &str) -> &'a str {
    e.fields.get(key).and_then(Value::as_str).unwrap_or("")
}

fn words(e: &Entry, key: &str) -> Vec<String> {
    e.fields.get(key).and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).map(String::from).collect()
}

fn at(e: &Entry) -> u64 {
    e.fields.get("at").and_then(Value::as_u64).unwrap_or(e.hlc.0)
}

/// ``doc`` with its own hash added under ``key``: the SHA-256 of the document as it was.
fn hashed(mut doc: Value, key: &str) -> Value {
    let hash = sha256_hex(canonical(&doc).as_bytes());
    doc[key] = json!(hash);
    doc
}

impl Board {
    pub fn find(&self, asked: &str) -> Option<&Job> {
        self.jobs.iter().find(|t| t.id == asked || t.shown == asked)
    }

    /// The device that writes the log ``origin``: its key, which signs every log it keeps.
    pub fn device<'a>(&'a self, origin: &'a str) -> &'a str {
        self.devices.get(origin).map_or(origin, String::as_str)
    }

    /// This device.
    pub fn here(&self) -> &str {
        self.device(&self.own)
    }

    /// Whether a run of ``t`` is sandboxed. It is not when this device posted it as its maker's own words (`origin` `own`) or the person
    /// did (`person`), no other device has written into it and, for a claimed job the maker posted as its own, the maker started the worker.
    pub fn boxed(&self, t: &Job) -> bool {
        if t.device != self.here() || t.written_elsewhere {
            return true;
        }
        match t.text("origin") {
            "person" => false,
            "own" => !t.claimant.1.is_empty() && self.parents.get(&t.claimant) != Some(&t.by),
            _ => true,
        }
    }

    /// Why a review of ``t`` by the session ``actor`` of the device ``origin`` does not count, or none. No run judges itself, nor does a
    /// session it started, and the device that posted a job does not judge the work another device did for it.
    pub fn review_refusal(&self, t: &Job, origin: &str, actor: &str) -> Option<&'static str> {
        let (device, (working, worker)) = (self.device(origin), &t.claimant);
        if device == working {
            let (mut name, mut seen) = (actor, BTreeSet::new());
            while !name.is_empty() && seen.insert(name) {
                if name == worker {
                    return Some("independent review requires a registered member other than the worker and the sessions it started");
                }
                name = self.parents.get(&(device.to_string(), name.to_string())).map_or("", String::as_str);
            }
        }
        (t.device != *working && t.device == device).then_some("the device that posted a job does not review the work another device did for it")
    }

    fn get(&mut self, e: &Entry) -> Option<&mut Job> {
        let asked = field(e, "job");
        self.jobs.iter_mut().find(|t| t.id == asked || t.shown == asked)
    }

    fn submit(&mut self, e: &Entry) {
        let mut spec = Map::new();
        for key in ["title", "description", "acceptance", "deps", "capabilities", "limits", "source_key", "assignees", "reviewers", "origin"] {
            if let Some(v) = e.fields.get(key) {
                spec.insert(key.into(), v.clone());
            }
        }
        for key in ["description", "source_key"] {
            spec.entry(key).or_insert(json!(""));
        }
        if self.device(&e.origin) != self.here() {
            spec.remove("origin");
        }
        spec.entry("origin").or_insert(json!("outside"));
        for key in ["deps", "capabilities", "assignees", "reviewers", "acceptance"] {
            spec.entry(key).or_insert(json!([]));
        }
        spec.entry("limits").or_insert(json!({}));
        let shown = if e.origin == self.own { format!("job-{}", e.seq) } else { e.id.clone() };
        self.jobs.push(Job {
            id: e.id.clone(), shown, by: e.sender.clone(), device: self.device(&e.origin).to_string(), written_elsewhere: false, at: at(e), spec, state: QUEUED.into(), failures: 0, blocked_ms: 0,
            blocked_at: None, blocked_reason: String::new(), blocked_kind: String::new(), worker: String::new(), claimant: Default::default(), started_at: 0,
            lease: None, assigns: Vec::new(),
            proposals: Vec::new(), reviews: Vec::new(), proposal_id: String::new(), review_id: String::new(), checkpoints: Vec::new(), watchers: BTreeMap::new(), scope: Value::Null,
            scoped: BTreeSet::new(),
            records: Vec::new(), landed: String::new(), resumed_by: String::new(), resume_reason: String::new(), changed_at: at(e),
        });
    }

    fn claim(&mut self, e: &Entry) {
        let (when, device) = (at(e), self.device(&e.origin).to_string());
        let Some(t) = self.get(e) else { return };
        let Some(a) = t.assigns.iter().find(|a| a.id == field(e, "assign") && a.worker == e.actor && a.device == device).cloned() else { return };
        if t.state != QUEUED {
            return;
        }
        if let Some(b) = t.blocked_at.take() {
            t.blocked_ms += when.saturating_sub(b);
        }
        t.lease = Some(Lease { id: field(e, "lease").into(), assign: a.id, at: when, active: true, model: a.model, capabilities: a.capabilities, worker: e.sender.clone(), claim: e.id.clone() });
        (t.state, t.worker, t.started_at) = (WORKING.into(), e.sender.clone(), when);
        t.claimant = (device, e.actor.clone());
        (t.blocked_reason, t.blocked_kind, t.review_id, t.proposal_id) = (String::new(), String::new(), String::new(), String::new());
    }

    fn finish(&mut self, e: &Entry) {
        let when = at(e);
        let Some(t) = self.get(e) else { return };
        if t.state != WORKING || t.worker != e.sender {
            return;
        }
        let lease = t.lease.as_mut().map(|l| {
            l.active = false;
            l.id.clone()
        });
        let claimed = e.fields.get("provenance").cloned().unwrap_or(json!({}));
        let observed = e.fields.get("observed").cloned().unwrap_or(json!({}));
        let mut provenance = claimed.as_object().cloned().unwrap_or_default();
        provenance.extend(observed.as_object().cloned().unwrap_or_default());
        let doc = json!({"id": e.id, "job": t.shown, "worker": t.worker, "at": when, "lease_id": lease, "artifacts": e.fields["artifacts"], "checks": e.fields["checks"],
                         "usage": e.fields.get("usage").cloned().unwrap_or(json!({})), "summary": field(e, "summary"), "claimed_provenance": claimed,
                         "provenance": provenance});
        t.proposal_id = e.id.clone();
        t.proposals.push(hashed(doc, "proposal_hash"));
        (t.state, t.changed_at) = (REVIEW.into(), when);
    }

    fn review(&mut self, e: &Entry) {
        let when = at(e);
        if self.find(field(e, "job")).is_some_and(|t| self.review_refusal(t, &e.origin, &e.actor).is_some()) {
            return;
        }
        let Some(t) = self.get(e) else { return };
        let proposal = t.proposal().cloned().unwrap_or(Value::Null);
        if t.state != REVIEW || proposal["id"] != field(e, "proposal") {
            return;
        }
        let accepted = e.fields.get("accepted").and_then(Value::as_bool).unwrap_or(false);
        let outcome = field(e, "outcome");
        if verdict_refusal(t, accepted, outcome, e.fields.get("checks")).is_some() {
            return;
        }
        let mut doc = json!({"id": e.id, "job": t.shown, "worker": t.worker, "verifier": e.sender, "at": when, "reviewed_at": when, "proposal_id": proposal["id"],
                             "proposal_hash": proposal["proposal_hash"], "accepted": accepted, "outcome": outcome, "reason": field(e, "reason"), "checks": e.fields["checks"]});
        for key in ["verified_usage", "quality", "review"] {
            if let Some(v) = e.fields.get(key) {
                doc[key] = v.clone();
            }
        }
        t.review_id = e.id.clone();
        t.reviews.push(hashed(doc, "review_hash"));
        t.state = match (accepted, outcome) {
            (true, _) if t.scope.is_null() && !t.scoped.contains(&t.claimant.0) => COMPLETED,
            (true, _) => ACCEPTED,
            (false, "blocked_infrastructure") => BLOCKED,
            _ => REJECTED,
        }
        .into();
        if outcome == "rejected" {
            t.failures += 1;
        }
        if outcome == "blocked_infrastructure" {
            (t.blocked_reason, t.blocked_at, t.blocked_kind) = (field(e, "reason").into(), Some(when), String::new());
        }
        t.changed_at = when;
    }

    fn block(&mut self, e: &Entry) {
        let when = at(e);
        let Some(t) = self.get(e) else { return };
        if !matches!(t.state.as_str(), WORKING | REVIEW) {
            return;
        }
        (t.state, t.blocked_reason, t.blocked_kind, t.blocked_at, t.changed_at) = (BLOCKED.into(), field(e, "reason").into(), field(e, "kind").into(), Some(when), when);
        t.failures += u64::from(field(e, "kind") == "failure");
        if let Some(l) = t.lease.as_mut() {
            l.active = false;
        }
    }

    fn ready(&mut self, e: &Entry) {
        let when = at(e);
        let expired = e.fields.get("expired").and_then(Value::as_bool).unwrap_or(false);
        let Some(t) = self.get(e) else { return };
        if t.state != if expired { WORKING } else { BLOCKED } {
            return;
        }
        t.failures += u64::from(expired);
        if let Some(l) = t.lease.as_mut() {
            l.active = false;
        }
        if let Some(b) = t.blocked_at.take() {
            t.blocked_ms += when.saturating_sub(b);
        }
        let lease = t.lease.as_ref().map(|l| l.id.clone());
        t.checkpoints.push(json!({"id": e.id, "job": t.shown, "worker": t.worker, "at": when, "summary": field(e, "reason"),
                                  "transition": if expired { "recover" } else { "resume" }, "authorized_by": e.sender, "lease_id": lease}));
        (t.state, t.resumed_by, t.resume_reason, t.blocked_reason, t.blocked_kind, t.changed_at) = (QUEUED.into(), e.sender.clone(), field(e, "reason").into(), String::new(), String::new(), when);
    }

    fn apply(&mut self, e: &Entry) {
        if matches!(field(e, "op"), "claim" | "checkpoint" | "finish" | "review" | "block" | "ready" | "record")
            && self.device(&e.origin) != self.here()
        {
            if let Some(t) = self.get(e) {
                t.written_elsewhere = true;
            }
        }
        match field(e, "op") {
            "submit" => self.submit(e),
            "claim" => self.claim(e),
            "finish" => self.finish(e),
            "review" => self.review(e),
            "block" => self.block(e),
            "ready" => self.ready(e),
            op => {
                let (when, device, here) = (at(e), self.device(&e.origin).to_string(), self.here().to_string());
                let Some(t) = self.get(e) else { return };
                t.changed_at = t.changed_at.max(when);
                match op {
                    "watch" => {
                        t.watchers.insert(field(e, "who").into(), e.fields.get("on").and_then(Value::as_bool).unwrap_or(false));
                    }
                    "assign" => t.assigns.push(Assign {
                        id: e.id.clone(), by: e.sender.clone(), device, at: when, worker: field(e, "worker").into(),
                        model: field(e, "model").into(), capabilities: words(e, "capabilities"),
                    }),
                    "checkpoint" if t.state == WORKING && t.worker == e.sender => {
                        let mut doc = json!({"id": e.id, "job": t.shown, "worker": t.worker, "at": when, "lease_id": t.lease.as_ref().map(|l| l.id.clone())});
                        for key in ["summary", "progress", "commit", "environment"] {
                            if !field(e, key).is_empty() {
                                doc[key] = json!(field(e, key));
                            }
                        }
                        t.checkpoints.push(doc);
                    }
                    "scope" if device == here => t.scope = e.fields.get("scope").cloned().unwrap_or(Value::Null),
                    "scope" if e.fields.get("scope").is_none_or(Value::is_null) => {
                        t.scoped.remove(&device);
                    }
                    "scope" => {
                        t.scoped.insert(device);
                    }
                    "record" => {
                        let (kind, rid) = (field(e, "kind"), field(e, "rid"));
                        let new = e.fields.get("record").cloned().unwrap_or(Value::Null);
                        let same = |r: &Value| r["kind"] == kind && r["rid"] == rid;
                        match t.records.iter_mut().find(|r| same(r)) {
                            Some(old) if kind != "event" => {
                                if let (Some(o), Some(n)) = (old["record"].as_object_mut(), new.as_object()) {
                                    o.extend(n.clone());
                                }
                            }
                            _ => t.records.push(json!({"kind": kind, "rid": rid, "by": e.sender, "at": when, "record": new})),
                        }
                    }
                    "complete" if t.state == ACCEPTED && (device == here || device == t.claimant.0) => {
                        (t.state, t.landed) = (COMPLETED.into(), field(e, "landed").into());
                    }
                    _ => {}
                }
            }
        }
    }
}

/// Why a verdict on ``t`` does not hold: an outcome that disagrees with ``accepted``, or an acceptance with a check that failed or a
/// criterion no check passed.
pub fn verdict_refusal(t: &Job, accepted: bool, outcome: &str, checks: Option<&Value>) -> Option<&'static str> {
    if (outcome == "accepted") != accepted {
        return Some("review outcome must agree with accepted");
    }
    let checks = checks.and_then(Value::as_array);
    let passed: Vec<&str> = checks.into_iter().flatten().filter(|c| c["passed"] == true).filter_map(|c| c["name"].as_str()).collect();
    let all = checks.is_some_and(|c| c.iter().all(|x| x["passed"] == true));
    (accepted && (!all || !t.list("acceptance").iter().all(|a| passed.contains(&a.as_str()))))
        .then_some("acceptance requires independent passing checks for every criterion")
}

/// The jobs of ``board`` as the entries say, with the leases the board shows held now. The lease table is swept first, so
/// a worker that stopped renewing is seen to have lost its lease.
pub fn fold(node: &mut Node, board: &str) -> Result<Board> {
    crate::lease::rpc::tick(node, &[board])?;
    let entries = node.view(board)?;
    let writers = crate::device_trust::writers(node, board)?;
    let own = node.host(board)?.board.origin().to_string();
    let mut out = Board { own: own.clone(), devices: writers.devices, now: node.leases.now(), ..Board::default() };
    // A session revived or moved later is recorded again, with another parent or none: it was still started by the first.
    for e in entries.iter().filter(|e| e.kind == Kind::Identity && !field(e, "parent").is_empty()) {
        let who = (out.device(&e.origin).to_string(), e.actor.clone());
        out.parents.entry(who).or_insert_with(|| field(e, "parent").to_string());
    }
    for e in entries.iter().filter(|e| e.kind == Kind::Job) {
        if e.origin == own || writers.trusted.contains(&e.origin) {
            out.apply(e);
        } else {
            out.ignored += 1;
        }
    }
    // Another device's allocation names its own worker, model and checkout: it serves that device's claim and is none of this one's.
    let here = out.here().to_string();
    for t in &mut out.jobs {
        t.assigns.retain(|a| a.device == here);
    }
    let view = crate::lease::merge::view(&entries);
    out.held = view.exclusive.values().map(|h| h.lease.clone()).collect();
    for l in node.leases.table.leases.iter().filter(|l| l.state == crate::lease::types::State::Held) {
        out.held.push(l.id.clone());
        out.deadlines.insert(l.id.clone(), l.expires_ms);
    }
    Ok(out)
}
