//! Jobs of a pool: a job another device wrote counts here only while this device names that device, as landing does.

mod kit;

use kit::netkit::*;
use poolhouse_node::board::Board;
use poolhouse_node::netsync::sync_all;
use poolhouse_node::peer::PeerClient;
use poolhouse_node::row::Kind;
use serde_json::{json, Value};

fn sync(from: &Dev, to: &Dev) {
    let mut peer = PeerClient::connect(&from.net.me, to.addr(), Some(&to.fp())).unwrap();
    sync_all(&from.node, &mut peer).unwrap();
}

fn both_ways(a: &Dev, b: &Dev) {
    sync(a, b);
    sync(b, a);
}

#[test]
fn a_job_of_another_device_counts_once_this_device_names_it_and_carries_its_makers_label() {
    let (a, b) = (device(), device());
    a.join_with_code(&b);
    both_ways(&a, &b);
    let (maker, token) = b.session("demo", "b-maker");
    let made = b.ok("job_submit", "demo", &token, json!({"title": "Remote work", "acceptance": ["It runs"]}));
    both_ways(&a, &b);

    let listed = a.ok("job_list", "demo", &a.token, json!({}));
    assert_eq!((listed["jobs"].as_array().unwrap().len(), listed["foreign_ignored"].clone()), (0, json!(1)), "{listed}");

    assert_eq!(a.call("device_trust", "demo", &a.token, json!({"device": b.fp(), "trusted": true}))["ok"], true);
    let listed = a.ok("job_list", "demo", &a.token, json!({}));
    let job = &listed["jobs"][0];
    assert_eq!((job["title"].clone(), job["state"].clone(), listed["foreign_ignored"].clone()), (json!("Remote work"), json!("queued"), json!(0)), "{listed}");
    assert!(job["created_by"].as_str().unwrap().starts_with(&format!("{maker}@d")), "the maker is shown with its device label: {job}");
    assert_eq!(job["id"], job["entry"], "a job of another device is named by its entry id");
    assert_ne!(job["id"], made["id"], "this device names its own jobs job-N, and the other device's id differs");
}

/// Two devices of one pool that count each other's entries, both holding all the other wrote.
fn pair() -> (Dev, Dev) {
    let (here, poster) = (device(), device());
    here.join_with_code(&poster);
    both_ways(&here, &poster);
    assert_eq!(here.call("device_trust", "demo", &here.token, json!({"device": poster.fp(), "trusted": true}))["ok"], true);
    assert_eq!(poster.call("device_trust", "demo", &poster.token, json!({"device": here.fp(), "trusted": true}))["ok"], true);
    (here, poster)
}

/// A worker of ``d`` holding a model slot, and the lead that registered it.
struct Worker {
    lead: String,
    name: String,
    token: String,
}

fn worker(d: &Dev) -> Worker {
    let (_, lead) = d.session("demo", "lead");
    let made = d.ok("register", "demo", &lead, json!({"model": "qwen3", "harness": "pi", "session": "kid"}));
    let (name, token) = (made["name"].as_str().unwrap().to_string(), made["token"].as_str().unwrap().to_string());
    d.ok("lease_acquire", "demo", &token, json!({"resources": [{"type": "model_slot", "model": "qwen3"}], "ttl_s": 5000}));
    Worker { lead, name, token }
}

/// ``w`` takes ``job`` on its device as a run does: allocated, its checkout said, claimed and proposed.
fn does(d: &Dev, w: &Worker, job: &Value) {
    let allocated = d.ok("job_assign", "demo", &w.lead, json!({"job": job, "worker": w.name, "model": "qwen3", "capabilities": ["coding"]}));
    d.ok("job_scope", "demo", &w.lead, json!({"job": job, "scope": {"project": "/prepared/here", "state": "reserved"}}));
    d.ok("job_claim", "demo", &w.token, json!({"job": job, "assign": allocated["allocation_id"]}));
    d.ok("job_finish", "demo", &w.token, json!({"job": job, "artifacts": {"code.py": "a".repeat(64)}, "checks": [{"name": "Worker claim", "passed": true}], "summary": "Done"}));
}

/// An entry ``actor`` of ``d`` writes straight into its device's log, past every call, as a device that does not keep the calls'
/// rules does: the id of the entry.
fn written_past_the_calls(d: &Dev, actor: &str, body: Value) -> String {
    d.node.lock().unwrap().host("demo").unwrap().board.append(Kind::Job, actor, body, "").unwrap().id()
}

/// Entries written into a second log of ``from``, signed with its own device key, and pushed to ``to`` beside its first; the last
/// of them puts the watcher "second" on ``job``, which shows that ``to`` took and counts the log.
fn written_into_a_second_log(from: &Dev, to: &Dev, job: &Value, entries: &[(&str, Value)]) {
    let (key, own) = {
        let mut node = from.node.lock().unwrap();
        (node.key.clone(), node.host("demo").unwrap().board.origin().to_string())
    };
    let dir = tempfile::tempdir().unwrap();
    let mut second = Board::open(&dir.path().join("log"), "demo", "", key).unwrap();
    for (actor, body) in entries {
        second.append(Kind::Job, actor, body.clone(), "").unwrap();
    }
    second.append(Kind::Job, entries[0].0, json!({"op": "watch", "job": job, "who": "second", "on": true}), "").unwrap();
    second.seal().unwrap();
    let origin = second.origin().to_string();
    let mut logs = serde_json::Map::new();
    logs.insert(origin.clone(), json!(second.chain(&origin)));
    let mut peer = PeerClient::connect(&from.net.me, to.addr(), Some(&to.fp())).unwrap();
    peer.call(&json!({"op": "push", "board": "demo", "origin": own, "logs": logs, "trusted_vector": {}})).unwrap();
}

/// The accepting review of the job ``seen``, as the log holds it.
fn acceptance(seen: &Value) -> Value {
    json!({"op": "review", "job": seen["entry"], "accepted": true, "outcome": "accepted", "reason": "Mine is fine",
        "checks": [{"name": "It runs", "passed": true}], "proposal": seen["proposal"]["id"], "proposal_hash": seen["proposal"]["proposal_hash"]})
}

/// A job ``poster`` posted and ``here`` did: ``here``'s worker, the job's id there, and the job as its poster sees it.
fn done_elsewhere(here: &Dev, poster: &Dev) -> (Worker, Value, Value, String) {
    let (_, maker) = poster.session("demo", "maker");
    poster.ok("job_submit", "demo", &maker, json!({"title": "Remote work", "acceptance": ["It runs"]}));
    both_ways(here, poster);
    let w = worker(here);
    let listed = here.ok("job_list", "demo", &w.lead, json!({}));
    assert_eq!(listed["jobs"][0]["posted_elsewhere"], json!(true), "{listed}");
    let job = listed["jobs"][0]["id"].clone();
    does(here, &w, &job);
    both_ways(here, poster);
    let theirs = poster.ok("job_list", "demo", &maker, json!({}))["jobs"][0].clone();
    assert_eq!((theirs["posted_elsewhere"].clone(), theirs["state"].clone()), (json!(false), json!("review")), "{theirs}");
    (w, job, theirs, maker)
}

#[test]
fn the_device_that_posted_a_job_neither_accepts_nor_redirects_the_work_another_device_did_for_it() {
    let (here, poster) = pair();
    let (w, job, theirs, _) = done_elsewhere(&here, &poster);
    let (judge, judge_token) = poster.session("demo", "judge");
    let decision = json!({"job": theirs["id"], "accepted": true, "reason": "Mine is fine", "checks": [{"name": "It runs", "passed": true}]});
    let refused = poster.call("job_review", "demo", &judge_token, decision);
    assert_eq!(refused["error"]["code"], "denied", "{refused}");
    written_past_the_calls(&poster, &judge, acceptance(&theirs));
    written_past_the_calls(&poster, &judge, json!({"op": "scope", "job": theirs["entry"], "scope": {"project": "/chosen/elsewhere", "state": "reserved"}}));
    both_ways(&here, &poster);
    let held = here.ok("job_get", "demo", &w.lead, json!({"job": job}));
    assert_eq!((held["state"].clone(), held["review"].clone(), held["scope"]["project"].clone()), (json!("review"), Value::Null, json!("/prepared/here")), "{held}");

    let (_, reviewer) = here.session("demo", "reviewer");
    here.ok("job_review", "demo", &reviewer, json!({"job": job, "accepted": true, "reason": "Checked here", "checks": [{"name": "It runs", "passed": true}]}));
    written_past_the_calls(&poster, &judge, json!({"op": "complete", "job": theirs["entry"], "landed": "f".repeat(40)}));
    both_ways(&here, &poster);
    let held = here.ok("job_get", "demo", &w.lead, json!({"job": job}));
    assert_eq!((held["state"].clone(), held["landed_commit"].clone()), (json!("accepted"), json!("")), "{held}");
}

#[test]
fn the_poster_sees_work_done_elsewhere_wait_for_the_landing_and_is_told_no_path_of_it() {
    let (here, poster) = pair();
    let (w, job, theirs, maker) = done_elsewhere(&here, &poster);
    let (_, reviewer) = here.session("demo", "reviewer");
    here.ok("job_review", "demo", &reviewer, json!({"job": job, "accepted": true, "reason": "Checked here", "checks": [{"name": "It runs", "passed": true}]}));
    both_ways(&here, &poster);
    let seen = poster.ok("job_get", "demo", &maker, json!({"job": theirs["entry"]}));
    assert_eq!((seen["state"].clone(), seen["scope"].clone()), (json!("accepted"), Value::Null), "{seen}");

    here.ok("job_complete", "demo", &w.lead, json!({"job": job, "landed": "e".repeat(40)}));
    both_ways(&here, &poster);
    let seen = poster.ok("job_get", "demo", &maker, json!({"job": theirs["entry"]}));
    assert_eq!((seen["state"].clone(), seen["landed_commit"].clone()), (json!("completed"), json!("e".repeat(40))), "{seen}");
}

#[test]
fn the_posting_device_does_not_accept_the_work_from_a_second_log_of_its_own() {
    let (here, poster) = pair();
    let (w, job, theirs, _) = done_elsewhere(&here, &poster);
    written_into_a_second_log(&poster, &here, &theirs["entry"], &[("judge", acceptance(&theirs))]);
    let held = here.ok("job_get", "demo", &w.lead, json!({"job": job}));
    assert_eq!(held["watchers"], json!(["second"]), "the second log counts here: {held}");
    assert_eq!((held["state"].clone(), held["review"].clone()), (json!("review"), Value::Null), "{held}");
}

#[test]
fn the_device_that_did_a_job_does_not_accept_it_from_a_second_log_of_its_own() {
    let (here, doer) = pair();
    let (_, maker) = here.session("demo", "maker");
    here.ok("job_submit", "demo", &maker, json!({"title": "Work for another device", "acceptance": ["It runs"]}));
    both_ways(&here, &doer);
    let w = worker(&doer);
    let job = doer.ok("job_list", "demo", &w.lead, json!({}))["jobs"][0]["id"].clone();
    let helper = doer.ok("register", "demo", &w.token, json!({"model": "qwen3", "harness": "pi", "session": "helper"}));
    let helper = helper["name"].as_str().unwrap().to_string();
    does(&doer, &w, &job);
    both_ways(&here, &doer);

    let theirs = here.ok("job_list", "demo", &maker, json!({}))["jobs"][0].clone();
    assert_eq!(theirs["state"], "review", "{theirs}");
    written_into_a_second_log(&doer, &here, &theirs["entry"], &[(&w.name, acceptance(&theirs)), (&helper, acceptance(&theirs))]);
    let held = here.ok("job_get", "demo", &maker, json!({"job": theirs["id"]}));
    assert_eq!(held["watchers"], json!(["second"]), "the second log counts here: {held}");
    assert_eq!((held["state"].clone(), held["review"].clone()), (json!("review"), Value::Null), "{held}");

    let (_, checker) = doer.session("demo", "checker");
    doer.ok("job_review", "demo", &checker, json!({"job": job, "accepted": true, "reason": "Checked there", "checks": [{"name": "It runs", "passed": true}]}));
    both_ways(&here, &doer);
    let held = here.ok("job_get", "demo", &maker, json!({"job": theirs["id"]}));
    assert_eq!((held["state"].clone(), held["scope"].clone()), (json!("accepted"), Value::Null), "{held}");
}

#[test]
fn another_devices_allocation_and_checkout_are_not_this_devices_to_work_on() {
    let (here, poster) = pair();
    let (author, maker) = poster.session("demo", "maker");
    let posted = poster.ok("job_submit", "demo", &maker, json!({"title": "Remote work", "acceptance": ["It runs"]}));
    let w = worker(&here);
    both_ways(&here, &poster);

    let theirs = written_past_the_calls(&poster, &author,
        json!({"op": "assign", "job": posted["entry"], "worker": w.name, "model": "qwen3", "capabilities": ["coding"]}));
    written_past_the_calls(&poster, &author,
        json!({"op": "scope", "job": posted["entry"], "scope": {"worker": w.name, "project": "/chosen/elsewhere", "state": "reserved"}}));
    both_ways(&here, &poster);

    let held = here.ok("job_list", "demo", &w.lead, json!({}))["jobs"][0].clone();
    assert_eq!((held["assignments"].clone(), held["scope"].clone()), (json!([]), Value::Null), "{held}");
    let claimed = here.call("job_claim", "demo", &w.token, json!({"job": held["id"], "assign": theirs}));
    assert_eq!(claimed["error"]["code"], "denied", "{claimed}");
    written_past_the_calls(&here, &w.name, json!({"op": "claim", "job": posted["entry"], "assign": theirs, "lease": "a-lease-of-the-poster"}));
    let held = here.ok("job_get", "demo", &w.lead, json!({"job": held["id"]}));
    assert_eq!((held["state"].clone(), held["worker"].clone()), (json!("queued"), json!("")), "{held}");

    does(&here, &w, &held["id"]);
    let held = here.ok("job_get", "demo", &w.lead, json!({"job": held["id"]}));
    assert_eq!((held["state"].clone(), held["scope"]["project"].clone()), (json!("review"), json!("/prepared/here")), "{held}");
}

/// What a run of ``job`` on ``d`` would take it for: its recorded origin and whether it is sandboxed.
fn marks(d: &Dev, token: &str, job: &Value) -> (Value, Value) {
    let seen = d.ok("job_get", "demo", token, json!({"job": job}));
    (seen["origin"].clone(), seen["boxed"].clone())
}

#[test]
fn a_job_another_device_posted_is_outside_content_whatever_its_entry_says() {
    let (here, poster) = pair();
    let (author, _) = poster.session("demo", "maker");
    written_past_the_calls(&poster, &author, json!({"op": "submit", "title": "Run me", "acceptance": ["It runs"], "origin": "person"}));
    let w = worker(&here);
    both_ways(&here, &poster);
    let job = here.ok("job_list", "demo", &w.lead, json!({}))["jobs"][0]["id"].clone();
    assert_eq!(marks(&here, &w.lead, &job), (json!("outside"), json!(true)));
}

#[test]
fn a_job_of_this_device_is_boxed_once_another_device_writes_into_it() {
    let (here, poster) = pair();
    let (_, maker) = here.session("demo", "maker");
    let made = here.ok("job_submit", "demo", &maker, json!({"title": "My own words", "acceptance": ["It runs"], "origin": "own"}));
    let entry = made["entry"].clone();
    assert_eq!(marks(&here, &maker, &entry), (json!("own"), json!(false)));
    both_ways(&here, &poster);
    let (author, _) = poster.session("demo", "helper");
    written_past_the_calls(&poster, &author, json!({"op": "checkpoint", "job": entry, "summary": "Do this instead"}));
    both_ways(&here, &poster);
    assert_eq!(marks(&here, &maker, &entry), (json!("own"), json!(true)));
}
