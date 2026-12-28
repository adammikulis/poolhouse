//! A team on a node's job board (a lead, the worker it registered, an independent session) and the steps a job of theirs takes.

use super::{ok, req, session};
use poolhouse_node::node::Node;
use serde_json::{json, Value};

/// A lead, a worker registered under it holding a model slot, and an independent session.
pub struct Team {
    pub lead: (String, String),
    pub kid: (String, String),
    /// The id of the worker's lease of its model.
    pub slot: String,
    pub other: (String, String),
}

pub const MODEL: &str = "qwen3";

pub fn team(n: &mut Node) -> Team {
    let lead = session(n, "demo", "lead");
    let kid = child(n, &lead.1, "kid");
    let slot = holds(n, &kid.1, MODEL);
    Team { lead, kid, slot, other: session(n, "demo", "other") }
}

/// A session the session behind ``token`` registers; its name and token.
pub fn child(n: &mut Node, token: &str, id: &str) -> (String, String) {
    let made = ok(req(n, "register", "demo", token, json!({"model": MODEL, "harness": "pi", "session": id})));
    (made["name"].as_str().unwrap().to_string(), made["token"].as_str().unwrap().to_string())
}

/// A lease of the model slot of ``model`` for the session behind ``token``.
pub fn holds(n: &mut Node, token: &str, model: &str) -> String {
    ok(req(n, "lease_acquire", "demo", token, json!({"resources": [{"type": "model_slot", "model": model}], "ttl_s": 5000})))["id"].as_str().unwrap().to_string()
}

pub fn spec(key: &str) -> Value {
    json!({"title": "Inspect native simulation", "description": "Collect a reproducible replay.", "acceptance": ["Replay passes"], "source_key": key})
}

pub fn make(n: &mut Node, token: &str, extra: Value) -> Value {
    let mut p = spec("");
    for (k, v) in extra.as_object().unwrap() {
        p[k] = v.clone();
    }
    req(n, "job_submit", "demo", token, p)
}

pub fn id_of(v: Value) -> String {
    ok(v)["id"].as_str().unwrap().to_string()
}

/// ``by`` allocates ``job`` to ``worker`` on ``model``; the allocation id.
pub fn assigned_on(n: &mut Node, by: &str, worker: &str, model: &str, job: &str) -> String {
    let got = ok(req(n, "job_assign", "demo", by, json!({"job": job, "worker": worker, "model": model, "capabilities": ["coding"]})));
    got["allocation_id"].as_str().unwrap().to_string()
}

pub fn assign(n: &mut Node, t: &Team, job: &str) -> String {
    assigned_on(n, &t.lead.1, &t.kid.0, MODEL, job)
}

pub fn claim(n: &mut Node, t: &Team, job: &str, allocation: &str) -> Value {
    req(n, "job_claim", "demo", &t.kid.1, json!({"job": job, "assign": allocation}))
}

pub fn proposal() -> Value {
    json!({"artifacts": {"replay.json": "a".repeat(64)}, "checks": [{"name": "Worker claims tests", "passed": true}], "summary": "Native replay proposed",
           "provenance": {"commit": "abc123", "environment": "native-python", "model": "qwen", "runtime": "Agents SDK"}})
}

pub fn finish(n: &mut Node, t: &Team, job: &str) -> Value {
    let mut p = proposal();
    p["job"] = json!(job);
    ok(req(n, "job_finish", "demo", &t.kid.1, p))
}

pub fn accepted() -> Value {
    json!({"accepted": true, "reason": "Independent native replay passed", "checks": [{"name": "Replay passes", "passed": true}]})
}

pub fn judge(n: &mut Node, token: &str, job: &str, decision: Value) -> Value {
    let mut p = decision;
    p["job"] = json!(job);
    req(n, "job_review", "demo", token, p)
}

pub fn get(n: &mut Node, token: &str, job: &str) -> Value {
    ok(req(n, "job_get", "demo", token, json!({"job": job})))
}

/// A job claimed and proposed, awaiting review.
pub fn proposed(n: &mut Node, t: &Team, key: &str) -> String {
    let job = id_of(make(n, &t.lead.1, json!({"source_key": key, "assignees": [t.kid.0]})));
    let a = assign(n, t, &job);
    ok(claim(n, t, &job, &a));
    finish(n, t, &job);
    job
}
