//! Network access for a device-founded pool before owner enrollment.
mod kit;
use kit::govnode::enrol_phone_key;
use kit::netkit::device;
use poolhouse_node::membership::Policy;
use serde_json::json;

#[test]
fn invited_device_joins_using_the_founder_admission_signer() {
    let (founder, invited) = (device(), device());
    enrol_phone_key(&founder, 1);
    {
        let mut node = founder.node.lock().unwrap();
        node.rig_bind_device_key();
        node.pool_create_device("home", Policy::Secure, "").unwrap();
    }
    assert_eq!(founder.call("add_device", "", "", json!({}))["ok"], false);
    let code = founder.ok("add_device", "", &founder.token, json!({}))["code"].as_str().unwrap().to_string();
    let reply = invited.call("join_pool", "", &invited.token, json!({"host": "127.0.0.1", "port": founder.net.port, "passphrase": code}));
    assert_eq!(reply["ok"], true, "{reply}");
    assert!(founder.is_member(&invited.fp()));
    assert_eq!(founder.member(&invited.fp()).unwrap()["by"], "join-code");
    assert_eq!(founder.pool(), invited.pool());
}

#[test]
fn open_stranger_gets_no_board_access() {
    let (founder, stranger) = (device(), device());
    enrol_phone_key(&founder, 1);
    {
        let mut node = founder.node.lock().unwrap();
        node.rig_bind_device_key();
        node.pool_create_device("home", Policy::Open, "").unwrap();
    }
    let (_, token) = founder.session("demo", "writer");
    founder.say("demo", &token, "private work");
    let reply = stranger.call("join_pool", "", &stranger.token, json!({"host": "127.0.0.1", "port": founder.net.port, "fingerprint": founder.fp()}));
    assert_eq!(reply["ok"], true, "{reply}");
    assert_eq!(founder.member(&stranger.fp()).unwrap()["by"], "open");
    assert_eq!(stranger.call("add_device", "", &stranger.token, json!({}))["ok"], false);
    assert!(!founder.node.lock().unwrap().shares("demo", &stranger.fp()));
    let mut peer = kit::govnode::link(&stranger, &founder);
    let listed = peer.call(&json!({"op": "boards"})).unwrap();
    assert!(!listed.to_string().contains("demo"), "{listed}");
}

#[test]
#[cfg(unix)]
fn founder_code_requires_the_token_owning_peer_lineage() {
    use poolhouse_node::lineage::{Anchor, Peer};
    let founder = device();
    founder.node.lock().unwrap().pool_create_device("home", Policy::Secure, "").unwrap();
    let holder = founder.node.lock().unwrap().tokens.resolve(&founder.token).unwrap().clone();
    let stale = founder.node.lock().unwrap().tokens.issue(&holder.board, &holder.name, &[Anchor { pid: u32::MAX, start: 1 }]).unwrap();
    assert_eq!(founder.call("add_device", "", &stale, json!({}))["ok"], false);
    let request = json!({"v": 1, "id": 1, "method": "add_device", "token": founder.token, "params": {}});
    assert_eq!(founder.net.call(&request, &Peer::none())["ok"], false);
}

#[test]
#[cfg(unix)]
fn moving_a_session_invalidates_its_old_founder_token() {
    let founder = device();
    founder.node.lock().unwrap().pool_create_device("home", Policy::Secure, "").unwrap();
    let mut node = founder.node.lock().unwrap();
    let holder = node.tokens.resolve(&founder.token).unwrap().clone();
    node.tokens.revoke_name(&holder.board, &holder.name).unwrap();
    let renewed = node.tokens.issue(&holder.board, &holder.name, &kit::me().lineage()).unwrap();
    drop(node);
    assert_eq!(founder.call("add_device", "", &founder.token, json!({}))["ok"], false);
    assert_eq!(founder.call("add_device", "", &renewed, json!({}))["ok"], true);
}

#[test]
fn ending_founder_signer_revokes_the_join_window_exemption() {
    use kit::gov::{advance, computer_admin, entry_after, make, take, HELD};
    let founder = device();
    kit::govnode::enrol_key_at(&founder, 1, poolhouse_node::gov::keys::Level::Computer);
    let fp = founder.fp();
    {
        let mut node = founder.node.lock().unwrap();
        node.pool_create_device("home", Policy::Secure, "").unwrap();
        let pool = node.members.gov_mut().unwrap();
        pool.clock.freeze();
        let entry = entry_after(computer_admin(1, "owner"), 2, pool);
        let enrollment = make(pool, "owner_enroll", json!({"entry": entry}), &[1]);
        take(pool, enrollment);
        advance(pool, HELD);
        let end = make(pool, "delegate_end", json!({"fingerprint": fp}), &[1]);
        take(pool, end);
        assert!(!pool.state().roster.admission_signers.contains_key(&fp));
    }
    let denied = founder.call("add_device", "", &founder.token, json!({}));
    assert_eq!(denied["ok"], false, "{denied}");
}

#[test]
fn only_a_main_session_of_the_founding_device_opens_a_window_without_the_person() {
    let founder = device();
    enrol_phone_key(&founder, 1);
    {
        let mut node = founder.node.lock().unwrap();
        node.rig_bind_device_key();
        node.pool_create_device("home", Policy::Secure, "").unwrap();
    }
    let (_, main) = founder.session("demo", "main-agent");
    let kid = founder.ok("register", "demo", &main, json!({"model": "claude-sonnet-5-5", "harness": "claude-code", "session": "its-subagent"}))["token"].as_str().unwrap().to_string();
    let refused = founder.call("add_device", "", &kid, json!({}));
    assert_eq!(refused["error"]["code"], "denied", "a subagent mints no join code: {refused}");
    assert!(refused["error"]["message"].as_str().unwrap().contains("main session"), "{refused}");
    assert_eq!(founder.call("add_device", "", "", json!({}))["ok"], false, "and a caller with no session none");
    assert!(founder.ok("add_device", "", &main, json!({}))["code"].is_string(), "the main session of the founding device does");
}

#[test]
#[cfg(unix)]
fn a_draft_requires_the_token_owning_peer_lineage() {
    use poolhouse_node::lineage::{Anchor, Peer};
    let founder = device();
    founder.node.lock().unwrap().pool_create_device("home", Policy::Secure, "").unwrap();
    let draft = json!({"op": "add_device", "args": {}});
    assert_eq!(founder.call("op_draft", "", &founder.token, draft.clone())["ok"], true, "the session's own process may draft");
    let holder = founder.node.lock().unwrap().tokens.resolve(&founder.token).unwrap().clone();
    let stale = founder.node.lock().unwrap().tokens.issue(&holder.board, &holder.name, &[Anchor { pid: u32::MAX, start: 1 }]).unwrap();
    let refused = founder.call("op_draft", "", &stale, draft.clone());
    assert_eq!(refused["error"]["code"], "denied", "a token whose process tree has ended drafts nothing: {refused}");
    let request = json!({"v": 1, "id": 1, "method": "op_draft", "token": founder.token, "params": draft});
    assert_eq!(founder.net.call(&request, &Peer::none())["ok"], false, "and neither does a process outside the one the token was registered from");
}
