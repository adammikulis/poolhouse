//! Preparing owner enrollment does not use a person's private key.
mod kit;
use kit::gov::public;
use kit::govnode::enrol_key_at;
use kit::netkit::device;
use poolhouse_node::fsutil::unhex;
use poolhouse_node::gov::signer::RigSigner;
use poolhouse_node::membership::Policy;
use serde_json::json;

#[test]
fn owner_enrollment_draft_binds_the_committed_key_to_this_pool() {
    let device = device();
    enrol_key_at(&device, 7, poolhouse_node::gov::keys::Level::Computer);
    let mut node = device.node.lock().unwrap();
    node.pool_create_device("home", Policy::Secure, "").unwrap();
    let draft = node.owner_enrollment_draft("owner", "owner key").unwrap();
    assert_eq!(draft["entry"]["key"], public(7));
    let mut entry = draft["entry"].clone();
    let bytes = unhex(draft["acceptance_bytes"].as_str().unwrap()).unwrap();
    entry["acceptance"] = json!(RigSigner::sign_as(7, &bytes));
    let valid_entry = entry.clone();
    let prepared = node.owner_enrollment_act(None, entry.clone()).unwrap();
    let mut overstated = entry.clone();
    overstated["claim"]["method"] = json!("file");
    assert!(node.owner_enrollment_act(None, overstated).is_err());
    assert_eq!(prepared["act"]["kind"], "owner_enroll");
    entry["acceptance"] = json!(RigSigner::sign_as(8, &bytes));
    assert!(node.owner_enrollment_act(None, entry).is_err());
    let mut act: poolhouse_node::gov::act::Act = serde_json::from_value(prepared["act"].clone()).unwrap();
    let sig = RigSigner::sign_as(7, &act.sign_bytes());
    act.add_signature(poolhouse_node::gov::act::ActSig { kind: poolhouse_node::gov::act::SigKind::Admin, key: public(7), sig });
    assert!(node.pool_submit(&serde_json::to_value(act).unwrap()).is_ok());
    let fingerprint = poolhouse_node::gov::keys::fingerprint_of(&public(7));
    node.persons.remove(&fingerprint, 1000).unwrap();
    assert!(node.owner_enrollment_act(None, valid_entry).is_err());
}
