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
