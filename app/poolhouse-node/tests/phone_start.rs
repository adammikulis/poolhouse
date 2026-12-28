//! What a phone asks before it starts its node with nobody opening the app.

mod kit;

use kit::gov::person;
use kit::govnode::{found, ANN};
use kit::netkit::device;
use poolhouse_node::membership::active_member;
use serde_json::json;

#[test]
fn a_device_is_an_active_member_only_while_it_is_in_a_pool() {
    let a = device();
    assert!(!active_member(a.dir.path()).unwrap(), "a pool of one is nothing to start for");
    found(&a, person(ANN, "ann"), "secure");
    assert!(active_member(a.dir.path()).unwrap(), "the device that founded a pool is in it");
    a.ok("pool_leave", "", &a.token, json!({}));
    assert!(!active_member(a.dir.path()).unwrap(), "and is not once it left, though the pool's record stays");
}
