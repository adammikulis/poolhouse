//! A guest is a member of the pool whose device is not the owner's. It calls a model the pool offers and nothing else: no project's board until
//! the person gives it one and then only to read, no test shards either way, nothing admitted by it. Real devices on loopback.

mod kit;

use kit::govnode::*;
use kit::netkit::*;
use poolhouse_node::error::Error;
use poolhouse_node::netsync::sync_all;
use poolhouse_node::peer::PeerClient;
use serde_json::{json, Value};

fn reach(from: &Dev, to: &Dev) -> PeerClient {
    PeerClient::connect(&from.net.me, to.addr(), Some(&to.fp())).unwrap()
}

fn sync(from: &Dev, to: &Dev) {
    sync_all(&from.node, &mut reach(from, to)).unwrap();
}

/// A pool of an owner's device with a guest in it.
fn with_guest() -> (Dev, Dev) {
    let (a, guest) = (device(), device());
    a.join_as_guest(&guest);
    (a, guest)
}

fn role(at: &Dev, of: &Dev) -> Value {
    at.member(&of.fp()).unwrap()["role"].clone()
}

fn events(dev: &Dev, name: &str) -> usize {
    dev.node.lock().unwrap().view("pool").unwrap().iter().filter(|e| e.fields.get("event").and_then(Value::as_str) == Some(name)).count()
}

#[test]
fn a_join_code_makes_a_guest_unless_it_was_made_for_a_device_of_the_owner() {
    let (a, guest) = with_guest();
    let own = device();
    a.join_with_code(&own);
    assert_eq!((role(&a, &a), role(&a, &own), role(&a, &guest)), (json!("owner"), json!("owner"), json!("guest")));
    assert_eq!(role(&guest, &guest), "guest", "the guest's own node says so too");
    assert_eq!(role(&guest, &a), "owner");
}

#[test]
fn an_agent_cannot_make_an_owner_code() {
    let a = device();
    a.found_if_unfounded();
    let (name, agent) = a.session("demo", "an-agent");
    a.allow("demo", &agent, &name, &[]);
    let refused = a.call("add_device", "", &agent, json!({"role": "owner"}));
    assert_eq!(refused["ok"], false, "{refused}");
    assert!(refused.to_string().contains("person's own session"), "{refused}");
    assert_eq!(events(&a, "person_only_refused"), 1, "the refusal names who asked");
    assert_eq!(a.call("add_device", "", &agent, json!({"role": "admin"}))["ok"], false, "a role is owner or guest");
    assert_eq!(a.ok("add_device", "", &agent, json!({}))["role"], "guest", "a code for a guest is made as a code was made before");
}

#[test]
fn a_guest_sees_no_board_until_the_person_gives_it_and_then_posts_nothing() {
    let (a, guest) = with_guest();
    a.say("demo", &a.session("demo", "writer").1, "the owner's");
    guest.share_demo(&a);
    sync(&guest, &a);
    // a session that has read nothing yet is shown the whole board
    let reads = |d: &Dev, id: &str| d.texts("demo", &d.session("demo", id).1);
    assert!(!reads(&guest, "first-reader").contains(&"the owner's".to_string()), "no project is a guest's until it is given");

    let (name, agent) = a.session("demo", "an-agent");
    a.allow("demo", &agent, &name, &[]);
    let refused = a.call("board_share", "", &agent, json!({"device": guest.fp(), "board": "demo", "shared": true}));
    assert!(refused["ok"] == false && refused.to_string().contains("guest"), "a session of the board gives a guest nothing: {refused}");

    a.share_demo(&guest);
    guest.say("demo", &guest.session("demo", "visitor").1, "the guest's");
    sync(&guest, &a);
    sync(&a, &guest);
    assert!(reads(&guest, "second-reader").contains(&"the owner's".to_string()), "what was given is read");
    assert!(!reads(&a, "owner-reader").contains(&"the guest's".to_string()), "and nothing a guest writes is taken in, whichever side dials");

    let origin = guest.node.lock().unwrap().boards["demo"].board.origin().to_string();
    for board in ["demo", "pool"] {
        let pushed = reach(&guest, &a).call(&json!({"op": "push", "board": board, "origin": origin, "logs": {}, "trusted_vector": {}}));
        assert!(matches!(&pushed, Err(Error::Denied(why)) if why.contains("guest")), "{board}: {pushed:?}");
    }
    assert!(events(&a, "guest_refused") >= 1, "the refusal is on the pool board");
}

#[test]
fn a_guest_admits_nobody() {
    let (a, guest) = with_guest();
    let made = guest.call("add_device", "", &guest.token, json!({}));
    assert!(made["ok"] == false && made.to_string().contains("guest"), "{made}");
    a.ok("pool_propose", "", &a.token, json!({"kind": "delegate", "body": {"fingerprint": guest.fp()}}));
    sync(&guest, &a);
    for d in [&a, &guest] {
        pass(d, kit::gov::HELD);
    }
    guest.node.lock().unwrap().rig_bind_device_key();
    let made = guest.call("add_device", "", &guest.token, json!({}));
    assert!(made["ok"] == false && made.to_string().contains("guest"), "named an admission signer or not: {made}");
}

#[test]
fn a_guest_sends_no_tests_and_takes_none() {
    let (a, guest) = with_guest();
    let put = json!({"op": "shard_put", "id": "01".repeat(16), "offset": 0, "data": "00"});
    let mut as_guest = reach(&guest, &a);
    let caps = as_guest.call(&json!({"op": "shard_caps"})).unwrap();
    assert_eq!(caps["allowed"], false);
    assert!(caps.get("platform").is_none(), "a guest is told it is not taken and nothing of this device: {caps}");
    assert!(matches!(as_guest.call(&put), Err(Error::Denied(why)) if why.contains("guest")));
    assert!(!a.dir.path().join("shards").join("01".repeat(16)).exists());
    let mut to_guest = reach(&a, &guest);
    assert!(matches!(to_guest.call(&put), Err(Error::Denied(_))), "nor does a guest's computer run the owner's tests");
    assert_eq!(guest.ok("shard_consent", "", "", json!({}))["accepts"], json!([]));
}

#[test]
fn a_guest_is_never_marked_as_the_owners_device() {
    let (a, guest) = with_guest();
    let said = a.call("device_trust", "demo", &a.token, json!({"device": guest.fp(), "trusted": true}));
    assert!(said["ok"] == false && said.to_string().contains("guest"), "{said}");
    let pool = a.node.lock().unwrap().members.id.clone();
    assert!(!a.node.lock().unwrap().device_trust.devices(&pool).contains(&guest.fp()));
}

#[test]
fn a_guest_is_never_given_the_pool_board() {
    let (a, guest) = with_guest();
    let boards = |d: &Dev| reach(d, &a).call(&json!({"op": "boards"})).unwrap()["boards"].clone();
    assert_eq!(boards(&guest), json!([]), "the pool board names projects, sessions, requests and keys");
    let origin = guest.node.lock().unwrap().boards["pool"].board.origin().to_string();
    let pull = json!({"op": "pull", "board": "pool", "origin": origin, "vector": {}});
    assert!(matches!(reach(&guest, &a).call(&pull), Err(Error::Denied(_))));

    let named = a.call("board_share", "", &a.token, json!({"device": guest.fp(), "board": "pool", "shared": true}));
    assert!(named["ok"] == false && named.to_string().contains("guest"), "{named}");
    a.ok("board_share", "", &a.token, json!({"device": guest.fp(), "shared": true}));
    a.share_demo(&guest);
    guest.share_demo(&a);
    assert_eq!(boards(&guest), json!(["demo"]), "every board is every project, never the pool's own");
    assert!(!a.node.lock().unwrap().shares("pool", &guest.fp()));
}

#[test]
fn a_guests_hello_gives_no_tailnet_address() {
    let (a, guest) = with_guest();
    let mut hello = json!({"op": "hello", "network": "", "tail": "100.64.0.9", "tails": {a.fp(): "100.64.0.10"}});
    hello.as_object_mut().unwrap().extend(guest.node.lock().unwrap().build.json().as_object().cloned().unwrap());
    reach(&guest, &a).call(&hello).unwrap();
    let held = std::fs::read_to_string(a.dir.path().join("tailnet").join("peers.json")).unwrap_or_default();
    assert!(!held.contains("100.64.0.9"), "{held}");
}
