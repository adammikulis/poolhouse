//! Which phones a device in a pool takes, tells and lets read: the phone of a listed admin key joins with its code and its key's proof, any other
//! phone waits for an admin phone, only an admin phone is told or shown a request, and an admin key leaves only through an admin removal.
mod kit;

use kit::grants::{agent, fresh_nonce, my_anchor, now_ms};
use kit::phone::FakePhone;
use kit::pool::{found, Founded};
use kit::*;
use poolhouse_node::approvals::challenge;
use poolhouse_node::grants::authority::Authority;
use serde_json::json;

const LISTED_KEY: &str = "leaves through an admin removal";

fn authority(pool: &Founded) -> Vec<String> {
    Authority::of(&pool.rig.node.lock().unwrap()).authority()
}

fn hex_sign(pool: &Founded, bytes: &[u8]) -> String {
    use ed25519_dalek::Signer;
    poolhouse_node::fsutil::hex(&pool.typed.key.sign(bytes).to_bytes())
}

#[test]
fn a_key_the_charter_lists_is_not_unenrolled_and_a_refused_request_spends_no_nonce() {
    let pool = found();
    let (device, phone) = (pool.rig.device(), pool.phone.fingerprint());
    let nonce = fresh_nonce();
    let refused = pool.rig.call("person_unenroll", "", &pool.token, pool.typed.unenroll_params_with(&phone, &device, now_ms(), &nonce, &my_anchor()));
    assert!(Founded::denial(&refused).contains(LISTED_KEY), "{refused}");
    let own = pool.rig.call("person_unenroll", "", &pool.token, pool.typed.unenroll_params(&pool.typed.fingerprint(), &device));
    assert!(Founded::denial(&own).contains(LISTED_KEY), "a weak listed key leaves through an admin removal too: {own}");
    {
        let mut node = pool.rig.node.lock().unwrap();
        assert!(node.persons.get(&phone).is_some() && !node.persons.was_removed(&phone));
        assert!(node.persons.once(&nonce, now_ms()).unwrap(), "the refused request spent no nonce");
    }
    let outsider = agent();
    pool.rig.node.lock().unwrap().persons.add(&outsider.public(), "a laptop", now_ms()).unwrap();
    ok(pool.rig.call("person_unenroll", "", &pool.token, pool.typed.unenroll_params(&outsider.fingerprint(), &device)));
}

#[test]
fn a_second_listed_phone_approves_live_and_a_device_that_forgets_it_ignores_what_it_approved() {
    let pool = found();
    let mut second = FakePhone::new("second phone");
    pool.rig.add(&second);
    pool.add_admin(&second);
    assert_eq!(authority(&pool).len(), 2, "both phones are admin keys here");
    assert_eq!(pool.approve_with(&second, "sync_now", "*")["state"], "approved");
    let gid = pool.gids().remove(0);
    assert_eq!(pool.state(&gid).0, "live", "the second listed phone's approval counts");
    pool.rig.node.lock().unwrap().persons.remove(&second.fingerprint(), now_ms()).unwrap();
    let (state, why) = pool.state(&gid);
    assert_eq!(state, "ignored");
    assert!(why.contains("does not hold that key"), "{why}");
    assert_eq!(authority(&pool), vec![pool.phone.fingerprint()], "the authority shrinks to the key this device still knows");
}
