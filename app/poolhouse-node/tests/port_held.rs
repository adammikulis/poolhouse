//! A second node on one computer: another program holds the port or the beacon's address, and the node still serves.

mod kit;

use std::net::{SocketAddr, TcpListener};
use std::process::{Child, Command, Stdio};

use kit::netkit::{beacon, config, device_with, eventually, udp_port};
use poolhouse_node::client::Client;
use poolhouse_node::net::NetConfig;
use serde_json::json;

/// A loopback port another program listens on, and one that was free a moment ago.
fn held_and_free() -> (TcpListener, u16, u16) {
    let held = TcpListener::bind("127.0.0.1:0").unwrap();
    let free = TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
    let port = held.local_addr().unwrap().port();
    (held, port, free)
}

#[test]
fn a_held_port_moves_the_listener_to_a_spare_one() {
    let (_held, taken, free) = held_and_free();
    let listen = SocketAddr::from(([127, 0, 0, 1], taken));
    let d = device_with(NetConfig { listen, spare_ports: vec![taken, free], ..config(None) });
    assert_eq!(d.net.port, free);
    assert_eq!(d.status()["listen"], format!("127.0.0.1:{free}"));
}

#[test]
fn a_beacon_that_cannot_listen_still_sends_and_says_why() {
    let mut cfg = beacon(udp_port(), &[udp_port()]);
    // An address no interface of this computer holds, so the bind fails on every platform and nothing listens.
    cfg.bind = "192.0.2.1:9".parse().unwrap();
    let d = device_with(config(Some(cfg)));
    eventually("the beacon to be sent", 10, || d.status()["beacon_sent"].as_u64() > Some(0));
    let why = d.status()["beacon_listen_error"].as_str().unwrap().to_string();
    assert!(why.starts_with("192.0.2.1:9: "), "{why}");
}

struct Node(Child);
impl Drop for Node {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

#[test]
fn a_node_whose_network_cannot_start_serves_its_own_device_and_says_why() {
    let (_held, taken, _) = held_and_free();
    let state = tempfile::tempdir().unwrap();
    let _node = Node(Command::new(env!("CARGO_BIN_EXE_poolhouse-node"))
        .args(["run", "--state"]).arg(state.path()).args(["--listen", &format!("127.0.0.1:{taken}")])
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap());
    eventually("the node to answer", 20, || Client::connect(state.path()).and_then(|mut c| c.call("hello", "", "", json!({}))).is_ok());
    let status = Client::connect(state.path()).unwrap().call("pool_status", "", "", json!({})).unwrap();
    assert!(status["listen"].is_null(), "{status}");
    assert!(!status["listen_error"].as_str().unwrap().is_empty(), "{status}");
}
