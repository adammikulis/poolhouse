//! Agent device founding uses no person credential or person approval.
mod kit;
use serde_json::json;

#[test]
fn a_live_agent_can_found_with_a_node_owned_admission_signer() {
    let device = kit::netkit::device();
    kit::govnode::enrol_phone_key(&device, 1);
    let (_, agent) = device.session("demo", "founding-agent");
    let without_session = device.call("pool_create", "", "", json!({"title":"home", "policy":"secure", "project":""}));
    assert_eq!(without_session["error"]["code"], "denied");
    let made = device.call("pool_create", "", &agent, json!({"title":"home", "policy":"secure", "project":""}));
    assert_eq!(made["ok"], true, "the agent can found without a person credential: {made}");
    let node = device.node.lock().unwrap();
    let charter = &node.members.gov().unwrap().state().chain.epochs[0].charter;
    assert!(charter.device_founder.is_some());
    assert!(charter.admins.is_empty(), "the admission signer is not a person administrator");
}
