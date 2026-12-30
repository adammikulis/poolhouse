//! Two real `poolhouse-node` processes on one machine, each with its own state directory, find each
//! other by the signed beacon, one chooses the `open` pool it hears and the other shares a board with it. Nothing here is in-process.

mod kit;

use std::net::UdpSocket;
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::Duration;

use kit::netkit::eventually;
use kit::short_dir;
use poolhouse_node::client::Client;
use serde_json::{json, Value};
use tempfile::TempDir;

const BIN: &str = env!("CARGO_BIN_EXE_poolhouse-node");

struct Proc {
    child: Child,
    dir: TempDir,
    token: String,
}

impl Proc {
    fn start(args: &[String], session: &str) -> Proc {
        let dir = short_dir();
        let log = std::fs::File::create(dir.path().join("out.log")).unwrap();
        kit::govnode::plant_phone_person(&dir.path().join("s"));
        let child = Command::new(BIN).arg("run").arg("--state").arg(dir.path().join("s")).args(args)
            .stdin(Stdio::null()).stdout(log.try_clone().unwrap()).stderr(log).spawn().unwrap();
        let mut p = Proc { child, dir, token: String::new() };
        eventually("the node to answer", 15, || Client::connect(&p.state()).is_ok());
        // The rig's session is the person's: which devices get the boards and who governs a pool are what only a person does.
        let proof = kit::proof_in(&p.state());
        let made = p.call("register_person", "demo", "", json!({"session": session, "proof": proof}));
        p.token = made["token"].as_str().unwrap().into();
        kit::grants::allow_process(&p.state(), "demo", &p.token, made["name"].as_str().unwrap(), &[]);
        p
    }

    fn state(&self) -> PathBuf {
        self.dir.path().join("s")
    }

    fn call(&self, method: &str, board: &str, token: &str, params: Value) -> Value {
        Client::connect(&self.state()).unwrap().call(method, board, token, params).unwrap_or_else(|e| panic!("{method}: {e}"))
    }

    fn status(&self) -> Value {
        self.call("pool_status", "", "", json!({}))
    }

    fn member(&self, fp: &str) -> Option<Value> {
        self.status()["members"].as_array().unwrap().iter().find(|m| m["fingerprint"] == fp && m["status"] == "active").cloned()
    }

    fn say(&self, text: &str) {
        self.call("post", "demo", &self.token, json!({"kind": "message", "fields": {"type": "status", "body": text}}));
    }

    fn texts(&self) -> Vec<String> {
        let r = self.call("read", "demo", &self.token, json!({"limit": 1000}));
        let mut t: Vec<String> = r["entries"].as_array().unwrap().iter().filter(|e| e["kind"] == "message").map(|e| e["fields"]["body"].as_str().unwrap().to_string()).collect();
        t.sort();
        t
    }
}

impl Drop for Proc {
    fn drop(&mut self) {
        let _ = Client::connect(&self.state()).and_then(|mut c| c.call("shutdown", "demo", &self.token, json!({})));
        std::thread::sleep(Duration::from_millis(200));
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn free_udp() -> u16 {
    UdpSocket::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port()
}

fn loopback_args(bind: u16, to: u16) -> Vec<String> {
    ["--listen", "127.0.0.1:0", "--beacon-bind", &format!("127.0.0.1:{bind}"), "--beacon-send", &format!("127.0.0.1:{to}"),
     "--advertise", "127.0.0.1", "--allow-loopback", "--sync-ms", "300", "--no-project"].iter().map(|s| s.to_string()).collect()
}

fn converge(a: &Proc, b: &Proc) {
    let (fa, fb) = (a.status()["fingerprint"].as_str().unwrap().to_string(), b.status()["fingerprint"].as_str().unwrap().to_string());
    eventually("both processes to list each other as active members", 30, || a.member(&fb).is_some() && b.member(&fa).is_some());
    assert_eq!(a.status()["pool"], b.status()["pool"], "one pool");
    let by = [a.member(&fb).unwrap()["by"].clone(), b.member(&fa).unwrap()["by"].clone()];
    assert!(by.contains(&json!("open")), "the enrolment is recorded as one without a code: {by:?}");
    // the one without a code is a guest: it reads the board it is given, and what it writes is not taken
    let (host, guest) = if a.member(&fb).unwrap()["role"] == "guest" { (a, b) } else { (b, a) };
    eventually("the guest to read the board", 30, || guest.texts() == vec!["from a", "from b"]);
    assert_eq!(host.texts().len(), 1, "a guest posts nothing: {:?}", host.texts());
}

/// Found a pool of the test person's key on ``p``, which has no signer: the key signs outside the node.
fn found(p: &Proc, policy: poolhouse_node::membership::Policy) {
    kit::govnode::found_remote(&mut |m, params| p.call(m, "", &p.token, params), &kit::govnode::cert_of(&p.state()), policy, &[]);
}

/// ``b`` lists the open pool of ``a``, joins it when that is chosen, ``a`` then shares its boards with it, and ``b`` shares its `demo`.
fn choose_and_share(a: &Proc, b: &Proc) {
    let (fa, fb) = (a.status()["fingerprint"].as_str().unwrap().to_string(), b.status()["fingerprint"].as_str().unwrap().to_string());
    let mut heard = Value::Null;
    eventually("b to list the pool it hears", 30, || {
        heard = b.status()["nearby"].as_array().and_then(|all| all.iter().find(|p| p["fingerprint"] == fa.as_str()).cloned()).unwrap_or(Value::Null);
        !heard.is_null()
    });
    assert_eq!(b.status()["pool"], "", "hearing a pool joins nothing");
    b.call("join_pool", "", &b.token, json!({"host": heard["host"], "port": heard["port"], "fingerprint": fa}));
    kit::govnode::approve_process(&a.state(), "demo", &a.token, &["board_share"]);
    a.call("board_share", "", &a.token, json!({"device": fb, "shared": true}));
    eventually("b to list a as an active member", 30, || b.member(&fa).is_some());
    b.call("board_share", "", &b.token, json!({"device": fa, "board": "demo", "shared": true}));
}

#[test]
fn a_process_in_no_pool_lists_an_open_pool_by_unicast_beacon_joins_the_one_chosen_and_converges() {
    let (pa, pb) = (free_udp(), free_udp());
    let a = Proc::start(&loopback_args(pa, pb), "x");
    let b = Proc::start(&loopback_args(pb, pa), "y");
    a.say("from a");
    b.say("from b");
    found(&a, poolhouse_node::membership::Policy::Open);
    choose_and_share(&a, &b);
    converge(&a, &b);
}

#[test]
fn under_secure_two_processes_hear_each_other_and_enrol_nobody() {
    let (pa, pb) = (free_udp(), free_udp());
    let a = Proc::start(&loopback_args(pa, pb), "x");
    let b = Proc::start(&loopback_args(pb, pa), "y");
    found(&a, poolhouse_node::membership::Policy::Secure);
    std::thread::sleep(Duration::from_millis(2500));
    let fb = b.status()["fingerprint"].as_str().unwrap().to_string();
    assert!(a.member(&fb).is_none() && b.member(&a.status()["fingerprint"].as_str().unwrap().to_string()).is_none());
    assert_eq!(b.status()["pool"], "", "b is still in no pool");
}

// ---- OPT-IN BELOW: every test after this line is #[ignore]d. They use the machine's network (every interface,
// multicast, broadcast) and so make macOS ask the person for permission; `loopback_only.rs` enforces the split.

/// The multicast code path (the group, the join, the sender's interface).
#[test]
#[ignore = "binds 0.0.0.0 and joins a multicast group: macOS asks the person for network permission; run only with --ignored, at the machine"]
fn two_processes_join_by_multicast_beacon_on_the_loopback_interface() {
    let beacon_port = free_udp();
    let args = || {
        ["--listen", "127.0.0.1:0", "--beacon-bind", &format!("0.0.0.0:{beacon_port}"), "--beacon-send", &format!("239.255.116.1:{beacon_port}"),
         "--multicast-if", "127.0.0.1", "--advertise", "127.0.0.1", "--allow-loopback", "--sync-ms", "300", "--no-project"].iter().map(|s| s.to_string()).collect::<Vec<_>>()
    };
    let a = Proc::start(&args(), "x");
    let b = Proc::start(&args(), "y");
    a.say("from a");
    b.say("from b");
    found(&a, poolhouse_node::membership::Policy::Open);
    choose_and_share(&a, &b);
    converge(&a, &b);
    assert!(a.status()["beacon_own"].as_u64().unwrap() > 0, "a node hears its own beacon on the group: {}", a.status());
}

