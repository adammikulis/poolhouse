mod kit;

use kit::*;
use poolhouse_node::node::Node;
use poolhouse_node::row::Kind;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use tempfile::tempdir;

const T0: u64 = 1_000_000_000;

fn clocked(node: &mut Node) -> Arc<AtomicU64> {
    let t = Arc::new(AtomicU64::new(T0));
    let c = t.clone();
    node.leases.clock = Box::new(move || c.load(Ordering::SeqCst));
    t
}

fn advance(t: &Arc<AtomicU64>, secs: u64) {
    t.fetch_add(secs * 1000, Ordering::SeqCst);
}

/// A lead, a worker registered under it holding a model slot, and an independent session.
struct Team {
    lead: (String, String),
    kid: (String, String),
    model: String,
    other: (String, String),
}

fn team(n: &mut Node) -> Team {
    let lead = session(n, "demo", "lead");
    let made = ok(req(n, "register", "demo", &lead.1, json!({"model": "qwen3", "harness": "pi", "session": "kid"})));
    let kid = (made["name"].as_str().unwrap().to_string(), made["token"].as_str().unwrap().to_string());
    let model = ok(req(n, "lease_acquire", "demo", &kid.1, json!({"resources": [{"type": "model_slot", "model": "qwen3"}], "ttl_s": 5000})))["id"].as_str().unwrap().to_string();
    Team { lead, kid, model, other: session(n, "demo", "other") }
}

fn spec(key: &str) -> Value {
    json!({"title": "Inspect native simulation", "description": "Collect a reproducible replay.", "acceptance": ["Replay passes"], "source_key": key})
}

fn make(n: &mut Node, token: &str, extra: Value) -> Value {
    let mut p = spec("");
    for (k, v) in extra.as_object().unwrap() {
        p[k] = v.clone();
    }
    req(n, "job_submit", "demo", token, p)
}

fn id_of(v: Value) -> String {
    ok(v)["id"].as_str().unwrap().to_string()
}

fn assign(n: &mut Node, t: &Team, job: &str) -> String {
    let got = ok(req(n, "job_assign", "demo", &t.lead.1, json!({"job": job, "worker": t.kid.0, "lease": t.model, "capabilities": ["coding"]})));
    got["allocation_id"].as_str().unwrap().to_string()
}

fn claim(n: &mut Node, t: &Team, job: &str, allocation: &str) -> Value {
    req(n, "job_claim", "demo", &t.kid.1, json!({"job": job, "assign": allocation}))
}

fn proposal() -> Value {
    json!({"artifacts": {"replay.json": "a".repeat(64)}, "checks": [{"name": "Worker claims tests", "passed": true}], "summary": "Native replay proposed",
           "provenance": {"commit": "abc123", "environment": "native-python", "model": "qwen", "runtime": "Agents SDK"}})
}

fn finish(n: &mut Node, t: &Team, job: &str) -> Value {
    let mut p = proposal();
    p["job"] = json!(job);
    ok(req(n, "job_finish", "demo", &t.kid.1, p))
}

fn accepted() -> Value {
    json!({"accepted": true, "reason": "Independent native replay passed", "checks": [{"name": "Replay passes", "passed": true}]})
}

fn judge(n: &mut Node, token: &str, job: &str, decision: Value) -> Value {
    let mut p = decision;
    p["job"] = json!(job);
    req(n, "job_review", "demo", token, p)
}

fn get(n: &mut Node, token: &str, job: &str) -> Value {
    ok(req(n, "job_get", "demo", token, json!({"job": job})))
}

/// A job claimed and proposed, awaiting review.
fn proposed(n: &mut Node, t: &Team, key: &str) -> String {
    let job = id_of(make(n, &t.lead.1, json!({"source_key": key, "assignees": [t.kid.0]})));
    let a = assign(n, t, &job);
    ok(claim(n, t, &job, &a));
    finish(n, t, &job);
    job
}


#[test]
fn a_source_key_makes_one_job_and_a_changed_request_under_it_is_refused() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let first = id_of(make(&mut n, &t.lead.1, json!({"source_key": "repo:demo/sim:issue:42"})));
    assert_eq!(id_of(make(&mut n, &t.lead.1, json!({"source_key": "repo:demo/sim:issue:42"}))), first, "an identical request names the same job");
    assert_eq!(code(&make(&mut n, &t.lead.1, json!({"source_key": "repo:demo/sim:issue:42", "title": "Changed request"}))), "invalid");
    assert_eq!(code(&make(&mut n, &t.other.1, json!({"source_key": "repo:demo/sim:issue:42"}))), "invalid", "another creator's key is not reused");
    let listed = ok(req(&mut n, "job_list", "demo", &t.other.1, json!({})));
    assert_eq!(listed["jobs"].as_array().unwrap().len(), 1);
    assert_eq!((listed["jobs"][0]["state"].clone(), listed["jobs"][0]["created_by"].clone()), (json!("queued"), json!(t.lead.0)));
    for bad in [json!({"acceptance": []}), json!({"title": ""}), json!({"limits": {"max_retries": 11}}), json!({"limits": {"turns": 1}}), json!({"deps": ["job-99"]}), json!({"assignees": ["nobody"]})] {
        assert_eq!(code(&make(&mut n, &t.lead.1, bad.clone())), "invalid", "{bad}");
    }
}

#[test]
fn a_job_is_claimed_on_a_live_model_lease_and_a_proposal_waits_for_an_independent_review() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    assert_eq!(code(&req(&mut n, "job_assign", "demo", &t.lead.1, json!({"job": job, "worker": t.kid.0, "lease": "nonesuch"}))), "denied");
    let a = assign(&mut n, &t, &job);
    assert_eq!(code(&claim(&mut n, &t, &job, "nonesuch")), "denied");
    let lease = ok(claim(&mut n, &t, &job, &a));
    assert_eq!((lease["active"].clone(), lease["worker"].clone(), lease["resource"]["model"].clone()), (json!(true), json!(t.kid.0), json!("qwen3")));
    assert_eq!(code(&claim(&mut n, &t, &job, &a)), "denied", "a claimed job is not claimed again");
    let cp = ok(req(&mut n, "job_checkpoint", "demo", &t.kid.1, json!({"job": job, "summary": "Replay started", "commit": "abc123"})));
    assert_eq!(cp["summary"], "Replay started");
    assert_eq!(code(&req(&mut n, "job_checkpoint", "demo", &t.lead.1, json!({"job": job, "summary": "not the worker"}))), "denied");
    let p = finish(&mut n, &t, &job);
    assert_eq!(p["provenance"]["actor"], json!(t.kid.0), "the node states who and what ran it");
    assert_eq!((p["provenance"]["commit"].clone(), p["provenance"]["model_source"].clone()), (json!("abc123"), json!("verified-serving-resource")));
    let held = get(&mut n, &t.lead.1, &job);
    assert_eq!((held["state"].clone(), held["lease"]["active"].clone()), (json!("review"), json!(false)));
    assert_eq!(code(&judge(&mut n, &t.kid.1, &job, accepted())), "denied", "a worker does not review itself");
    assert_eq!(code(&judge(&mut n, &t.other.1, &job, json!({"accepted": true, "reason": "r", "checks": proposal()["checks"]}))), "invalid", "a worker's own claims do not satisfy acceptance");
    let review = ok(judge(&mut n, &t.other.1, &job, accepted()));
    assert_eq!((review["verifier"].clone(), review["proposal_id"].clone(), review["accepted"].clone()), (json!(t.other.0), p["id"].clone(), json!(true)));
    assert_eq!(review["proposal_hash"], p["proposal_hash"]);
    let done = get(&mut n, &t.lead.1, &job);
    assert_eq!(done["state"], "completed");
    assert_eq!(ok(req(&mut n, "job_list", "demo", &t.lead.1, json!({})))["metrics"]["verified_outcomes"], 1);
    assert_eq!(code(&judge(&mut n, &t.other.1, &job, accepted())), "invalid", "a decided job takes no second review");
}

#[test]
fn a_job_with_a_scope_stays_accepted_until_its_landing_completes_it() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    ok(req(&mut n, "job_scope", "demo", &t.lead.1, json!({"job": job, "scope": {"project": "/w/job-1", "branch": "lead/job-1", "baseline_commit": "b".repeat(40), "state": "reserved"}})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    finish(&mut n, &t, &job);
    ok(judge(&mut n, &t.other.1, &job, accepted()));
    let held = get(&mut n, &t.lead.1, &job);
    assert_eq!((held["state"].clone(), held["scope"]["branch"].clone()), (json!("accepted"), json!("lead/job-1")));
    let metrics = ok(req(&mut n, "job_list", "demo", &t.lead.1, json!({})));
    assert_eq!((metrics["metrics"]["verified_outcomes"].clone(), metrics["overview"]["awaiting_integration"].clone()), (json!(0), json!(1)));
    let outsider = session(&mut n, "demo", "outsider");
}

#[test]
fn the_overview_counts_states_and_a_workers_own_progress_claims_never_make_an_estimate() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let clock = clocked(&mut n);
    let t = team(&mut n);
    let queued = id_of(make(&mut n, &t.lead.1, json!({"source_key": "k:queued"})));
    let waiting = id_of(make(&mut n, &t.lead.1, json!({"source_key": "k:waiting", "deps": [queued]})));
    let working = id_of(make(&mut n, &t.lead.1, json!({"source_key": "k:working"})));
    let a = assign(&mut n, &t, &working);
    ok(claim(&mut n, &t, &working, &a));
    ok(req(&mut n, "job_checkpoint", "demo", &t.kid.1, json!({"job": working, "summary": "Replay started", "progress": "99 percent complete"})));
    advance(&clock, 10);
    let listed = ok(req(&mut n, "job_list", "demo", &t.other.1, json!({})));
    let count = |key: &str| listed["overview"][key].clone();
    assert_eq!((count("total"), count("remaining"), count("queued"), count("running"), count("blocked"), count("review"), count("done")),
               (json!(3), json!(3), json!(2), json!(1), json!(0), json!(0), json!(0)));
    assert_eq!(listed["overview"]["eta_seconds"], Value::Null);
    assert_eq!(listed["overview"]["workers"][0]["id"], json!(t.kid.0));
    assert_eq!((listed["overview"]["workers"][0]["active"].clone(), listed["overview"]["workers"][0]["heartbeat_age_seconds"].clone()), (json!(true), json!(10)));
    let find = |id: &str| listed["jobs"].as_array().unwrap().iter().find(|x| x["id"] == id).unwrap().clone();
    assert_eq!(find(&working)["activity"]["eta_seconds"], Value::Null, "what a worker says of its progress is not a measurement");
    assert_eq!(find(&waiting)["activity"]["waiting_on"][0]["id"], json!(queued));
    finish(&mut n, &t, &working);
    ok(judge(&mut n, &t.other.1, &working, json!({"accepted": false, "reason": "An extra check failed", "checks": [{"name": "Replay passes", "passed": true}, {"name": "Extra", "passed": false}]})));
    let after = get(&mut n, &t.lead.1, &working);
    assert_eq!((after["activity"]["verified_checks"]["passed"].clone(), after["activity"]["verified_checks"]["total"].clone()), (json!(1), json!(2)));
}

#[test]
fn followers_hear_each_state_change_and_a_stranger_cannot_follow_for_a_worker() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    assert_eq!(ok(req(&mut n, "job_watch", "demo", &t.lead.1, json!({"job": job, "on": true})))["subscribed"], true);
    ok(req(&mut n, "job_watch", "demo", &t.other.1, json!({"job": job, "on": true})));
    let inbox = |n: &mut Node, token: &str| texts(&ok(req(n, "read", "demo", token, json!({"inbox": true})))["entries"]);
    let heard = inbox(&mut n, &t.lead.1);
    assert_eq!(heard.len(), 1);
    assert!(heard[0].contains(&format!("{} subscribed job {job}", t.other.0)), "{heard:?}");
    assert_eq!(code(&req(&mut n, "job_watch", "demo", &t.other.1, json!({"job": job, "on": true, "who": t.kid.0}))), "denied");
    assert_eq!(ok(req(&mut n, "job_watch", "demo", &t.lead.1, json!({"job": job, "on": true, "who": t.kid.0})))["subscriber"], json!(t.kid.0), "a parent follows for its worker");
    ok(req(&mut n, "job_watch", "demo", &t.kid.1, json!({"job": job, "on": false})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    let heard = inbox(&mut n, &t.lead.1);
    assert!(heard.iter().any(|m| m.contains("is working")), "{heard:?}");
    ok(req(&mut n, "job_watch", "demo", &t.other.1, json!({"job": job, "on": false})));
    assert!(inbox(&mut n, &t.lead.1).iter().any(|m| m.contains("unsubscribed job")));
    ok(req(&mut n, "job_watch", "demo", &t.lead.1, json!({"job": job, "on": false})));
    finish(&mut n, &t, &job);
    let after = ok(req(&mut n, "job_watchers", "demo", &t.lead.1, json!({"job": job})));
    assert_eq!(after["watchers"], json!([]));
    assert_eq!(inbox(&mut n, &t.other.1).iter().filter(|m| m.contains("is review")).count(), 0, "one who stopped following hears nothing more");
}

#[test]
fn a_second_claim_loses_and_a_released_model_lease_ends_the_workers_authority() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let a = assign(&mut n, &t, &job);
    let (one, two) = (claim(&mut n, &t, &job, &a), claim(&mut n, &t, &job, &a));
    assert_eq!([one["ok"] == true, two["ok"] == true].iter().filter(|x| **x).count(), 1);
    ok(req(&mut n, "lease_release", "demo", &t.kid.1, json!({"id": t.model})));
    let late = req(&mut n, "job_checkpoint", "demo", &t.kid.1, json!({"job": job, "summary": "Cannot bypass released resource"}));
    assert_eq!(code(&late), "denied");
    assert!(late["error"]["message"].as_str().unwrap().contains("managed grant"), "{late}");
    assert_eq!(get(&mut n, &t.lead.1, &job)["checkpoints"], json!([]));
}

#[test]
fn a_worker_named_its_own_reviewer_still_does_not_review_its_job() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({"source_key": "self", "assignees": [t.kid.0], "reviewers": [t.kid.0]})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    finish(&mut n, &t, &job);
    assert_eq!(code(&judge(&mut n, &t.kid.1, &job, accepted())), "denied");
    assert_eq!(get(&mut n, &t.lead.1, &job)["state"], json!("review"));
}

/// A review written straight into the log by ``actor``, past the call, as a session or a device that does not keep the call's rules writes it.
fn written_past_the_call(n: &mut Node, actor: &str, job: &Value) {
    let body = json!({"op": "review", "job": job["entry"], "accepted": true, "outcome": "accepted", "reason": "I say so",
        "checks": [{"name": "Replay passes", "passed": true}], "proposal": job["proposal"]["id"], "proposal_hash": job["proposal"]["proposal_hash"]});
    n.host("demo").unwrap().board.append(Kind::Job, actor, body, "").unwrap();
}

#[test]
fn a_session_the_worker_started_does_not_review_its_job_by_the_call_or_by_the_entry() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let made = ok(req(&mut n, "register", "demo", &t.kid.1, json!({"model": "qwen3", "harness": "pi", "session": "grandkid"})));
    let (helper, token) = (made["name"].as_str().unwrap().to_string(), made["token"].as_str().unwrap().to_string());
    let job = proposed(&mut n, &t, "helper");
    assert_eq!(code(&judge(&mut n, &token, &job, accepted())), "denied", "a session the worker started does not review its job");
    // A later record of the helper that names no parent does not make it a stranger to the worker that started it.
    let parentless = json!({"name": helper, "parent": "", "family": "qwen", "model": "qwen3", "model_state": "claimed", "harness": "pi"});
    n.host("demo").unwrap().board.append(Kind::Identity, &helper, parentless, "").unwrap();
    assert!(n.view("demo").unwrap().iter().any(|e| e.kind == Kind::Identity && e.actor == helper && e.fields["parent"] == ""), "the record counts");
    assert_eq!(code(&judge(&mut n, &token, &job, accepted())), "denied", "who started a session is what was first recorded");
    let held = get(&mut n, &t.lead.1, &job);
    written_past_the_call(&mut n, &helper, &held);
    written_past_the_call(&mut n, &t.kid.0, &held);
    let after = get(&mut n, &t.lead.1, &job);
    assert_eq!((after["state"].clone(), after["review"].clone(), after["posted_elsewhere"].clone()), (json!("review"), Value::Null, json!(false)));
    ok(judge(&mut n, &t.other.1, &job, accepted()));
    assert_eq!(get(&mut n, &t.lead.1, &job)["state"], "completed");
}

#[test]
fn another_workers_allocation_cannot_claim_a_job() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let made = ok(req(&mut n, "register", "demo", &t.lead.1, json!({"model": "qwen4", "harness": "pi", "session": "kid2"})));
    let kid2 = made["token"].as_str().unwrap().to_string();
    ok(req(&mut n, "lease_acquire", "demo", &kid2, json!({"resources": [{"type": "model_slot", "model": "qwen4"}], "ttl_s": 5000})));
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let a = assign(&mut n, &t, &job);
    let stolen = req(&mut n, "job_claim", "demo", &kid2, json!({"job": job, "assign": a}));
    assert_eq!(code(&stolen), "denied", "{stolen}");
    assert_eq!(get(&mut n, &t.lead.1, &job)["state"], json!("queued"));
    ok(claim(&mut n, &t, &job, &a));
}

#[test]
fn dependencies_the_retry_budget_and_an_infrastructure_outcome() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let first = proposed(&mut n, &t, "first");
    let dependent = id_of(make(&mut n, &t.lead.1, json!({"source_key": "later", "deps": [first]})));
    let a = assign(&mut n, &t, &dependent);
    assert_eq!(code(&claim(&mut n, &t, &dependent, &a)), "denied", "a dependency under review is not accepted");
    ok(judge(&mut n, &t.other.1, &first, accepted()));
    ok(claim(&mut n, &t, &dependent, &a));
    ok(req(&mut n, "job_checkpoint", "demo", &t.kid.1, json!({"job": dependent, "summary": "Replay started"})));
    let mut p = proposal();
    p["job"] = json!(dependent);
    p["checks"] = json!([{"name": "Replay passes", "passed": false}]);
    ok(req(&mut n, "job_finish", "demo", &t.kid.1, p));
    let outcome = ok(judge(&mut n, &t.other.1, &dependent, json!({"accepted": false, "outcome": "blocked_infrastructure", "reason": "Native simulator unavailable",
        "checks": [{"name": "Replay passes", "passed": false}]})));
    assert_eq!(outcome["outcome"], "blocked_infrastructure");
    let held = get(&mut n, &t.lead.1, &dependent);
    assert_eq!((held["state"].clone(), held["failures"].clone()), (json!("blocked"), json!(0)));
    assert_eq!(code(&judge(&mut n, &t.other.1, &dependent, json!({"accepted": true, "outcome": "rejected", "reason": "x", "checks": [{"name": "a", "passed": true}]}))), "invalid");
    let strict = id_of(make(&mut n, &t.lead.1, json!({"source_key": "once", "limits": {"max_retries": 0}})));
    let b = assign(&mut n, &t, &strict);
    ok(claim(&mut n, &t, &strict, &b));
    finish(&mut n, &t, &strict);
    ok(judge(&mut n, &t.other.1, &strict, json!({"accepted": false, "reason": "wrong", "checks": [{"name": "Replay passes", "passed": false}]})));
    let spent = get(&mut n, &t.lead.1, &strict);
    assert_eq!((spent["state"].clone(), spent["failures"].clone()), (json!("rejected"), json!(1)));
    assert_eq!(code(&claim(&mut n, &t, &strict, &b)), "denied", "a rejected job is not taken again");
}

#[test]
fn a_missing_capability_or_model_refuses_the_claim_and_a_lease_not_renewed_expires() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let clock = clocked(&mut n);
    let t = team(&mut n);
    let needs = id_of(make(&mut n, &t.lead.1, json!({"source_key": "vision", "capabilities": ["vision"]})));
    let a = assign(&mut n, &t, &needs);
    assert_eq!(code(&claim(&mut n, &t, &needs, &a)), "denied");
    assert_eq!(get(&mut n, &t.lead.1, &needs)["state"], "queued");
    let other_model = id_of(make(&mut n, &t.lead.1, json!({"source_key": "model", "limits": {"model": "llama"}})));
    let c = assign(&mut n, &t, &other_model);
    assert_eq!(code(&claim(&mut n, &t, &other_model, &c)), "denied");
    let job = id_of(make(&mut n, &t.lead.1, json!({"source_key": "live"})));
    let b = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &b));
    advance(&clock, 60);
    ok(req(&mut n, "job_beat", "demo", &t.kid.1, json!({"job": job})));
    advance(&clock, 121);
    let late = req(&mut n, "job_beat", "demo", &t.kid.1, json!({"job": job}));
    assert_eq!(code(&late), "denied");
    assert!(late["error"]["message"].as_str().unwrap().contains("lease expired"));
    let held = get(&mut n, &t.lead.1, &job);
    assert_eq!((held["lease"]["active"].clone(), held["lease"]["deadline"].as_u64().unwrap() < T0 + 181_000), (json!(false), true));
}

#[test]
fn an_expired_claim_takes_a_bounded_recovery_and_a_blocked_one_an_explicit_resume() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let clock = clocked(&mut n);
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    assert_eq!(code(&req(&mut n, "job_ready", "demo", &t.lead.1, json!({"job": job, "reason": "premature", "expired": true}))), "denied");
    advance(&clock, 121);
    assert_eq!(code(&claim(&mut n, &t, &job, &a)), "denied", "an expired claim still stands until it is recovered");
    ok(req(&mut n, "job_ready", "demo", &t.lead.1, json!({"job": job, "reason": "Previous worker heartbeat expired", "expired": true})));
    ok(claim(&mut n, &t, &job, &a));
    ok(req(&mut n, "job_block", "demo", &t.kid.1, json!({"job": job, "reason": "Approval pending"})));
    assert_eq!(code(&claim(&mut n, &t, &job, &a)), "denied");
    advance(&clock, 1);
    ok(req(&mut n, "job_ready", "demo", &t.lead.1, json!({"job": job, "reason": "Approved continuation", "expired": false})));
    ok(claim(&mut n, &t, &job, &a));
    let held = get(&mut n, &t.lead.1, &job);
    let moves: Vec<&str> = held["checkpoints"].as_array().unwrap().iter().map(|c| c["transition"].as_str().unwrap()).collect();
    assert_eq!((moves, held["failures"].clone()), (vec!["recover", "resume"], json!(1)));
}

#[test]
fn a_blockage_counts_its_elapsed_time_and_releases_the_lease() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let clock = clocked(&mut n);
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    ok(req(&mut n, "job_block", "demo", &t.kid.1, json!({"job": job, "reason": "Waiting for native simulator"})));
    advance(&clock, 30);
    let listed = ok(req(&mut n, "job_list", "demo", &t.lead.1, json!({})));
    assert_eq!((listed["metrics"]["blocked_seconds"].clone(), listed["metrics"]["verified_outcomes"].clone(), listed["metrics"]["accepted_artifacts"].clone()), (json!(30), json!(0), json!(0)));
    assert_eq!(get(&mut n, &t.lead.1, &job)["lease"]["active"], false);
    let held = ok(req(&mut n, "claims", "demo", &t.lead.1, json!({})));
    assert_eq!(held["claims"].as_array().unwrap().len(), 0, "the job claim is the node's, never listed or taken by hand");
    assert_eq!(code(&req(&mut n, "claim", "demo", &t.lead.1, json!({"kind": "job", "key": "x"}))), "invalid");
}

#[test]
fn a_wall_time_budget_ends_a_workers_authority() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let clock = clocked(&mut n);
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({"limits": {"max_wall_s": 100}})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    advance(&clock, 90);
    ok(req(&mut n, "job_beat", "demo", &t.kid.1, json!({"job": job})));
    advance(&clock, 20);
    let over = req(&mut n, "job_checkpoint", "demo", &t.kid.1, json!({"job": job, "summary": "late"}));
    assert_eq!((code(&over), over["error"]["message"].as_str().unwrap().contains("wall time")), ("denied".to_string(), true));
}

#[test]
fn integration_records_are_kept_by_the_job() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    ok(req(&mut n, "job_scope", "demo", &t.lead.1, json!({"job": job, "scope": {"state": "reserved"}})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    finish(&mut n, &t, &job);
    ok(judge(&mut n, &t.other.1, &job, accepted()));
    let record = json!({"job": job, "kind": "integration", "rid": "integration:1", "record": {"state": "candidate", "commit": "c".repeat(40)}});
    ok(req(&mut n, "job_record", "demo", &t.lead.1, record));
    ok(req(&mut n, "job_record", "demo", &t.lead.1, json!({"job": job, "kind": "integration", "rid": "integration:1", "record": {"state": "integrated"}})));
    ok(req(&mut n, "job_record", "demo", &t.lead.1, json!({"job": job, "kind": "event", "rid": "e1", "record": {"state": "integrated"}})));
    ok(req(&mut n, "job_record", "demo", &t.lead.1, json!({"job": job, "kind": "evidence", "rid": "proposal", "record": {"entries": [{"id": "e1", "outcome": "pass"}]}})));
    let held = get(&mut n, &t.lead.1, &job);
    assert_eq!(held["test_evidence"][0]["entries"][0]["id"], json!("e1"));
    assert_eq!((held["integrations"].as_array().unwrap().len(), held["integrations"][0]["state"].clone(), held["integration_events"].as_array().unwrap().len()), (1, json!("integrated"), 1));
    let landed = "f".repeat(40);
    ok(req(&mut n, "job_complete", "demo", &t.lead.1, json!({"job": job, "landed": landed})));
    let done = get(&mut n, &t.lead.1, &job);
    assert_eq!((done["state"].clone(), done["landed_commit"].clone()), (json!("completed"), json!(landed)));
    assert_eq!(code(&req(&mut n, "job_complete", "demo", &t.lead.1, json!({"job": job, "landed": landed}))), "invalid", "a completed job is not completed again");
}

/// A lease of the model slot of ``model`` for the session behind ``token``.
fn slot(n: &mut Node, token: &str, model: &str) -> String {
    ok(req(n, "lease_acquire", "demo", token, json!({"resources": [{"type": "model_slot", "model": model}], "ttl_s": 5000})))["id"].as_str().unwrap().to_string()
}

/// ``by`` assigns ``job`` to ``worker`` on ``lease``; the allocation id.
fn assigned_on(n: &mut Node, by: &str, worker: &str, lease: &str, job: &str) -> String {
    let got = ok(req(n, "job_assign", "demo", by, json!({"job": job, "worker": worker, "lease": lease, "capabilities": ["coding"]})));
    got["allocation_id"].as_str().unwrap().to_string()
}

const SPEC: [&str; 9] = ["title", "description", "acceptance", "deps", "capabilities", "limits", "source_key", "assignees", "reviewers"];

fn specified(job: &Value) -> Vec<Value> {
    SPEC.iter().map(|k| job[*k].clone()).collect()
}

#[test]
fn a_job_specification_is_the_signed_create_entry_and_no_step_of_the_job_changes_it() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({"source_key": "fixed-spec", "assignees": [t.kid.0], "reviewers": [t.other.0], "limits": {"max_retries": 2}})));
    let made = specified(&get(&mut n, &t.lead.1, &job));
    assert_eq!(made[6], json!("fixed-spec"));
    let a = assign(&mut n, &t, &job);
    ok(req(&mut n, "job_scope", "demo", &t.lead.1, json!({"job": job, "scope": {"state": "reserved"}})));
    ok(claim(&mut n, &t, &job, &a));
    ok(req(&mut n, "job_checkpoint", "demo", &t.kid.1, json!({"job": job, "summary": "half way"})));
    ok(req(&mut n, "job_record", "demo", &t.lead.1, json!({"job": job, "kind": "allocation", "rid": a, "record": {"title": "another title", "acceptance": ["nothing"]}})));
    assert_eq!(specified(&get(&mut n, &t.lead.1, &job)), made, "a record or a scope never reaches the specification");
    finish(&mut n, &t, &job);
    ok(judge(&mut n, &t.other.1, &job, accepted()));
    assert_eq!(specified(&get(&mut n, &t.lead.1, &job)), made, "nor a proposal or a review");
    for forged in [json!({"job": job, "title": "changed"}), json!({"job": job, "assignees": [t.other.0]})] {
        assert_eq!(code(&req(&mut n, "job_assign", "demo", &t.lead.1, forged)), "invalid", "no call takes a specification for a job that exists");
    }
    assert_eq!(code(&make(&mut n, &t.lead.1, json!({"source_key": "fixed-spec", "title": "changed"}))), "invalid", "a changed request under the source key is refused");
    assert_eq!(specified(&get(&mut n, &t.lead.1, &job)), made);
}

#[test]
fn a_job_is_scoped_to_its_board_and_the_node_never_takes_a_sender_from_the_request() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let elsewhere = session(&mut n, "side", "x");
    assert_eq!(code(&req(&mut n, "job_get", "side", &elsewhere.1, json!({"job": job}))), "invalid", "another board does not hold the job");
    assert_eq!(code(&req(&mut n, "job_get", "demo", &elsewhere.1, json!({"job": job}))), "denied", "a session of another board has no part in these jobs");
    assert_eq!(ok(req(&mut n, "job_list", "side", &elsewhere.1, json!({})))["jobs"], json!([]));
    assert_eq!(code(&req(&mut n, "job_submit", "demo", &t.lead.1, json!({"title": "x", "acceptance": ["y"], "created_by": "someone"}))), "invalid");
    assert_eq!(code(&req(&mut n, "job_submit", "demo", &t.lead.1, json!({"title": "x", "acceptance": ["y"], "author": "someone"}))), "denied");
    let listed = ok(req(&mut n, "job_list", "demo", &t.lead.1, json!({})));
    assert_eq!(listed["jobs"][0]["created_by"], json!(t.lead.0));
}

#[test]
fn jobs_survive_a_restart() {
    let dir = tempdir().unwrap();
    let (job, lead) = {
        let mut n = node(dir.path());
        let t = team(&mut n);
        (id_of(make(&mut n, &t.lead.1, json!({"source_key": "keep"}))), t.lead.1.clone())
    };
    let mut n = node(dir.path());
    assert_eq!(get(&mut n, &lead, &job)["source_key"], "keep");
}

#[test]
fn job_admission_is_worker_only_and_repeated_reads_preserve_leases_and_entries() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let time = clocked(&mut n);
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let entry = get(&mut n, &t.kid.1, &job)["entry"].as_str().unwrap().to_string();
    let allocation = assign(&mut n, &t, &job);
    ok(req(&mut n, "job_scope", "demo", &t.lead.1, json!({"job": job, "scope": {"state": "reserved"}})));
    assert_eq!(code(&req(&mut n, "job_admit", "demo", &t.kid.1, json!({"job": entry}))), "denied");
    let held = ok(claim(&mut n, &t, &job, &allocation));
    for token in [&t.lead.1, &t.other.1] {
        assert_eq!(get(&mut n, token, &entry)["worker"], t.kid.0);
        assert_eq!(code(&req(&mut n, "job_admit", "demo", token, json!({"job": entry}))), "denied");
    }
    let lease = held["id"].as_str().unwrap();
    let deadline = n.leases.table.find(lease).unwrap().expires_ms;
    let model_deadline = n.leases.table.find(&t.model).unwrap().expires_ms;
    let entries = n.view("demo").unwrap().len();
    let leases = n.leases.table.leases.len();
    for _ in 0..2 {
        advance(&time, 1);
        let admitted = ok(req(&mut n, "job_admit", "demo", &t.kid.1, json!({"job": entry})));
        assert_eq!(admitted["entry"], entry);
        assert_eq!(admitted["worker"], t.kid.0);
        assert_eq!(admitted["lease"]["id"], held["id"]);
        assert_eq!(admitted["lease"]["active"], true);
        assert_eq!(admitted["scope"]["state"], "reserved");
        assert_eq!(n.leases.table.find(lease).unwrap().expires_ms, deadline);
        assert_eq!(n.leases.table.find(&t.model).unwrap().expires_ms, model_deadline);
        assert_eq!(n.leases.table.leases.len(), leases);
        assert_eq!(n.view("demo").unwrap().len(), entries);
    }
}

#[test]
fn job_admission_refuses_aliases_malformed_ids_and_resource_overrides() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let allocation = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &allocation));
    let entry = get(&mut n, &t.kid.1, &job)["entry"].as_str().unwrap().to_string();
    for value in [json!(job), json!(""), json!("../job"), json!("x".repeat(129)), json!(42), json!([entry])] {
        assert_eq!(code(&req(&mut n, "job_admit", "demo", &t.kid.1, json!({"job": value}))), "invalid");
    }
    for field in ["worker", "root", "profile", "scope"] {
        let mut params = json!({"job": entry});
        params[field] = json!("override");
        assert_ne!(code(&req(&mut n, "job_admit", "demo", &t.kid.1, params)), "ok");
    }
}

#[test]
fn job_admission_refuses_expired_job_leases_and_wall_budgets() {
    for wall in [false, true] {
        let dir = tempdir().unwrap();
        let mut n = node(dir.path());
        let time = clocked(&mut n);
        let t = team(&mut n);
        let extra = if wall { json!({"limits": {"max_wall_s": 1}}) } else { json!({}) };
        let job = id_of(make(&mut n, &t.lead.1, extra));
        let allocation = assign(&mut n, &t, &job);
        ok(claim(&mut n, &t, &job, &allocation));
        let entry = get(&mut n, &t.kid.1, &job)["entry"].as_str().unwrap().to_string();
        advance(&time, if wall { 2 } else { 121 });
        assert_eq!(code(&req(&mut n, "job_admit", "demo", &t.kid.1, json!({"job": entry}))), "denied");
    }
}

#[test]
fn job_admission_refuses_released_resources_stopped_jobs_and_retired_sessions() {
    for event in ["model", "job", "blocked", "submitted", "retired"] {
        let dir = tempdir().unwrap();
        let mut n = node(dir.path());
        let t = team(&mut n);
        let job = id_of(make(&mut n, &t.lead.1, json!({})));
        let allocation = assign(&mut n, &t, &job);
        let held = ok(claim(&mut n, &t, &job, &allocation));
        let entry = get(&mut n, &t.kid.1, &job)["entry"].as_str().unwrap().to_string();
        match event {
            "model" => { ok(req(&mut n, "lease_release", "demo", &t.kid.1, json!({"id": t.model}))); },
            "job" => { ok(req(&mut n, "lease_release", "demo", &t.kid.1, json!({"id": held["id"]}))); },
            "blocked" => { ok(req(&mut n, "job_block", "demo", &t.kid.1, json!({"job": job, "reason": "Stopped", "kind": "infrastructure"}))); },
            "submitted" => { finish(&mut n, &t, &job); },
            "retired" => { ok(req(&mut n, "retire", "demo", &t.lead.1, json!({"target": t.kid.0, "reason": "revoked"}))); },
            _ => unreachable!(),
        }
        assert_eq!(code(&req(&mut n, "job_admit", "demo", &t.kid.1, json!({"job": entry}))), "denied", "{event}");
    }
}

#[test]
fn job_admission_does_not_follow_a_job_reassigned_to_another_worker() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let time = clocked(&mut n);
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({})));
    let allocation = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &allocation));
    let entry = get(&mut n, &t.kid.1, &job)["entry"].as_str().unwrap().to_string();
    advance(&time, 121);
    ok(req(&mut n, "job_ready", "demo", &t.lead.1, json!({"job": job, "reason": "Expired worker lease", "expired": true})));
    let next = ok(req(&mut n, "register", "demo", &t.lead.1, json!({"model": "other-model", "harness": "pi", "session": "replacement"})));
    let token = next["token"].as_str().unwrap();
    let model = ok(req(&mut n, "lease_acquire", "demo", token,
        json!({"resources": [{"type": "model_slot", "model": "other-model"}], "ttl_s": 5000})));
    let allocated = ok(req(&mut n, "job_assign", "demo", &t.lead.1,
        json!({"job": job, "worker": next["name"], "lease": model["id"], "capabilities": ["coding"]})));
    ok(req(&mut n, "job_claim", "demo", token, json!({"job": job, "assign": allocated["allocation_id"]})));
    assert_eq!(code(&req(&mut n, "job_admit", "demo", &t.kid.1, json!({"job": entry}))), "denied");
    let admitted = ok(req(&mut n, "job_admit", "demo", token, json!({"job": entry})));
    assert_eq!(admitted["worker"], next["name"]);
    assert_eq!(admitted["lease"]["allocation_id"], allocated["allocation_id"]);
    assert_ne!(admitted["lease"]["allocation_id"], allocation);
}

#[test]
fn a_session_that_is_nothing_to_a_job_changes_none_of_it_and_its_maker_and_the_person_are_not_turned_away() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({"source_key": "hand"})));
    let me = person_token(&mut n, "demo", "the-person");
    for (method, extra) in [
        ("job_assign", json!({"worker": t.kid.0, "lease": t.model, "capabilities": ["coding"]})),
        ("job_block", json!({"reason": "x"})),
        ("job_ready", json!({"reason": "x"})),
        ("job_scope", json!({"scope": {}})),
        ("job_record", json!({"kind": "allocation", "rid": "r", "record": {}})),
        ("job_complete", json!({"landed": "abc"})),
    ] {
        let mut asked = extra.clone();
        asked["job"] = json!(job);
        let stranger = req(&mut n, method, "demo", &t.other.1, asked.clone());
        assert_eq!(code(&stranger), "denied", "{method}: {stranger}");
        assert!(stranger["error"]["message"].as_str().unwrap().contains("only the job's worker"), "{method}: {stranger}");
        for who in [&t.lead.1, &me] {
            let reply = req(&mut n, method, "demo", who, asked.clone());
            let turned_away = reply["error"]["message"].as_str().is_some_and(|m| m.contains("only the job's worker"));
            assert!(!turned_away, "{method} is not refused for what the session is to the job: {reply}");
        }
    }
}

#[test]
fn the_parent_of_a_worker_a_job_was_allocated_to_changes_it_though_another_made_it() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let me = person_token(&mut n, "demo", "the-person");
    let job = id_of(make(&mut n, &me, json!({"source_key": "given"})));
    assign(&mut n, &t, &job);
    for (method, extra) in [
        ("job_scope", json!({"scope": {"state": "reserved"}})),
        ("job_record", json!({"kind": "allocation", "rid": "r", "record": {}})),
    ] {
        let mut asked = extra.clone();
        asked["job"] = json!(job);
        let reply = req(&mut n, method, "demo", &t.lead.1, asked.clone());
        assert!(reply["error"].is_null(), "{method}: the worker's parent is refused for a job it allocated: {reply}");
        let stranger = req(&mut n, method, "demo", &t.other.1, asked);
        assert_eq!(code(&stranger), "denied", "{method}: {stranger}");
    }
}
