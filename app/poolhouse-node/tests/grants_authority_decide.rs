//! A key that is no admin key of the pool decides nothing: for each kind of request and each way of answering it that the request
//! offers, the answer is refused and the request and the ledger of answers are as they were.
mod kit;

use ed25519_dalek::Signer;
use kit::grants::{agent, now_ms};
use kit::pool::{found, Founded};
use poolhouse_node::approvals::{challenge, decide::view};
use poolhouse_node::fsutil::hex;
use serde_json::json;

fn state(pool: &Founded, id: &str) -> String {
    pool.rig.node.lock().unwrap().approvals.get(id).unwrap().state.clone()
}

#[test]
fn a_key_that_is_no_admin_key_decides_no_kind_of_request_in_any_way_it_offers() {
    let pool = found();
    let outsider = agent();
    pool.rig.node.lock().unwrap().persons.add(&outsider.public(), "a laptop", now_ms()).unwrap();
    let declined = pool.request("note_verify", "*");
    assert_eq!(kit::ok(pool.answer(&pool.phone, &declined, "deny"))["state"], "denied");
    let again = pool.request("note_verify", "*");
    let (_, other) = pool.rig.session("demo", "other");
    let grant = kit::ok(pool.rig.ask("demo", &other, json!([kit::phone::ask("sync_now", "*")]), json!({})))["id"].as_str().unwrap().to_string();
    let ledger = || std::fs::read(pool.rig.dir.path().join("answered.json")).ok();
    let before = ledger();
    let table = [("a grant", &grant, vec!["approve", "deny", "block"]), ("a grant asked again after a decline", &again, vec!["approve_repeat", "deny", "block"])];
    for (what, id, decisions) in table {
        let seen = {
            let node = pool.rig.node.lock().unwrap();
            view(&node, node.approvals.get(id).unwrap())
        };
        for decision in decisions {
            let bytes = challenge::bytes(&seen["challenge"], decision, &outsider.fingerprint());
            let body = json!({"id": id, "decision": decision, "key": outsider.fingerprint(), "sig": hex(&outsider.key.sign(&bytes).to_bytes())});
            let refused = pool.rig.decide(body);
            assert!(Founded::denial(&refused).contains("not an admin key of this pool"), "{what}, {decision}: {refused}");
            assert_eq!(state(&pool, id), "pending", "{what}, {decision}: the request still waits for an admin");
        }
    }
    assert_eq!(ledger(), before, "no refused answer was counted as a decline, a hold or a block");
}
