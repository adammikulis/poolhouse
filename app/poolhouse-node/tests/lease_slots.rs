//! A model slot holds as many runs as the served server has slots, whatever its name is spelled like and whatever the caller
//! asks, and a worker holds one only while it works.

mod kit;

use kit::jobs::*;
use kit::*;
use poolhouse_node::node::Node;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use tempfile::{tempdir, TempDir};

/// A node in the ``node`` folder of an account's state, the sessions ``a``, ``b`` and ``c`` on it, and the broker's record beside it.
struct Rig {
    _dir: TempDir,
    record: PathBuf,
    n: Node,
    who: [String; 3],
}

fn rig() -> Rig {
    let dir = tempdir().unwrap();
    let mut n = node(&dir.path().join("node"));
    let who = ["a", "b", "c"].map(|id| session(&mut n, "demo", id).1);
    Rig { record: dir.path().join("servers.json"), _dir: dir, n, who }
}

/// A server of the broker's record.
fn server(pid: u32, model: &str, parallel: u64) -> Value {
    json!({"port": 0, "model": model, "pid": pid, "pending": false, "owner_pid": pid, "parallel": parallel, "embedding": false})
}

fn serves(r: &Rig, servers: &[Value]) {
    let by_port: serde_json::Map<String, Value> = servers.iter().enumerate().map(|(i, s)| ((18080 + i).to_string(), s.clone())).collect();
    std::fs::write(&r.record, serde_json::to_vec(&by_port).unwrap()).unwrap();
}

/// Ask for a slot of ``model`` with what else ``slot`` names, waiting or not; the reply's state and id.
fn ask(r: &mut Rig, who: usize, model: &str, wait: bool) -> (String, String) {
    let token = r.who[who].clone();
    let got = ok(req(&mut r.n, "lease_acquire", "demo", &token, json!({"resources": [{"type": "model_slot", "model": model, "parallel": 9}], "wait": wait})));
    (got["state"].as_str().unwrap().into(), got["id"].as_str().unwrap_or("").into())
}

fn release(r: &mut Rig, who: usize, id: &str) {
    let token = r.who[who].clone();
    ok(req(&mut r.n, "lease_release", "demo", &token, json!({"id": id})));
}

fn state(r: &mut Rig, who: usize, id: &str) -> String {
    let token = r.who[who].clone();
    ok(req(&mut r.n, "lease_wait", "demo", &token, json!({"id": id, "timeout_ms": 0})))["state"].as_str().unwrap().into()
}

/// The process id of a process that has ended.
fn ended() -> u32 {
    #[cfg(unix)]
    let mut command = Command::new("true");
    #[cfg(windows)]
    let mut command = { let mut c = Command::new("cmd"); c.args(["/C", "exit"]); c };
    let mut child = command.stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
    let pid = child.id();
    child.wait().unwrap();
    pid
}

#[test]
fn a_model_slot_holds_as_many_runs_as_the_server_has_slots_whatever_the_caller_asks() {
    let mut r = rig();
    serves(&r, &[server(std::process::id(), "qwen-27b.gguf", 2)]);
    let (first, id) = ask(&mut r, 0, "qwen-27b.gguf", false);
    assert_eq!(first, "held");
    assert_eq!(ask(&mut r, 1, "qwen-27b.gguf", false).0, "held");
    assert_eq!(ask(&mut r, 2, "qwen-27b.gguf", false).0, "busy");
    release(&mut r, 0, &id);
    assert_eq!(ask(&mut r, 2, "qwen-27b.gguf", false).0, "held");
}

#[test]
fn every_spelling_of_a_model_shares_its_slots_and_its_queue() {
    let mut r = rig();
    let (first, id) = ask(&mut r, 0, "Owner/Qwen-GGUF", false);
    assert_eq!(first, "held");
    for spelled in ["hf:owner/qwen-gguf", "/models/owner_Qwen-GGUF_q4.gguf"] {
        assert_eq!(ask(&mut r, 1, spelled, false).0, "busy", "{spelled}");
    }
    let (state_b, waiting) = ask(&mut r, 1, "hf:owner/qwen-gguf", true);
    let (state_c, behind) = ask(&mut r, 2, "Owner/Qwen-GGUF", true);
    assert_eq!((state_b.as_str(), state_c.as_str()), ("queued", "queued"));
    assert_eq!(ask(&mut r, 2, "owner/another-GGUF", false).0, "held", "another model has its own slot");
    release(&mut r, 0, &id);
    assert_eq!((state(&mut r, 1, &waiting), state(&mut r, 2, &behind)), ("held".to_string(), "queued".to_string()));
}

#[test]
fn only_a_server_that_is_up_and_not_an_embedding_server_gives_slots() {
    let mut r = rig();
    let mut embedding = server(std::process::id(), "gemma.gguf", 8);
    embedding["embedding"] = json!(true);
    let mut starting = server(std::process::id(), "phi.gguf", 2);
    (starting["pid"], starting["pending"]) = (Value::Null, json!(true));
    serves(&r, &[server(ended(), "gemma.gguf", 8), embedding, starting]);
    assert_eq!(ask(&mut r, 0, "gemma.gguf", false).0, "held");
    assert_eq!(ask(&mut r, 1, "gemma.gguf", false).0, "busy");
    for who in [0, 1] {
        assert_eq!(ask(&mut r, who, "phi.gguf", false).0, "held", "a server still starting holds the slots its starter asked");
    }
    assert_eq!(ask(&mut r, 2, "phi.gguf", false).0, "busy");
}

#[test]
fn the_slot_of_a_servers_own_lease_is_one_holder_and_is_none_of_its_models_slots() {
    let mut r = rig();
    assert_eq!(ask(&mut r, 0, "serve:qwen.gguf@18080", false).0, "held");
    assert_eq!(ask(&mut r, 1, "qwen.gguf", false).0, "held", "the server's lease takes none of the slots it serves");
    assert_eq!(ask(&mut r, 2, "serve:qwen.gguf@18080", false).0, "busy");
    assert_eq!(ask(&mut r, 2, "serve:qwen.gguf@18081", false).0, "held");
}

#[test]
fn a_worker_is_allocated_a_job_while_it_holds_no_slot_and_claims_it_only_with_one() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let lead = session(&mut n, "demo", "lead");
    let kid = child(&mut n, &lead.1, "kid");
    let job = id_of(make(&mut n, &lead.1, json!({})));
    let allocation = assigned_on(&mut n, &lead.1, &kid.0, MODEL, &job);
    let claim = |n: &mut Node| req(n, "job_claim", "demo", &kid.1, json!({"job": job, "assign": allocation}));
    let refused = claim(&mut n);
    assert_eq!(code(&refused), "denied");
    assert!(refused["error"]["message"].as_str().unwrap().contains("holds no active lease"), "{refused}");
    holds(&mut n, &kid.1, MODEL);
    ok(claim(&mut n));
}
