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

#[test]
fn owner_claim_is_available_only_to_the_person_session() {
    use poolhouse_node::gov::signer::RigSigner;
    let device = kit::netkit::device();
    let (_, agent) = device.session("demo", "founder");
    assert_eq!(device.call("pool_create", "", &agent, json!({"title":"home", "policy":"secure", "project":""}))["ok"], true);
    kit::govnode::enrol_phone_key(&device, 7);
    let proof = kit::proof_in(device.dir.path());
    let person = device.ok("register_person", "demo", "", json!({"session":"person", "proof":proof}))["token"].as_str().unwrap().to_owned();
    let public = kit::gov::public(7);
    let params = json!({"public":public, "person":"owner", "key_label":"key"});
    assert_eq!(device.call("owner_claim_draft", "", &agent, params.clone())["error"]["code"], "denied");
    let draft = device.ok("owner_claim_draft", "", &person, params);
    let mut entry = draft["entry"].clone();
    let bytes = poolhouse_node::fsutil::unhex(draft["acceptance_bytes"].as_str().unwrap()).unwrap();
    entry["acceptance"] = json!(RigSigner::sign_as(7, &bytes));
    let prepared = device.ok("owner_claim_act", "", &person, json!({"entry":entry}));
    let mut act: poolhouse_node::gov::act::Act = serde_json::from_value(prepared["act"].clone()).unwrap();
    let sig = RigSigner::sign_as(7, &act.sign_bytes());
    act.add_signature(poolhouse_node::gov::act::ActSig { kind: poolhouse_node::gov::act::SigKind::Admin, key: public, sig });
    let doc = serde_json::to_value(act).unwrap();
    assert_eq!(device.call("owner_claim", "", &agent, json!({"act":doc}))["error"]["code"], "denied");
    assert_eq!(device.call("owner_claim", "", &person, json!({"act":doc}))["ok"], true);
}
