//! A device founder cannot grant itself owner governance; the committed owner must accept it.
mod kit;

use ed25519_dalek::Signer;
use kit::gov::*;
use poolhouse_node::fsutil::hex;
use poolhouse_node::gov::charter::{Charter, DeviceFounder, Unit};
use poolhouse_node::gov::pool::Ingest;
use poolhouse_node::membership::Policy;
use poolhouse_node::poolops::wall_ms;
use serde_json::json;

const OWNER: u8 = 7;
const ATTACKER: u8 = 8;

fn genesis() -> Charter {
    let mut c = Charter::new("home", Policy::Secure, "", vec![], first_of(&ident(FIRST).der), wall_ms());
    c.thresholds.unit = Unit::Person;
    c.device_founder = Some(DeviceFounder { owner_public: public(OWNER), nonce: "01".repeat(16), signature: String::new() });
    let sig = hex(&kit::key(FIRST).sign(&c.device_founder_message()).to_bytes());
    c.device_founder.as_mut().unwrap().signature = sig;
    c
}

#[test]
fn only_the_committed_owner_can_establish_governance_and_the_transition_survives_restart() {
    let (dir, mut g) = pool_of(&genesis());
    let owner = entry_after(computer_admin(OWNER, "owner"), 2, &g);
    let attacker = entry_after(computer_admin(ATTACKER, "other"), 2, &g);
    let mut forged = make(&g, "owner_enroll", json!({"entry": attacker}), &[ATTACKER]);
    device_sign(&mut forged, FIRST);
    assert!(matches!(take(&mut g, forged), Ingest::Refused(_)));
    let wrong_signer = make(&g, "owner_enroll", json!({"entry": owner}), &[ATTACKER]);
    assert!(matches!(take(&mut g, wrong_signer), Ingest::Refused(_)));
    let valid = make(&g, "owner_enroll", json!({"entry": owner}), &[OWNER]);
    let replay = valid.clone();
    assert!(!matches!(take(&mut g, valid), Ingest::Refused(_)));
    advance(&mut g, HELD);
    assert_eq!(admins(&g), vec![public(OWNER)]);
    g.save().unwrap();
    let path = dir.path().join("pools").join(&g.id);
    drop(g);
    let mut recovered = poolhouse_node::gov::pool::GovPool::load(&path).unwrap();
    assert_eq!(admins(&recovered), vec![public(OWNER)]);
    assert!(matches!(take(&mut recovered, replay), Ingest::Known));
    assert_eq!(admins(&recovered), vec![public(OWNER)]);
}

#[test]
fn owner_acceptance_is_bound_to_the_exact_pool_and_charter() {
    let (_dir, mut pool) = pool_of(&genesis());
    let mut other = genesis();
    other.device_founder.as_mut().unwrap().nonce = "02".repeat(16);
    let sig = hex(&kit::key(FIRST).sign(&other.device_founder_message()).to_bytes());
    other.device_founder.as_mut().unwrap().signature = sig;
    let foreign = entry_on(computer_admin(OWNER, "owner"), 2, &other.pool_id(), &other.hash());
    let act = make(&pool, "owner_enroll", json!({"entry": foreign}), &[OWNER]);
    assert!(matches!(take(&mut pool, act), Ingest::Refused(_)));
    assert!(admins(&pool).is_empty());
}
