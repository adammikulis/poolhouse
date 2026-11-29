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
