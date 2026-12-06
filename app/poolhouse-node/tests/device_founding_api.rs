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

#[test]
fn pool_status_reports_owner_claim_availability() {
    let device = kit::netkit::device();
    let (_, agent) = device.session("demo", "founder");
    assert_eq!(device.call("pool_create", "", &agent, json!({"title":"home", "policy":"secure", "project":""}))["ok"], true);
    let status = device.ok("pool_status", "", "", json!({}));
    assert_eq!(status["governance"]["owner_claim"], "unanchored");
}

#[test]
fn anchored_owner_draft_requires_the_person_session() {
    let device = kit::netkit::device();
    kit::govnode::enrol_key_at(&device, 7, poolhouse_node::gov::keys::Level::Computer);
    let (_, agent) = device.session("demo", "founder");
    assert_eq!(device.call("pool_create", "", &agent, json!({"title":"home", "policy":"secure", "project":""}))["ok"], true);
    assert_eq!(device.ok("pool_status", "", "", json!({}))["governance"]["owner_claim"], "anchored");
    let request = json!({"person":"owner", "key_label":"key"});
    assert_eq!(device.call("owner_enrollment_draft", "", &agent, request.clone())["error"]["code"], "denied");
    let proof = kit::proof_in(device.dir.path());
    let person = device.ok("register_person", "demo", "", json!({"session":"person", "proof":proof}))["token"].as_str().unwrap().to_owned();
    assert!(device.ok("owner_enrollment_draft", "", &person, request)["acceptance_bytes"].is_string());
}

#[test]
fn only_the_person_can_provision_an_owner_key_for_this_pool() {
    let device = kit::netkit::device();
    let (_, agent) = device.session("demo", "founder");
    assert_eq!(device.call("pool_create", "", &agent, json!({"title":"home", "policy":"secure", "project":""}))["ok"], true);
    { let mut node = device.node.lock().unwrap(); node.firsts = poolhouse_node::presence::Firsts::new(Box::new(kit::SaysYesAtAPrompt)); }
    let status = device.ok("pool_status", "", "", json!({}));
    let pool = status["pool"].as_str().unwrap();
    let charter = status["governance"]["charter_hash"].as_str().unwrap();
    let public = kit::gov::public(7);
    let message = format!("poolhouse/owner-provision/v1:{pool}:{charter}:{public}");
    let proof = poolhouse_node::gov::signer::RigSigner::sign_as(7, message.as_bytes());
    let req = json!({"pool":pool, "charter":charter, "public":public, "proof":proof, "sealed":true});
    assert_eq!(device.call("owner_provision", "", &agent, req.clone())["error"]["code"], "denied");
    let proof = kit::proof_in(device.dir.path());
    let person = device.ok("register_person", "demo", "", json!({"session":"person", "proof":proof}))["token"].as_str().unwrap().to_owned();
    let mut wrong = req.clone();
    wrong["charter"] = json!("00".repeat(32));
    assert_eq!(device.call("owner_provision", "", &person, wrong)["error"]["code"], "denied");
    let mut wrong_proof = req.clone();
    wrong_proof["proof"] = json!("00".repeat(64));
    assert_eq!(device.call("owner_provision", "", &person, wrong_proof)["error"]["code"], "denied");
    let mut unsealed = req.clone();
    unsealed["sealed"] = json!(false);
    assert_eq!(device.call("owner_provision", "", &person, unsealed)["error"]["code"], "denied");
    let made = device.ok("owner_provision", "", &person, req.clone());
    assert_eq!(made["public"], public);
    assert_eq!(device.ok("owner_provision", "", &person, req)["public"], public);
}

#[test]
fn two_enrolled_counting_keys_leave_the_pool_unanchored_so_no_choice_between_them_is_committed() {
    let device = kit::netkit::device();
    kit::govnode::enrol_phone_key(&device, 7);
    kit::govnode::enrol_phone_key(&device, 8);
    let (_, agent) = device.session("demo", "founder");
    assert_eq!(device.call("pool_create", "", &agent, json!({"title":"home", "policy":"secure", "project":""}))["ok"], true);
    assert_eq!(device.ok("pool_status", "", "", json!({}))["governance"]["owner_claim"], "unanchored");
    let node = device.node.lock().unwrap();
    let founder = node.members.gov().unwrap().state().chain.epochs[0].charter.device_founder.clone().unwrap();
    assert!(founder.owner_public.is_empty(), "the charter names no owner key it would later demand");
}

#[test]
fn a_lone_phone_key_is_not_committed_as_the_owner_and_the_owner_claim_still_succeeds() {
    use poolhouse_node::gov::signer::RigSigner;
    let device = kit::netkit::device();
    kit::govnode::enrol_phone_key(&device, 7);
    let (_, agent) = device.session("demo", "founder");
    assert_eq!(device.call("pool_create", "", &agent, json!({"title":"home", "policy":"secure", "project":""}))["ok"], true);
    assert_eq!(device.ok("pool_status", "", "", json!({}))["governance"]["owner_claim"], "unanchored", "no phone signs an owner's enrolment, so no phone key is committed");
    {
        let node = device.node.lock().unwrap();
        let founder = node.members.gov().unwrap().state().chain.epochs[0].charter.device_founder.clone().unwrap();
        assert!(founder.owner_public.is_empty(), "the charter names no key this computer cannot sign with");
    }
    let proof = kit::proof_in(device.dir.path());
    let person = device.ok("register_person", "demo", "", json!({"session":"person", "proof":proof}))["token"].as_str().unwrap().to_owned();
    let public = kit::gov::public(7);
    let draft = device.ok("owner_claim_draft", "", &person, json!({"public":public, "person":"owner", "key_label":"key"}));
    let mut entry = draft["entry"].clone();
    let bytes = poolhouse_node::fsutil::unhex(draft["acceptance_bytes"].as_str().unwrap()).unwrap();
    entry["acceptance"] = json!(RigSigner::sign_as(7, &bytes));
    let prepared = device.ok("owner_claim_act", "", &person, json!({"entry":entry}));
    let mut act: poolhouse_node::gov::act::Act = serde_json::from_value(prepared["act"].clone()).unwrap();
    let sig = RigSigner::sign_as(7, &act.sign_bytes());
    act.add_signature(poolhouse_node::gov::act::ActSig { kind: poolhouse_node::gov::act::SigKind::Admin, key: public, sig });
    assert_eq!(device.call("owner_claim", "", &person, json!({"act": serde_json::to_value(act).unwrap()}))["ok"], true);
}
