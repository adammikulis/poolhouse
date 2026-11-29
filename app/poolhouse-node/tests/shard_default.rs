//! Who takes test shards and who sends them: every member of the pool a person let in (founded it, or came in with a join code), with no
//! grant, no consent step and no list; never a device that joined under policy `open` and never a member put out of the pool; `off` stops the
//! next upload and the next send. Two or three real devices on loopback. No interpreter is named, so a run cannot start: what is checked is
//! who is taken (`shard_caps` says `allowed`, an upload is kept or refused) and who may ask.

mod kit;

use kit::gov::person;
use kit::govnode::{found, ANN};
use kit::netkit::*;
use poolhouse_node::error::Error;
use poolhouse_node::peer::PeerClient;
use serde_json::{json, Value};

/// A device that can box a received test run (the launcher says so with `--shard-boxed`; the rule under test is membership, not the fence).
fn boxed(dev: Dev) -> Dev {
    dev.node.lock().unwrap().shard_places.boxed = true;
    dev
}

/// A secure pool founded on the first device with the second joined by a code: the same person's two devices.
fn joined() -> (Dev, Dev) {
    let (a, b) = (boxed(device()), boxed(device()));
    a.join_with_code(&b);
    (a, b)
}

/// An open pool founded on the first device, a second that joined it with a code and a third that joined it without one.
fn open_pool_of_three() -> (Dev, Dev, Dev) {
    let (a, member, guest) = (boxed(device()), boxed(device()), boxed(device()));
    found(&a, person(ANN, "ann"), "open");
    a.join_with_code(&member);
    guest.net.join_pool(a.addr(), "", &a.fp()).unwrap();
    assert_eq!(a.member(&guest.fp()).unwrap()["by"], "open");
    (a, member, guest)
}

/// ``from`` as a client of the shard ops of ``to``.
fn client(from: &Dev, to: &Dev) -> PeerClient {
    PeerClient::connect(&from.net.me, to.addr(), Some(&to.fp())).unwrap()
}

fn id(n: u8) -> String {
    format!("{n:02x}").repeat(16)
}

fn put(c: &mut PeerClient, n: u8) -> Result<Value, Error> {
    c.call(&json!({"op": "shard_put", "id": id(n), "offset": 0, "data": "00"}))
}

/// Whether ``dev`` holds an upload folder for shard ``n``.
fn kept(dev: &Dev, n: u8) -> bool {
    dev.dir.path().join("shards").join(id(n)).exists()
}

/// A change to how ``dev`` treats shards, by its registered session: no grant is held or needed.
fn consent(dev: &Dev, params: Value) -> Value {
    dev.ok("shard_consent", "", &dev.token, params)
}

fn held(dev: &Dev) -> Value {
    dev.ok("shard_consent", "", "", json!({}))
}

fn events(dev: &Dev, name: &str) -> usize {
    dev.node.lock().unwrap().view("pool").unwrap().iter().filter(|e| e.fields.get("event").and_then(Value::as_str) == Some(name)).count()
}

fn refused(r: &Result<Value, Error>) -> bool {
    matches!(r, Err(Error::Denied(_)))
}

// -- the receiving device ---------------------------------------------------------------------------------------

#[test]
fn two_devices_of_one_pool_take_each_others_tests_with_no_consent_step() {
    let (a, b) = joined();
    let mut from_a = client(&a, &b);
    assert_eq!(from_a.call(&json!({"op": "shard_caps"})).unwrap()["allowed"], true, "a member is taken by default");
    assert!(put(&mut from_a, 1).is_ok() && kept(&b, 1), "the founder's upload is kept");
    let mut from_b = client(&b, &a);
    assert!(put(&mut from_b, 2).is_ok() && kept(&a, 2), "and the one that joined with a code is taken the same way");
    assert_eq!((held(&b)["accepts"].clone(), held(&a)["accepts"].clone()), (json!([a.fp()]), json!([b.fp()])));
    assert_eq!(held(&b)["mode"], "on");
    assert!(!b.dir.path().join("shards.json").exists() && !a.dir.path().join("shards.json").exists(), "nothing was ever written: the default is no file");
}

#[test]
fn a_device_that_joined_under_policy_open_is_refused_and_takes_nobodys_tests() {
    let (a, member, guest) = open_pool_of_three();
    let mut as_guest = client(&guest, &a);
    assert_eq!(as_guest.call(&json!({"op": "shard_caps"})).unwrap()["allowed"], false, "a member is answered, and told it is not taken");
    assert!(refused(&put(&mut as_guest, 3)) && !kept(&a, 3), "nobody signed for the open joiner: nothing of it is kept");
    let start = json!({"op": "shard_start", "id": id(3), "tree_sha256": "0".repeat(64), "size": 1, "tier": "all", "files": [], "timeout_s": 60});
    assert!(refused(&as_guest.call(&start)), "and it cannot start one either: it has no shard rights at all");
    for op in ["shard_status", "shard_cancel"] {
        assert!(refused(&as_guest.call(&json!({"op": op, "id": id(3)}))), "{op}");
    }
    let mut as_member = client(&member, &a);
    assert!(put(&mut as_member, 4).is_ok() && kept(&a, 4), "a device that came in with a code is a member, whatever the policy of the pool");
    assert_eq!(held(&a)["accepts"], json!([member.fp()]));
    let mut towards_guest = client(&a, &guest);
    assert!(refused(&put(&mut towards_guest, 5)) && !kept(&guest, 5), "a device that joined under open takes nobody's tests, whoever founded the pool");
    assert_eq!(held(&guest)["accepts"], json!([]));
}

#[test]
fn a_member_put_out_of_the_pool_is_refused_at_its_next_request() {
    let (a, b) = joined();
    let mut from_b = client(&b, &a);
    assert!(put(&mut from_b, 8).is_ok());
    a.ok("member_remove", "", &a.token, json!({"fingerprint": b.fp()}));
    assert!(from_b.call(&json!({"op": "shard_caps"})).is_err(), "refused on the connection it already held");
    assert!(from_b.call(&json!({"op": "shard_put", "id": id(9), "offset": 0, "data": "00"})).is_err() && !kept(&a, 9));
    assert_eq!(held(&a)["accepts"], json!([]), "and it is no longer one of the devices this one takes tests from");
}

#[test]
fn a_device_that_is_not_a_member_is_refused_before_anything_is_read() {
    let (a, _b) = joined();
    let stranger = device();
    if let Ok(mut as_stranger) = PeerClient::connect(&stranger.net.me, a.addr(), Some(&a.fp())) {
        assert!(as_stranger.call(&json!({"op": "shard_put", "id": id(20), "offset": 0, "data": "00"})).is_err());
    }
    assert!(!kept(&a, 20));
}

#[test]
fn off_stops_the_next_upload_and_on_takes_it_back() {
    let (a, b) = joined();
    let mut from_a = client(&a, &b);
    assert!(put(&mut from_a, 10).is_ok());
    let now = consent(&b, json!({"mode": "off"}));
    assert_eq!((now["mode"].clone(), now["accepts"].clone()), (json!("off"), json!([])));
    assert!(refused(&put(&mut from_a, 11)) && !kept(&b, 11), "off stops the next upload at once");
    assert_eq!(from_a.call(&json!({"op": "shard_caps"})).unwrap()["allowed"], false);
    assert!(events(&b, "shard_refused") >= 1, "the refusal is on the pool board");
    consent(&b, json!({"mode": "on"}));
    assert!(put(&mut from_a, 12).is_ok() && kept(&b, 12));
}

#[test]
fn a_shard_file_that_cannot_be_read_counts_as_off_never_as_on() {
    let (a, b) = joined();
    let mut from_a = client(&a, &b);
    std::fs::write(b.dir.path().join("shards.json"), b"{ not json").unwrap();
    assert!(refused(&put(&mut from_a, 18)) && !kept(&b, 18));
    std::fs::write(b.dir.path().join("shards.json"), br#"{"enabled": true, "allowed": ["x"], "python": "/bin/sh"}"#).unwrap();
    assert!(refused(&put(&mut from_a, 19)), "a file of the old shape names no mode the node knows");
    assert_eq!(held(&b)["mode"], "off", "it reads as off, and says so");
    assert_eq!(consent(&b, json!({"mode": "on"}))["mode"], "on", "`consent on` replaces it: there is no migration of an old file");
    assert!(put(&mut from_a, 20).is_ok() && kept(&b, 20));
}

#[test]
fn a_device_that_cannot_box_a_received_run_takes_none_and_says_so_in_one_line() {
    let (a, b) = joined();
    b.node.lock().unwrap().shard_places.boxed = false;
    let mut from_a = client(&a, &b);
    let caps = from_a.call(&json!({"op": "shard_caps"})).unwrap();
    assert_eq!((caps["allowed"].clone(), caps["accepts"].clone()), (json!(true), json!(false)), "{caps}");
    assert!(caps["reason"].as_str().unwrap().contains("cannot yet box a received test run"), "{caps}");
    assert!(refused(&put(&mut from_a, 21)) && !kept(&b, 21), "nothing of a run it cannot fence is kept");
    assert_eq!(held(&b)["accepts"], json!([]));
    let mut from_b = client(&b, &a);
    assert!(put(&mut from_b, 22).is_ok(), "it still sends its own runs out, and the device that boxes takes them");
}

#[test]
fn changing_the_mode_needs_a_registered_session_and_nothing_else() {
    let (_a, b) = joined();
    let (_name, plain) = b.session("demo", "plain");
    assert_eq!(b.call("shard_consent", "", &plain, json!({"mode": "off"}))["ok"], true, "a session that holds no grant turns it off");
    assert_eq!(held(&b)["mode"], "off");
    assert_eq!(b.call("shard_consent", "", "", json!({"mode": "on"}))["error"]["code"], "denied", "an unregistered caller changes nothing");
    assert_eq!(b.call("shard_consent", "", &b.token, json!({"mode": "maybe"}))["error"]["code"], "invalid");
    assert_eq!(b.call("shard_consent", "", &b.token, json!({"allow": [b.fp()]}))["ok"], false, "there is no accept list to name a device in");
    for params in [json!({"python": "/bin/sh"}), json!({"repo": "/tmp"}), json!({"mode": "on", "python": "/bin/sh", "repo": "/tmp"})] {
        assert_eq!(b.call("shard_consent", "", &b.token, params)["ok"], false, "the interpreter and the checkout come from the process that started the node, from nobody else");
    }
    assert_eq!(held(&b)["mode"], "off", "and nothing else was saved");
}

// -- the sending device ------------------------------------------------------------------------------------------

#[test]
fn a_session_with_no_grant_asks_a_member_and_the_start_is_on_the_board() {
    let (a, b) = joined();
    let (_name, plain) = a.session("demo", "plain");
    let ask = |op: &str| a.call("shard_call", "", &plain, json!({"device": b.fp(), "op": op, "args": {}}));
    let caps = ask("shard_caps");
    assert_eq!(caps["ok"], true, "{caps}");
    assert_eq!(caps["result"]["allowed"], true);
    assert_eq!(events(&a, "shard_send"), 0);
    let started = ask("shard_start");
    assert_eq!(started["ok"], false, "the other device refuses a start with no shard: {started}");
    assert_eq!(events(&a, "shard_send"), 1, "but the session that asked is on the board");
    let shown = a.node.lock().unwrap().view("pool").unwrap().iter().find(|e| e.fields.get("event").and_then(Value::as_str) == Some("shard_send")).unwrap().fields["detail"].to_string();
    assert!(shown.contains("demo/"), "{shown}");
    let nobody = a.call("shard_call", "", "", json!({"device": b.fp(), "op": "shard_caps", "args": {}}));
    assert_eq!(nobody["error"]["code"], "denied", "a session has to be registered: {nobody}");
}

#[test]
fn the_device_that_joined_sends_to_the_founder_with_no_grant_either() {
    let (a, b) = joined();
    let (_name, plain) = b.session("demo", "plain");
    let asked = b.call("shard_call", "", &plain, json!({"device": a.fp(), "op": "shard_caps", "args": {}}));
    assert_eq!(asked["ok"], true, "{asked}");
}

#[test]
fn a_device_that_is_off_sends_nothing() {
    let (a, b) = joined();
    let (_name, plain) = a.session("demo", "plain");
    consent(&a, json!({"mode": "off"}));
    let asked = a.call("shard_call", "", &plain, json!({"device": b.fp(), "op": "shard_caps", "args": {}}));
    assert_eq!(asked["error"]["code"], "denied", "{asked}");
    assert!(asked["error"]["message"].as_str().unwrap().contains("off on this device"), "{asked}");
    consent(&a, json!({"mode": "on"}));
    assert_eq!(a.call("shard_call", "", &plain, json!({"device": b.fp(), "op": "shard_caps", "args": {}}))["ok"], true);
}

#[test]
fn a_session_cannot_send_to_a_device_nobody_vouched_for_or_that_is_not_a_member() {
    let (a, _member, guest) = open_pool_of_three();
    let (_name, plain) = a.session("demo", "plain");
    let asked = a.call("shard_call", "", &plain, json!({"device": guest.fp(), "op": "shard_caps", "args": {}}));
    assert_eq!(asked["error"]["code"], "denied", "{asked}");
    assert!(asked["error"]["message"].as_str().unwrap().contains("a person let in"), "{asked}");
    let nobody = a.call("shard_call", "", &plain, json!({"device": "f".repeat(64), "op": "shard_caps", "args": {}}));
    assert_eq!(nobody["error"]["code"], "invalid", "{nobody}");
}
