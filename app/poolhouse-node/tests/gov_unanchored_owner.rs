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

#[test]
fn concurrent_owner_claims_persist_one_winner_across_restart() {
    use std::sync::{Arc, Barrier};
    let device = kit::netkit::device();
    kit::govnode::enrol_phone_key(&device, 7);
    kit::govnode::enrol_phone_key(&device, 8);
    let proof = kit::proof_in(device.dir.path());
    let person = device.ok("register_person", "demo", "", json!({"session": "person", "proof": proof}))["token"].as_str().unwrap().to_owned();
    let mut node = device.node.lock().unwrap();
    let mut c = Charter::new("home", Policy::Secure, "", vec![], first_of(&node.cert.der), wall_ms());
    c.device_founder = Some(DeviceFounder { owner_public: String::new(), nonce: "03".repeat(16), signature: String::new() });
    let sig = hex(&node.key.sign(&c.device_founder_message()).to_bytes());
    c.device_founder.as_mut().unwrap().signature = sig;
    let pool = poolhouse_node::gov::pool::GovPool::create(&node.dir, c.found_act()).unwrap();
    node.members = poolhouse_node::membership::Pool::governed(pool);
    // A fully signed but invalid prior entry is retained as void and must not
    // prevent the person from correcting their claim.
    let pool = node.members.gov().unwrap();
    let mut bad = entry_after(phone_admin(7, "owner_a"), 2, pool);
    bad.acceptance = poolhouse_node::gov::signer::RigSigner::sign_as(8, b"not the accepted listing");
    let mut void_act = make(pool, "owner_enroll", json!({"entry": bad}), &[7]);
    let sig = hex(&node.key.sign(&void_act.sign_bytes()).to_bytes());
    void_act.add_signature(poolhouse_node::gov::act::ActSig { kind: poolhouse_node::gov::act::SigKind::Device, key: node.cert.fingerprint(), sig });
    let result = node.pool_submit(&serde_json::to_value(&void_act).unwrap()).unwrap();
    assert_eq!(result["status"], "void");
    let mut claims = Vec::new();
    for seed in [7, 8] {
        let pool = node.members.gov().unwrap();
        let entry = entry_after(phone_admin(seed, if seed == 7 { "owner_a" } else { "owner_b" }), 2, pool);
        let act = make(pool, "owner_enroll", json!({"entry": entry}), &[seed]);
        claims.push(serde_json::to_value(act).unwrap());
    }
    let pool_id = node.members.gov().unwrap().id.clone();
    drop(node);
    let barrier = Arc::new(Barrier::new(3));
    let mut threads = Vec::new();
    for claim in claims {
        let node = device.node.clone();
        let person = person.clone();
        let barrier = barrier.clone();
        threads.push(std::thread::spawn(move || {
            barrier.wait();
            let mut node = node.lock().unwrap();
            node.asking = poolhouse_node::lineage::Asking::of(&person, &kit::me());
            let result = node.owner_claim(&person, &claim);
            node.asking = poolhouse_node::lineage::Asking::default();
            result
        }));
    }
    barrier.wait();
    let results: Vec<_> = threads.into_iter().map(|t| t.join().unwrap()).collect();
    assert_eq!(results.iter().filter(|result| result.is_ok()).count(), 1, "one concurrent claim wins");
    let accepted = results.into_iter().find_map(Result::ok).unwrap();
    let accepted_act: poolhouse_node::gov::act::Act = serde_json::from_value(accepted["act"].clone()).unwrap();
    let path = device.dir.path().join("pools").join(pool_id);
    let mut reopened = poolhouse_node::gov::pool::GovPool::load(&path).unwrap();
    assert!(matches!(reopened.status(&accepted_act.id()), poolhouse_node::gov::pool::ActStatus::Pending));
    assert!(matches!(take(&mut reopened, accepted_act.clone()), Ingest::Known));
    advance(&mut reopened, HELD);
    assert_eq!(admins(&reopened), accepted_act.admin_keys().iter().map(|key| key.to_string()).collect::<Vec<_>>());
    reopened.save().unwrap();
    drop(reopened);
    let mut reopened = poolhouse_node::gov::pool::GovPool::load(&path).unwrap();
    assert_eq!(admins(&reopened), accepted_act.admin_keys().iter().map(|key| key.to_string()).collect::<Vec<_>>());
    assert!(matches!(take(&mut reopened, accepted_act), Ingest::Known));
}
