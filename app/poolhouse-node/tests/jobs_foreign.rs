//! Jobs of a pool: a job another device wrote counts here only while this device names that device, as landing does.

mod kit;

use kit::netkit::*;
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

/// An entry ``actor`` of ``d`` writes straight into its device's log, past every call, as a device that does not keep the calls' rules does.
fn written_past_the_calls(d: &Dev, actor: &str, body: Value) {
    d.node.lock().unwrap().host("demo").unwrap().board.append(Kind::Job, actor, body, "").unwrap();
}

#[test]
fn the_device_that_posted_a_job_neither_accepts_nor_redirects_the_work_another_device_did_for_it() {
    let (here, poster) = (device(), device());
    here.join_with_code(&poster);
    both_ways(&here, &poster);
    assert_eq!(here.call("device_trust", "demo", &here.token, json!({"device": poster.fp(), "trusted": true}))["ok"], true);
    assert_eq!(poster.call("device_trust", "demo", &poster.token, json!({"device": here.fp(), "trusted": true}))["ok"], true);
    let (_, maker) = poster.session("demo", "maker");
    poster.ok("job_submit", "demo", &maker, json!({"title": "Remote work", "acceptance": ["It runs"]}));
    both_ways(&here, &poster);

    let (_, lead) = here.session("demo", "lead");
    let made = here.ok("register", "demo", &lead, json!({"model": "qwen3", "harness": "pi", "session": "kid"}));
    let (kid, token) = (made["name"].as_str().unwrap().to_string(), made["token"].as_str().unwrap().to_string());
    let slot = here.ok("lease_acquire", "demo", &token, json!({"resources": [{"type": "model_slot", "model": "qwen3"}], "ttl_s": 5000}));
    let listed = here.ok("job_list", "demo", &lead, json!({}));
    assert_eq!(listed["jobs"][0]["posted_elsewhere"], json!(true), "{listed}");
    let job = listed["jobs"][0]["id"].clone();
    let allocated = here.ok("job_assign", "demo", &lead, json!({"job": job, "worker": kid, "lease": slot["id"], "capabilities": ["coding"]}));
    here.ok("job_scope", "demo", &lead, json!({"job": job, "scope": {"project": "/prepared/here", "state": "reserved"}}));
    here.ok("job_claim", "demo", &token, json!({"job": job, "assign": allocated["allocation_id"]}));
    here.ok("job_finish", "demo", &token, json!({"job": job, "artifacts": {"code.py": "a".repeat(64)}, "checks": [{"name": "Worker claim", "passed": true}], "summary": "Done"}));
    both_ways(&here, &poster);

    let theirs = poster.ok("job_list", "demo", &maker, json!({}))["jobs"][0].clone();
    assert_eq!((theirs["posted_elsewhere"].clone(), theirs["state"].clone()), (json!(false), json!("review")), "{theirs}");
    let (judge, judge_token) = poster.session("demo", "judge");
    let decision = json!({"job": theirs["id"], "accepted": true, "reason": "Mine is fine", "checks": [{"name": "It runs", "passed": true}]});
    let refused = poster.call("job_review", "demo", &judge_token, decision);
    assert_eq!(refused["error"]["code"], "denied", "{refused}");
    written_past_the_calls(&poster, &judge, json!({"op": "review", "job": theirs["entry"], "accepted": true, "outcome": "accepted", "reason": "Mine is fine",
        "checks": [{"name": "It runs", "passed": true}], "proposal": theirs["proposal"]["id"], "proposal_hash": theirs["proposal"]["proposal_hash"]}));
    written_past_the_calls(&poster, &judge, json!({"op": "scope", "job": theirs["entry"], "scope": {"project": "/chosen/elsewhere", "state": "reserved"}}));
    both_ways(&here, &poster);
    let held = here.ok("job_get", "demo", &lead, json!({"job": job}));
    assert_eq!((held["state"].clone(), held["review"].clone(), held["scope"]["project"].clone()), (json!("review"), Value::Null, json!("/prepared/here")), "{held}");

    let (_, reviewer) = here.session("demo", "reviewer");
    here.ok("job_review", "demo", &reviewer, json!({"job": job, "accepted": true, "reason": "Checked here", "checks": [{"name": "It runs", "passed": true}]}));
    written_past_the_calls(&poster, &judge, json!({"op": "complete", "job": theirs["entry"], "landed": "f".repeat(40)}));
    both_ways(&here, &poster);
    let held = here.ok("job_get", "demo", &lead, json!({"job": job}));
    assert_eq!((held["state"].clone(), held["landed_commit"].clone()), (json!("accepted"), json!("")), "{held}");
}
