//! A registered session of a member device uses what the pool offers with no grant, and a caller with no session gets nothing.

mod kit;

use kit::govnode::*;
use serde_json::json;

#[test]
fn a_helper_with_no_grant_syncs_shares_boards_and_opens_a_window() {
    let (a, b, _) = pool_of_three();
    let lead = a.session("demo", "an-agent").1;
    let helper = a.ok("register", "demo", &lead, json!({"model": "claude-haiku-5-5", "harness": "claude-code", "session": "kid"}))["token"].as_str().unwrap().to_string();
    a.ok("sync_now", "", &helper, json!({}));
    a.ok("board_share", "", &helper, json!({"device": b.fp(), "board": "demo", "shared": true}));
    let window = a.ok("add_device", "", &helper, json!({}));
    assert!(window["code"].is_string(), "{window}");
}

#[test]
fn a_caller_with_no_session_changes_nothing() {
    let (a, b, _) = pool_of_three();
    for (method, params) in [("sync_now", json!({})), ("add_device", json!({})), ("pool_leave", json!({})),
                             ("board_share", json!({"device": b.fp(), "shared": false})), ("member_remove", json!({"fingerprint": b.fp()}))] {
        for token in ["", "not-a-token"] {
            let reply = a.call(method, "", token, params.clone());
            assert_eq!(reply["ok"], false, "{method} {token:?}: {reply}");
        }
    }
    assert!(a.is_member(&b.fp()));
    assert!(a.node.lock().unwrap().facts.join_code_until_ms == 0, "no window opened");
}
