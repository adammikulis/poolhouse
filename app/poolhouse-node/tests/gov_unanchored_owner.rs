//! A first owner claim needs both the owner and the founding device.
mod kit;
use ed25519_dalek::Signer;
use kit::gov::*;
use poolhouse_node::fsutil::hex;
use poolhouse_node::gov::charter::{Charter, DeviceFounder};
use poolhouse_node::gov::pool::Ingest;
use poolhouse_node::membership::Policy;
use poolhouse_node::poolops::wall_ms;
use serde_json::json;

fn genesis() -> Charter {
    let mut c = Charter::new("home", Policy::Secure, "", vec![], first_of(&ident(FIRST).der), wall_ms());
    c.device_founder = Some(DeviceFounder { owner_public: String::new(), nonce: "01".repeat(16), signature: String::new() });
    let sig = hex(&kit::key(FIRST).sign(&c.device_founder_message()).to_bytes());
    c.device_founder.as_mut().unwrap().signature = sig;
    c
}

#[test]
fn first_owner_needs_both_signatures() {
    let (_dir, mut pool) = pool_of(&genesis());
    let entry = entry_after(computer_admin(7, "owner"), 2, &pool);
    let owner_only = make(&pool, "owner_enroll", json!({"entry": entry}), &[7]);
    assert!(matches!(take(&mut pool, owner_only.clone()), Ingest::Refused(_)));
    let mut both = owner_only;
    device_sign(&mut both, FIRST);
    assert!(!matches!(take(&mut pool, both), Ingest::Refused(_)));
    advance(&mut pool, HELD);
    assert_eq!(admins(&pool), vec![public(7)]);
}

#[test]
fn only_local_person_can_ask_device_to_cosign() {
    let device = kit::netkit::device();
    kit::govnode::enrol_phone_key(&device, 7);
    let proof = kit::proof_in(device.dir.path());
    let person = device.ok("register_person", "demo", "", json!({"session": "person", "proof": proof}))["token"].as_str().unwrap().to_owned();
    let mut node = device.node.lock().unwrap();
    let mut c = Charter::new("home", Policy::Secure, "", vec![], first_of(&node.cert.der), wall_ms());
    c.device_founder = Some(DeviceFounder { owner_public: String::new(), nonce: "02".repeat(16), signature: String::new() });
    let sig = hex(&node.key.sign(&c.device_founder_message()).to_bytes());
    c.device_founder.as_mut().unwrap().signature = sig;
    let pool = poolhouse_node::gov::pool::GovPool::create(&node.dir, c.found_act()).unwrap();
    node.members = poolhouse_node::membership::Pool::governed(pool);
    assert!(node.owner_claim_draft(&device.token, &public(7), "owner", "key").is_err());
    node.asking = poolhouse_node::lineage::Asking::of(&person, &poolhouse_node::lineage::Peer::none());
    if poolhouse_node::lineage::ENFORCED { assert!(node.owner_claim_draft(&person, &public(7), "owner", "key").is_err()); }
    if poolhouse_node::lineage::ENFORCED {
        let holder = node.tokens.resolve(&person).unwrap().clone();
        let sibling = node.tokens.issue(&holder.board, &holder.name, &[poolhouse_node::lineage::Anchor { pid: u32::MAX, start: 1 }]).unwrap();
        node.asking = poolhouse_node::lineage::Asking::of(&sibling, &kit::me());
        assert!(node.owner_claim_draft(&sibling, &public(7), "owner", "key").is_err());
    }
    node.asking = poolhouse_node::lineage::Asking::of(&person, &kit::me());
    let draft = node.owner_claim_draft(&person, &public(7), "owner", "key").unwrap();
    let mut entry = draft["entry"].clone();
    let bytes = poolhouse_node::fsutil::unhex(draft["acceptance_bytes"].as_str().unwrap()).unwrap();
    entry["acceptance"] = json!(poolhouse_node::gov::signer::RigSigner::sign_as(7, &bytes));
    assert!(node.owner_claim_act(&device.token, entry.clone()).is_err());
    let prepared = node.owner_claim_act(&person, entry).unwrap();
    let mut act: poolhouse_node::gov::act::Act = serde_json::from_value(prepared["act"].clone()).unwrap();
    let owner_sig = poolhouse_node::gov::signer::RigSigner::sign_as(7, &act.sign_bytes());
    act.add_signature(poolhouse_node::gov::act::ActSig { kind: poolhouse_node::gov::act::SigKind::Admin, key: public(7), sig: owner_sig });
    let doc = serde_json::to_value(&act).unwrap();
    assert!(node.owner_claim(&device.token, &doc).is_err());
    let mut foreign = doc.clone();
    foreign["pool"] = json!("00".repeat(16));
    assert!(node.owner_claim(&person, &foreign).is_err());
    assert!(node.owner_claim(&person, &doc).is_ok());
    assert!(node.owner_claim(&person, &doc).is_err());
}
