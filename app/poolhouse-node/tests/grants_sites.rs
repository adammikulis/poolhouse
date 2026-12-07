//! Every action the node used to allow to any session is refused to a session no grant names, and works once one does:
//! the pool actions on a device, trust, and the task authority.

mod kit;

use kit::netkit::*;
use serde_json::{json, Value};

#[test]
fn a_grant_held_on_one_board_is_not_used_on_another_board_through_a_link() {
    let d = device();
    let (lead, lead_token) = d.session("boarda", "lead");
    d.allow("boarda", &lead_token, &lead, &["note_verify", "quarantine_release", "file_delete"]);
    let (other, other_token) = d.session("boardb", "other");
    d.allow("boardb", &other_token, &other, &["link_write"]);
    let note = d.ok("post", "boardb", &other_token, json!({"kind": "note", "fields": {"nkind": "fact", "title": "t", "body": "b", "verify_cmd": "echo hi"}}));
    let id = note["seq"].to_string();
    d.ok("link", "boardb", &other_token, json!({"to": "boarda", "channels": [], "mode": "rw"}));
    let reached = |method: &str, params: Value| d.call(method, "boardb", &lead_token, params);
    for (method, params) in [("note_verify", json!({"note": id, "exit": 0, "out_sha": "ab".repeat(32)})), ("quarantine_release", json!({"qid": "q-nothing"})),
                             ("file_delete", json!({"handle": "0".repeat(12)}))] {
        let reply = reached(method, params);
        assert_eq!(reply["error"]["code"], "denied", "{method}: the grant on boarda does not reach boardb: {reply}");
        assert!(reply["error"].get("grant").is_none(), "{method}: no grant on boardb would be named for a board the session does not hold a token for: {reply}");
    }
    let log = d.ok("grant_log", "boarda", &lead_token, json!({"limit": 200}))["log"].clone();
    assert!(log.as_array().unwrap().iter().all(|e| e["op"] != "use"), "boarda's grants were not spent on boardb: {log}");
    let notes = d.ok("notes", "boardb", &other_token, json!({}));
    assert_eq!(notes["notes"][0]["trust"], "agent-claimed", "boardb's note was not verified: {notes}");
}
