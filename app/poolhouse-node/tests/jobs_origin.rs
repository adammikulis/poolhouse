//! What a run of a job takes unboxed, and who says so: the origin the node records from what the submitter may claim, who may
//! resume a job or set its checkout, and which review entries count.

mod kit;

use kit::jobs::*;
use kit::*;
use poolhouse_node::node::Node;
use poolhouse_node::row::Kind;
use serde_json::{json, Value};
use tempfile::tempdir;

/// The recorded origin of ``job`` and whether a run of it is sandboxed.
fn marks(n: &mut Node, token: &str, job: &str) -> (Value, Value) {
    let seen = get(n, token, job);
    (seen["origin"].clone(), seen["boxed"].clone())
}

#[test]
fn a_job_is_boxed_unless_the_person_or_a_main_session_says_its_words_are_its_own() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let me = person_token(&mut n, "demo", "the-person");
    let plain = id_of(make(&mut n, &t.lead.1, json!({})));
    assert_eq!(marks(&mut n, &t.lead.1, &plain), (json!("outside"), json!(true)));
    for (token, recorded) in [(&t.lead.1, "own"), (&me, "person")] {
        let job = id_of(make(&mut n, token, json!({"origin": "own"})));
        assert_eq!(marks(&mut n, token, &job), (json!(recorded), json!(false)));
    }
    let refused = make(&mut n, &t.kid.1, json!({"origin": "own"}));
    assert_eq!(code(&refused), "denied", "a session another started claims no words as its own: {refused}");
    let quoted = id_of(make(&mut n, &t.kid.1, json!({})));
    assert_eq!(marks(&mut n, &t.lead.1, &quoted), (json!("outside"), json!(true)));
    for claimed in ["person", "local"] {
        assert_eq!(code(&make(&mut n, &t.lead.1, json!({"origin": claimed}))), "invalid", "{claimed}");
    }
    id_of(make(&mut n, &t.lead.1, json!({"source_key": "issue-4"})));
    assert_eq!(code(&make(&mut n, &t.lead.1, json!({"source_key": "issue-4", "origin": "own"}))), "invalid", "a key's job is not posted again as its maker's own words");
}

#[test]
fn a_job_run_by_a_worker_its_maker_did_not_start_is_boxed() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let theirs = child(&mut n, &t.other.1, "their-worker");
    holds(&mut n, &theirs.1, "gemma");
    let mine = id_of(make(&mut n, &t.lead.1, json!({"origin": "own"})));
    let given = id_of(make(&mut n, &t.lead.1, json!({"origin": "own"})));
    let a = assign(&mut n, &t, &mine);
    ok(claim(&mut n, &t, &mine, &a));
    assert_eq!(marks(&mut n, &t.lead.1, &mine), (json!("own"), json!(false)));
    let b = assigned_on(&mut n, &t.lead.1, &theirs.0, "gemma", &given);
    ok(req(&mut n, "job_claim", "demo", &theirs.1, json!({"job": given, "assign": b})));
    assert_eq!(marks(&mut n, &t.lead.1, &given), (json!("own"), json!(true)));
}

#[test]
fn only_the_jobs_maker_the_workers_parent_or_the_person_resume_it() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({"reviewers": [t.other.0]})));
    let a = assign(&mut n, &t, &job);
    ok(claim(&mut n, &t, &job, &a));
    ok(req(&mut n, "job_block", "demo", &t.kid.1, json!({"job": job, "reason": "Waiting"})));
    for token in [&t.kid.1, &t.other.1] {
        let reply = req(&mut n, "job_ready", "demo", token, json!({"job": job, "reason": "Go on"}));
        assert_eq!(code(&reply), "denied", "the worker and a reviewer resume no job: {reply}");
    }
    assert_eq!(get(&mut n, &t.lead.1, &job)["state"], json!("blocked"));
    ok(req(&mut n, "job_ready", "demo", &t.lead.1, json!({"job": job, "reason": "Go on"})));
}

#[test]
fn the_worker_marks_its_checkout_active_and_does_not_choose_it() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({"reviewers": [t.other.0]})));
    let a = assign(&mut n, &t, &job);
    ok(req(&mut n, "job_scope", "demo", &t.lead.1, json!({"job": job, "scope": {"project": "/prepared", "state": "reserved"}})));
    ok(claim(&mut n, &t, &job, &a));
    for (token, scope) in [
        (&t.kid.1, json!({"project": "/elsewhere", "state": "active"})),
        (&t.kid.1, json!({"project": "/prepared", "state": "cleaned"})),
        (&t.other.1, json!({"project": "/prepared", "state": "active"})),
    ] {
        let reply = req(&mut n, "job_scope", "demo", token, json!({"job": job, "scope": scope}));
        assert_eq!(code(&reply), "denied", "{reply}");
    }
    ok(req(&mut n, "job_scope", "demo", &t.kid.1, json!({"job": job, "scope": {"project": "/prepared", "state": "active"}})));
    assert_eq!(get(&mut n, &t.lead.1, &job)["scope"], json!({"project": "/prepared", "state": "active"}));
    ok(req(&mut n, "job_scope", "demo", &t.lead.1, json!({"job": job, "scope": {"project": "/prepared", "state": "cleaned"}})));
}

#[test]
fn neither_the_worker_nor_a_reviewer_records_the_landing_of_a_job() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = id_of(make(&mut n, &t.lead.1, json!({"reviewers": [t.other.0]})));
    let a = assign(&mut n, &t, &job);
    ok(req(&mut n, "job_scope", "demo", &t.lead.1, json!({"job": job, "scope": {"state": "reserved"}})));
    ok(claim(&mut n, &t, &job, &a));
    finish(&mut n, &t, &job);
    ok(judge(&mut n, &t.other.1, &job, accepted()));
    for token in [&t.kid.1, &t.other.1] {
        let reply = req(&mut n, "job_complete", "demo", token, json!({"job": job, "landed": "f".repeat(40)}));
        assert_eq!(code(&reply), "denied", "{reply}");
    }
    ok(req(&mut n, "job_complete", "demo", &t.lead.1, json!({"job": job, "landed": "f".repeat(40)})));
    assert_eq!(get(&mut n, &t.lead.1, &job)["state"], json!("completed"));
}

#[test]
fn a_review_entry_whose_checks_do_not_carry_its_verdict_is_not_a_review() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let t = team(&mut n);
    let job = proposed(&mut n, &t, "verdict");
    let held = get(&mut n, &t.lead.1, &job);
    let passed = json!([{"name": "Replay passes", "passed": true}]);
    for (outcome, checks) in [("accepted", json!([{"name": "Replay passes", "passed": false}])), ("accepted", json!([])),
                              ("accepted", json!([{"name": "Another thing", "passed": true}])), ("rejected", passed.clone())] {
        let body = json!({"op": "review", "job": held["entry"], "accepted": true, "outcome": outcome, "reason": "I say so", "checks": checks,
            "proposal": held["proposal"]["id"], "proposal_hash": held["proposal"]["proposal_hash"]});
        n.host("demo").unwrap().board.append(Kind::Job, &t.other.0, body, "").unwrap();
        assert_eq!(get(&mut n, &t.lead.1, &job)["state"], json!("review"), "{outcome}");
    }
    ok(judge(&mut n, &t.other.1, &job, accepted()));
    assert_eq!(get(&mut n, &t.lead.1, &job)["state"], json!("completed"));
}
