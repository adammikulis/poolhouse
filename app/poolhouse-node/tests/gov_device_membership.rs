//! A verified device genesis admits its founding device without an admin key.
mod kit;
use kit::gov::{ident, public, FIRST};
use poolhouse_node::gov::charter::{Charter, DeviceFounder, First};
use poolhouse_node::gov::pool::GovPool;
use poolhouse_node::gov::signer::RigSigner;
use poolhouse_node::membership::{Policy, Status};
use poolhouse_node::poolops::wall_ms;

#[test]
fn device_genesis_admits_first_device_before_and_after_reload() {
    let device = ident(FIRST);
    let mut charter = Charter::new("home", Policy::Secure, "", vec![], First::of(&device.der, "first"), wall_ms());
    charter.device_founder = Some(DeviceFounder { owner_public: public(1), nonce: "01".repeat(16), signature: String::new() });
    let signature = RigSigner::sign_as(FIRST, &charter.device_founder_message());
    charter.device_founder.as_mut().unwrap().signature = signature;
    let dir = tempfile::tempdir().unwrap();
    let pool = GovPool::create(dir.path(), charter.found_act()).unwrap();
    let check = |pool: &GovPool| assert_eq!(pool.devices().get(&device.fingerprint()).map(|d| d.status), Some(Status::Active));
    check(&pool);
    let path = dir.path().join("pools").join(&pool.id);
    drop(pool);
    check(&GovPool::load(&path).unwrap());
}

#[test]
fn device_founder_can_admit_after_thirty_days_until_owner_ends_it() {
    use kit::gov::{advance, computer_admin, device_sign, entry_after, is_member, make, take, HELD, DAY};
    use poolhouse_node::gov::pool::Ingest;
    use serde_json::json;
    let device = ident(FIRST);
    let guest = ident(5);
    let mut charter = Charter::new("home", Policy::Secure, "", vec![], First::of(&device.der, "first").admission_signer_enabled(), wall_ms());
    charter.device_founder = Some(DeviceFounder { owner_public: public(1), nonce: "01".repeat(16), signature: String::new() });
    let signature = RigSigner::sign_as(FIRST, &charter.device_founder_message());
    charter.device_founder.as_mut().unwrap().signature = signature;
    let dir = tempfile::tempdir().unwrap();
    let mut pool = GovPool::create(dir.path(), charter.found_act()).unwrap();
    pool.clock.freeze();
    advance(&mut pool, 31 * DAY);
    assert!(pool.state().roster.admission_signers.contains_key(&device.fingerprint()));
    let owner = entry_after(computer_admin(1, "owner"), 2, &pool);
    let enroll = make(&pool, "owner_enroll", json!({"entry": owner}), &[1]);
    assert!(!matches!(take(&mut pool, enroll), Ingest::Refused(_)));
    advance(&mut pool, HELD);
    let end = make(&pool, "delegate_end", json!({"fingerprint": device.fingerprint()}), &[1]);
    assert!(!matches!(take(&mut pool, end), Ingest::Refused(_)));
    assert!(!pool.state().roster.admission_signers.contains_key(&device.fingerprint()));
    let mut admit = pool.new_act("admit", kit::gov::admit_body(&guest, "guest", "join-code", "", &pool.id), wall_ms()).unwrap();
    device_sign(&mut admit, FIRST);
    take(&mut pool, admit);
    assert!(!is_member(&pool, &guest));
}
