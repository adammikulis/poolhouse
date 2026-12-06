//! A device founder is an admission signer, never an administrator.
mod kit;
use kit::gov::{ident, public, FIRST};
use poolhouse_node::gov::charter::{Charter, DeviceFounder, First};
use poolhouse_node::gov::pool::founding;
use poolhouse_node::gov::signer::RigSigner;
use poolhouse_node::membership::Policy;
use poolhouse_node::poolops::wall_ms;

fn genesis() -> Charter {
    let first = ident(FIRST);
    let mut charter = Charter::new("home", Policy::Secure, "", vec![], First::of(&first.der, "first"), wall_ms());
    charter.device_founder = Some(DeviceFounder { owner_public: public(1), nonce: "01".repeat(16), signature: String::new() });
    let signature = RigSigner::sign_as(FIRST, &charter.device_founder_message());
    charter.device_founder.as_mut().unwrap().signature = signature;
    charter
}

#[test]
fn device_genesis_binds_owner_policy_and_first_device() {
    let charter = genesis();
    assert!(founding(&charter.found_act()).is_ok());
    let mut changed = charter.clone();
    changed.policy = Policy::Open;
    assert!(founding(&changed.found_act()).is_err());
    changed = charter.clone();
    changed.device_founder.as_mut().unwrap().owner_public = public(2);
    assert!(founding(&changed.found_act()).is_err());
    changed = charter.clone();
    changed.first = First::of(&ident(3).der, "first");
    assert!(founding(&changed.found_act()).is_err());
}

#[test]
fn device_founder_cannot_add_person_admin_to_its_genesis() {
    let mut charter = genesis();
    charter.admins = kit::gov::charter(&[kit::gov::phone_admin(1, "owner")], Policy::Secure, poolhouse_node::gov::charter::Unit::Person).admins;
    assert!(founding(&charter.found_act()).is_err());
}

#[test]
fn node_founder_uses_an_enrolled_public_key_and_never_replaces_a_pool() {
    let device = kit::netkit::device();
    kit::govnode::enrol_key_at(&device, 1, poolhouse_node::gov::keys::Level::Computer);
    let mut node = device.node.lock().unwrap();
    let made = node.pool_create_device("home", Policy::Secure, "").unwrap();
    let genesis = &node.members.gov().unwrap().state().chain.epochs[0].charter;
    assert_eq!(genesis.device_founder.as_ref().unwrap().owner_public, public(1));
    assert!(genesis.admins.is_empty());
    assert!(node.pool_create_device("other", Policy::Secure, "").is_err());
    assert_eq!(node.members.gov().unwrap().id, made["pool"].as_str().unwrap());
}

#[test]
fn a_device_cannot_name_itself_as_owner_or_forge_its_signature() {
    let mut charter = genesis();
    charter.device_founder.as_mut().unwrap().owner_public = public(FIRST);
    let sig = RigSigner::sign_as(FIRST, &charter.device_founder_message());
    charter.device_founder.as_mut().unwrap().signature = sig;
    assert!(founding(&charter.found_act()).is_err());
    charter = genesis();
    let sig = RigSigner::sign_as(2, &charter.device_founder_message());
    charter.device_founder.as_mut().unwrap().signature = sig;
    assert!(founding(&charter.found_act()).is_err());
}

#[test]
fn founding_without_an_enrolled_owner_keeps_governance_unclaimed() {
    let device = kit::netkit::device();
    let mut node = device.node.lock().unwrap();
    node.pool_create_device("home", Policy::Secure, "").unwrap();
    let genesis = &node.members.gov().unwrap().state().chain.epochs[0].charter;
    assert!(genesis.device_founder.as_ref().unwrap().owner_public.is_empty());
    assert!(genesis.admins.is_empty());
}
