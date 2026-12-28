//! What only a person does is refused at once to any other session, with no grant to ask for; an invited member's main session does the rest with no
//! approval step; and a device that `open` admitted gets nothing of it.

mod kit;

use kit::govnode::*;
use kit::netkit::Dev;
use serde_json::{json, Value};

fn person(dev: &Dev, session: &str) -> String {
    let proof = kit::proof_in(&dev.node.lock().unwrap().dir);
    dev.ok("register_person", "demo", "", json!({"session": session, "proof": proof}))["token"].as_str().unwrap().to_string()
}

fn refused_by(dev: &Dev, method: &str, board: &str, token: &str, params: Value) -> String {
    let reply = dev.call(method, board, token, params);
    assert_eq!(reply["ok"], false, "{method}: {reply}");
    assert_eq!(reply["error"]["code"], "denied", "{method}: {reply}");
    reply["error"]["message"].as_str().unwrap().to_string()
}

#[test]
fn an_agent_session_main_or_helper_is_refused_what_only_a_person_does_and_the_refusal_is_audited() {
    let (a, b, _) = pool_of_three();
    let lead = a.session("demo", "an-agent").1;
    let helper = a.ok("register", "demo", &lead, json!({"model": "claude-haiku-5-5", "harness": "claude-code", "session": "kid"}))["token"].as_str().unwrap().to_string();
    for token in [&lead, &helper] {
        for (method, board, params) in [
            ("member_remove", "", json!({"fingerprint": b.fp()})),
            ("pool_propose", "", json!({"kind": "remove", "body": {}})),
            ("pool_cosign", "", json!({"act": "missing"})),
            ("board_share", "", json!({"device": b.fp(), "shared": false})), // every board is the person's; one project's board is not
            ("device_trust", "demo", json!({"device": b.fp(), "trusted": true})),
        ] {
            let said = refused_by(&a, method, board, token, params);
            assert!(said.contains("person's own session"), "{method}: {said}");
        }
    }
    assert!(a.is_member(&b.fp()), "nothing changed");
    let trail = a.node.lock().unwrap().view("pool").unwrap();
    let refused = |event: &str| trail.iter().filter(|e| e.fields.get("event").and_then(Value::as_str) == Some(event)).count();
    assert_eq!((refused("person_only_refused"), refused("board_share_refused")), (8, 2), "each refusal is on the record with who asked");
}

#[test]
fn the_persons_own_session_shares_boards_and_trusts_a_device_with_no_grant_and_no_approval() {
    let (a, b, _) = pool_of_three();
    let me = person(&a, "the-person");
    let shared = a.ok("board_share", "", &me, json!({"device": b.fp(), "board": "demo", "shared": false}));
    assert_eq!(shared["shared"], false);
    let trusted = a.ok("device_trust", "demo", &me, json!({"device": b.fp(), "trusted": true}));
    assert_eq!(trusted["trusted"], true);
}

#[test]
fn a_device_that_open_admitted_is_counted_in_nothing_and_an_agent_gives_it_no_board() {
    let owner = kit::netkit::device();
    let stranger = kit::netkit::device();
    found(&owner, kit::gov::person(ANN, "fixture"), "open");
    stranger.net.join_pool(owner.addr(), "", &owner.fp()).unwrap();
    let agent = owner.session("demo", "an-agent").1;
    let said = refused_by(&owner, "board_share", "", &agent, json!({"device": stranger.fp(), "shared": true}));
    assert!(said.contains("person's own session"), "{said}");
    let said = refused_by(&owner, "device_trust", "demo", &owner.token, json!({"device": stranger.fp(), "trusted": true}));
    assert!(said.contains("open"), "even the person's session does not count what a stranger writes: {said}");
}

#[test]
fn leaving_and_joining_a_pool_are_a_main_sessions_and_a_helper_is_told_to_ask_its_lead() {
    let (a, b, _) = pool_of_three();
    let lead = a.session("demo", "an-agent").1;
    let helper = a.ok("register", "demo", &lead, json!({"model": "claude-haiku-5-5", "harness": "claude-code", "session": "kid"}))["token"].as_str().unwrap().to_string();
    let said = refused_by(&a, "pool_leave", "", &helper, json!({}));
    assert!(said.contains("main session"), "{said}");
    let said = refused_by(&a, "join_pool", "", &helper, json!({"host": "127.0.0.1", "port": 1, "passphrase": "a-code", "fingerprint": b.fp()}));
    assert!(said.contains("main session"), "{said}");
    assert!(a.is_member(&b.fp()) && a.node.lock().unwrap().members.is_active(&a.fp()), "this device is still in its pool");
}

#[test]
fn a_session_registered_after_clear_in_the_same_process_opens_a_window_joins_and_leaves_with_no_grant() {
    let (a, b, _) = pool_of_three();
    let _before = a.session("demo", "before-clear").1;
    let cleared = a.session("demo", "after-clear").1;
    let window = a.ok("add_device", "", &cleared, json!({}));
    assert!(window["code"].is_string(), "{window}");
    let joined = a.call("join_pool", "", &cleared, json!({"host": "127.0.0.1", "port": 1, "passphrase": "a-code", "fingerprint": b.fp()}));
    assert!(!joined["error"]["message"].as_str().is_some_and(|m| m.contains("main session")), "it is let through to the dial: {joined}");
    let left = a.ok("pool_leave", "", &cleared, json!({}));
    assert_eq!(left["status"], "effective", "{left}");
}
