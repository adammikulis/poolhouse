//! Member calls (docs/design-member-calls.md): real nodes, their local sockets (pipes) and their TLS listeners on loopback. The test
//! stands in for the processes: the one that calls and the daemon that serves.

mod kit;

use std::io::{ErrorKind, Read, Write};
use std::net::Shutdown;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{channel, Receiver};
use std::time::{Duration, Instant};

use hmac::{Hmac, Mac};
use kit::netkit::*;
use poolhouse_node::peer::PeerClient;
use poolhouse_node::sys::Stream;
use poolhouse_node::wire::{read_frame, write_frame};
use serde_json::{json, Value};
use sha2::Sha256;

fn dev() -> Dev {
    served_device(tempfile::tempdir().unwrap(), 0)
}

/// ``a`` founds a pool and ``b`` joins it; both serve their local sockets.
fn two() -> (Dev, Dev) {
    let (a, b) = (dev(), dev());
    a.join_with_code(&b);
    (a, b)
}

fn mac(key: &[u8], fields: &[&str]) -> String {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).unwrap();
    mac.update(fields.join("\n").as_bytes());
    poolhouse_node::fsutil::hex(&mac.finalize().into_bytes())
}

fn frame(mut stream: &Stream, method: &str, params: Value) -> Value {
    write_frame(&mut stream, &json!({"v": 1, "id": 1, "method": method, "params": params})).unwrap();
    read_frame(&mut stream).unwrap().expect("the node answers")
}

/// What a process of the device in ``dir`` does: show the key after the node has, then ask. The connection and the answer.
fn open(dir: &Path, method: &str, device: &str) -> std::io::Result<(Stream, Value)> {
    let key = poolhouse_node::fsutil::unhex(std::fs::read_to_string(dir.join("relay.key"))?.trim()).unwrap();
    let stream = poolhouse_node::sys::connect(dir)?;
    stream.set_read_timeout(Some(Duration::from_secs(60)))?;
    let ours = poolhouse_node::fsutil::random_hex(32).unwrap();
    let challenge = frame(&stream, "relay_challenge", json!({"nonce": ours}));
    let theirs = challenge["result"]["nonce"].as_str().expect("a nonce").to_string();
    assert_eq!(challenge["result"]["proof"], mac(&key, &["poolhouse/relay/node/v1", &ours, &theirs]), "the node shows the key first");
    let proof = mac(&key, &["poolhouse/relay/client/v1", &theirs, &ours, method, device]);
    let answer = frame(&stream, method, json!({"device": device, "proof": proof}));
    Ok((stream, answer))
}

/// The daemon of a device: it waits for calls, one after another, and hands each on with what the node says of the caller.
fn daemon(of: &Dev) -> Receiver<(Stream, Value)> {
    let (dir, (calls, got)): (PathBuf, _) = (of.dir.path().to_path_buf(), channel());
    std::thread::spawn(move || {
        while let Ok((stream, answer)) = open(&dir, "relay_serve", "") {
            assert_eq!(answer["ok"], true, "{answer}");
            let call = answer["result"]["call"].clone();
            if !call.is_null() && calls.send((stream, call)).is_err() {
                return;
            }
        }
    });
    eventually("the daemon to wait", 10, || of.net.relays.waiting() > 0);
    got
}

/// A call from ``a`` to ``b`` and ``b``'s daemon's end of it.
fn call(a: &Dev, b: &Dev, calls: &Receiver<(Stream, Value)>) -> (Stream, Stream) {
    let (mine, answer) = open(a.dir.path(), "relay_call", &b.fp()).unwrap();
    assert_eq!(answer["ok"], true, "{answer}");
    assert_eq!(answer["result"]["device"], b.fp());
    let (theirs, caller) = calls.recv_timeout(Duration::from_secs(10)).expect("the daemon gets the call");
    assert_eq!(caller["device"], a.fp(), "{caller}");
    theirs.set_read_timeout(Some(Duration::from_secs(60))).unwrap();
    (mine, theirs)
}

fn refused(a: &Dev, b: &str) -> String {
    let (_, answer) = open(a.dir.path(), "relay_call", b).unwrap();
    assert_eq!(answer["ok"], false, "{answer}");
    answer["error"]["message"].as_str().unwrap().to_string()
}

fn exactly(mut stream: &Stream, count: usize) -> Vec<u8> {
    let mut got = vec![0; count];
    stream.read_exact(&mut got).unwrap();
    got
}

fn put(mut stream: &Stream, bytes: &[u8]) {
    stream.write_all(bytes).unwrap();
}

/// Whether ``stream`` comes to its end within ten seconds.
fn ends(mut stream: &Stream) -> bool {
    // macOS refuses a socket option on a connection the other end has closed already
    let _ = stream.set_read_timeout(Some(Duration::from_secs(10)));
    let mut buffer = [0u8; 64 * 1024];
    loop {
        match stream.read(&mut buffer) {
            Ok(0) => return true,
            Ok(_) => {}
            Err(e) if matches!(e.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut) => return false,
            Err(_) => return true,
        }
    }
}

fn pattern(len: usize, from: u8) -> Vec<u8> {
    (0..len).map(|i| from.wrapping_add((i % 251) as u8)).collect()
}

#[test]
fn a_call_carries_both_directions_at_once_and_names_the_caller_from_its_certificate() {
    let (a, b) = two();
    let calls = daemon(&b);
    let (mine, theirs) = call(&a, &b, &calls);
    let claim = br#"{"call":{"device":"someone else"}}"#;
    put(&mine, claim);
    assert_eq!(exactly(&theirs, claim.len()), claim, "what the caller sends reaches the daemon as it was, after the node's word");
    let (sent, back) = (pattern(4 << 20, 1), pattern(4 << 20, 7));
    std::thread::scope(|s| {
        s.spawn(|| put(&mine, &sent));
        s.spawn(|| put(&theirs, &back));
        s.spawn(|| assert!(exactly(&theirs, sent.len()) == sent, "the request arrived changed"));
        assert!(exactly(&mine, back.len()) == back, "the reply arrived changed");
    });
    drop(theirs);
    assert!(ends(&mine), "the caller sees the daemon's end");
    eventually("both nodes to let the call go", 10, || a.net.relays.held() == 0 && b.net.relays.held() == 0);
}

#[test]
fn a_member_that_cannot_be_dialed_is_called_over_the_connection_it_keeps() {
    let (a, b) = two();
    a.node.lock().unwrap().facts.set_addr(&b.fp(), "127.0.0.1:9").unwrap();
    let calls = daemon(&b);
    let before = refused(&a, &b.fp());
    assert!(before.contains("has not connected to this device"), "{before}");
    b.net.sync_once(true).unwrap();
    eventually("b to keep a connection to a", 10, || a.call("shard_call", "", &a.token, json!({"device": b.fp(), "op": "shard_caps"}))["ok"] == true);
    let (mine, theirs) = call(&a, &b, &calls);
    put(&mine, b"ask");
    assert_eq!(exactly(&theirs, 3), b"ask");
    put(&theirs, b"answer");
    assert_eq!(exactly(&mine, 6), b"answer");
    drop(mine);
    assert!(ends(&theirs));
}

#[test]
fn a_caller_that_leaves_is_seen_by_a_daemon_with_nothing_to_say() {
    let (a, b) = two();
    let calls = daemon(&b);
    let (mine, theirs) = call(&a, &b, &calls);
    put(&mine, b"a long prompt");
    assert_eq!(exactly(&theirs, 13), b"a long prompt");
    let began = Instant::now();
    mine.shutdown(Shutdown::Both).unwrap();
    drop(mine);
    assert!(ends(&theirs), "the daemon never saw the caller leave");
    assert!(began.elapsed() < Duration::from_secs(5));
}

#[test]
fn removing_a_member_ends_its_calls_in_the_middle() {
    let (a, b) = two();
    let (at_a, at_b) = (daemon(&a), daemon(&b));
    let (from_a, served_by_b) = call(&a, &b, &at_b);
    let (from_b, served_by_a) = call(&b, &a, &at_a);
    put(&served_by_b, b"half a reply");
    assert_eq!(exactly(&from_a, 6), b"half a");
    a.ok("member_remove", "", &a.token, json!({"fingerprint": b.fp()}));
    for (which, stream) in [("the call a made", &from_a), ("b's daemon", &served_by_b), ("the call b made", &from_b), ("a's daemon", &served_by_a)] {
        assert!(ends(stream), "{which} is still open");
    }
    assert!(!refused(&a, &b.fp()).is_empty());
    let (_, again) = open(b.dir.path(), "relay_call", &a.fp()).unwrap();
    assert_eq!(again["ok"], false, "a removed member gets nothing: {again}");
}

#[test]
fn a_slow_reader_holds_the_writer_back_and_loses_nothing() {
    let (a, b) = two();
    let calls = daemon(&b);
    let (mine, theirs) = call(&a, &b, &calls);
    let sent = pattern(64 << 20, 3);
    std::thread::scope(|s| {
        let writer = s.spawn(|| put(&theirs, &sent));
        std::thread::sleep(Duration::from_secs(2));
        assert!(!writer.is_finished(), "the whole reply was taken from the daemon with nobody reading it");
        let mut got = Vec::with_capacity(sent.len());
        while got.len() < sent.len() {
            got.extend(exactly(&mine, (sent.len() - got.len()).min(1 << 20)));
        }
        assert!(got == sent, "the reply arrived changed");
    });
}

#[test]
fn a_reader_that_stopped_is_given_up() {
    let (a, b) = two();
    a.net.relays.set_stall(Duration::from_secs(1));
    b.net.relays.set_stall(Duration::from_secs(1));
    let calls = daemon(&b);
    let (_mine, theirs) = call(&a, &b, &calls);
    theirs.set_write_timeout(Some(Duration::from_secs(20))).unwrap();
    let (piece, began) = (pattern(1 << 20, 5), Instant::now());
    let failed = loop {
        match (&theirs).write_all(&piece) {
            Ok(()) => assert!(began.elapsed() < Duration::from_secs(20), "the call was never given up"),
            Err(e) => break e,
        }
    };
    assert!(!matches!(failed.kind(), ErrorKind::WouldBlock | ErrorKind::TimedOut), "the node did not end the call: {failed}");
    eventually("the nodes to let the call go", 10, || a.net.relays.held() == 0 && b.net.relays.held() == 0);
}

#[test]
fn a_member_at_its_cap_is_refused_and_the_pool_goes_on_syncing() {
    let (a, b) = two();
    let calls = daemon(&b);
    let held: Vec<(Stream, Stream)> = (0..poolhouse_node::relay::MOST_PER_MEMBER).map(|_| call(&a, &b, &calls)).collect();
    let why = refused(&a, &b.fp());
    assert!(why.contains("as many calls"), "{why}");
    assert_eq!(a.ok("sync_now", "", &a.token, json!({}))["reached"], 1);
    assert_eq!(b.ok("sync_now", "", &b.token, json!({}))["reached"], 1);
    a.ok("shard_call", "", &a.token, json!({"device": b.fp(), "op": "shard_caps"}));
    drop(held);
    eventually("the places to come back", 15, || b.net.relays.held() == 0);
    call(&a, &b, &calls);
}

#[test]
fn two_members_are_served_at_once_each_as_itself() {
    let (a, b) = two();
    let c = dev();
    a.join_with_code(&c);
    let calls = daemon(&a);
    let (from_b, at_b) = call(&b, &a, &calls);
    let (from_c, at_c) = call(&c, &a, &calls);
    put(&from_b, b"from b");
    put(&from_c, b"from c");
    assert_eq!((exactly(&at_c, 6), exactly(&at_b, 6)), (b"from c".to_vec(), b"from b".to_vec()));
    put(&at_c, b"to c");
    put(&at_b, b"to b");
    assert_eq!((exactly(&from_b, 4), exactly(&from_c, 4)), (b"to b".to_vec(), b"to c".to_vec()));
}

#[test]
fn a_daemon_connection_that_left_does_not_swallow_a_call() {
    let (a, b) = two();
    let key = poolhouse_node::fsutil::unhex(std::fs::read_to_string(b.dir.path().join("relay.key")).unwrap().trim()).unwrap();
    let gone = poolhouse_node::sys::connect(b.dir.path()).unwrap();
    let ours = "2".repeat(64);
    let theirs = frame(&gone, "relay_challenge", json!({"nonce": ours}))["result"]["nonce"].as_str().unwrap().to_string();
    let proof = mac(&key, &["poolhouse/relay/client/v1", &theirs, &ours, "relay_serve", ""]);
    write_frame(&mut &gone, &json!({"v": 1, "id": 1, "method": "relay_serve", "params": {"proof": proof}})).unwrap();
    eventually("the first wait", 10, || b.net.relays.waiting() == 1);
    gone.shutdown(Shutdown::Both).unwrap();
    drop(gone);
    let calls = daemon(&b);
    eventually("the second wait", 10, || b.net.relays.waiting() == 2);
    let (mine, theirs) = call(&a, &b, &calls);
    put(&mine, b"here");
    assert_eq!(exactly(&theirs, 4), b"here");
}

#[test]
fn a_restarted_node_ends_its_calls_and_takes_new_ones() {
    let (a, b) = two();
    let calls = daemon(&b);
    let (mine, theirs) = call(&a, &b, &calls);
    let (port, key) = (b.net.port, std::fs::read(b.dir.path().join("relay.key")).unwrap());
    drop(calls);
    let dir = b.stop();
    assert!(ends(&mine) && ends(&theirs), "a call outlived its node");
    let b = served_device(dir, port);
    assert_eq!(std::fs::read(b.dir.path().join("relay.key")).unwrap(), key);
    let calls = daemon(&b);
    let (mine, theirs) = call(&a, &b, &calls);
    put(&mine, b"again");
    assert_eq!(exactly(&theirs, 5), b"again");
}

#[test]
fn only_a_member_and_a_process_with_the_key_get_a_call() {
    let (a, b) = two();
    let why = refused(&a, &b.fp());
    assert!(why.contains("not taking calls"), "{why}");
    let _calls = daemon(&b);
    // a process without the key: no challenge, then a proof under another key
    let stream = poolhouse_node::sys::connect(a.dir.path()).unwrap();
    let unasked = frame(&stream, "relay_call", json!({"device": b.fp(), "proof": "00"}));
    assert_eq!(unasked["ok"], false, "{unasked}");
    let stream = poolhouse_node::sys::connect(a.dir.path()).unwrap();
    let ours = "1".repeat(64);
    let theirs = frame(&stream, "relay_challenge", json!({"nonce": ours}))["result"]["nonce"].as_str().unwrap().to_string();
    let forged = mac(&[7; 32], &["poolhouse/relay/client/v1", &theirs, &ours, "relay_serve", ""]);
    let answer = frame(&stream, "relay_serve", json!({"proof": forged}));
    assert_eq!(answer["ok"], false, "{answer}");
    // a device outside the pool dials the listener itself
    let outsider = dev();
    let mut dialed = PeerClient::connect(&outsider.net.me, b.addr(), Some(&b.fp())).unwrap();
    let denied = dialed.call(&json!({"op": "relay"})).unwrap_err().to_string();
    assert!(denied.contains("not a member"), "{denied}");
    let denied = dialed.call(&json!({"op": "relay_pickup", "ticket": "0".repeat(32)})).unwrap_err().to_string();
    assert!(denied.contains("no call waits"), "{denied}");
    let ignored = dialed.call(&json!({"op": "relay_back", "ticket": "0".repeat(32)})).unwrap_err().to_string();
    assert!(!ignored.is_empty(), "relay_back comes only down a connection this device dialed");
}
