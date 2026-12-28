//! The node reads the processes above whoever asks: the runner of an unattended agent, and what it starts, shares no board and reads no offer,
//! even with its lead's own token. The stand-ins are this test binary started with the runner's words, and one more process below it.

mod kit;

use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::Duration;

use kit::govnode::pool_of_three;
use kit::netkit::{eventually, Dev};
use poolhouse_node::lineage::Peer;
use serde_json::{json, Value};

const PIDFILE: &str = "POOLHOUSE_TEST_PIDFILE";
const LEAF: &str = "POOLHOUSE_TEST_LEAF";

/// Not a test of anything: what the test below starts. It starts one more of itself, which says its process id and waits for its input to close.
#[test]
fn stand_in() {
    let Some(file) = std::env::var_os(PIDFILE) else { return };
    if std::env::var_os(LEAF).is_none() {
        let status = Command::new(std::env::current_exe().unwrap()).args(["--exact", "stand_in"]).env(LEAF, "1").stdout(Stdio::null()).status().unwrap();
        assert!(status.success());
        return;
    }
    let part = Path::new(&file).with_extension("part");
    std::fs::write(&part, std::process::id().to_string()).unwrap();
    std::fs::rename(&part, &file).unwrap();
    std::io::copy(&mut std::io::stdin(), &mut std::io::sink()).unwrap();
}

/// A process whose command line holds ``-m module``, and the id of the process it started.
fn below(module: &str, dir: &Path) -> (Child, u32) {
    let file = dir.join(module);
    let child = Command::new(std::env::current_exe().unwrap()).args(["--exact", "stand_in", "--", "-m", module])
        .env(PIDFILE, &file).env_remove(LEAF).stdin(Stdio::piped()).stdout(Stdio::null()).spawn().unwrap();
    eventually("the stand-in says its process id", 30, || file.exists());
    (child, std::fs::read_to_string(&file).unwrap().parse().unwrap())
}

fn end(mut child: Child) {
    drop(child.stdin.take());
    std::thread::sleep(Duration::from_millis(10));
    assert!(child.wait().unwrap().success());
}

fn ask(dev: &Dev, pid: u32, method: &str, token: &str, params: Value) -> Value {
    dev.net.call(&json!({"v": 1, "id": 1, "method": method, "token": token, "params": params}), &Peer { pid: Some(pid) })
}

#[test]
fn the_runner_of_an_unattended_agent_and_what_it_starts_share_nothing_and_read_no_offer() {
    let (a, b, _) = pool_of_three();
    a.node.lock().unwrap().sharing.limits_runners = true;
    let lead = a.session("tool", "lead").1;
    let dir = tempfile::tempdir().unwrap();
    for module in ["poolhouse.agent_job_run", "poolhouse.workspace.localcoding", "poolhouse.workspace.localloop"] {
        let (runner, leaf) = below(module, dir.path());
        for pid in [runner.id(), leaf] {
            for token in [&lead, &a.token] {
                for shared in [true, false] {
                    let reply = ask(&a, pid, "board_share", token, json!({"device": b.fp(), "board": "tool", "shared": shared}));
                    assert_eq!(reply["ok"], false, "{module}: {reply}");
                    assert!(reply["error"]["message"].as_str().unwrap().contains("unattended"), "{module}: {reply}");
                }
                let reply = ask(&a, pid, "project_offers", token, json!({}));
                assert_eq!(reply["ok"], false, "{module}: {reply}");
                assert!(reply["error"]["message"].as_str().unwrap().contains("unattended"), "{module}: {reply}");
            }
        }
        end(runner);
    }
    assert!(!a.node.lock().unwrap().shares("tool", &b.fp()), "nothing changed");

    // a process of any other module is no runner
    let (other, leaf) = below("poolhouse.workspace.cli", dir.path());
    let reply = ask(&a, leaf, "board_share", &lead, json!({"device": b.fp(), "board": "tool", "shared": true}));
    assert_eq!(reply["ok"], true, "{reply}");
    end(other);
}
