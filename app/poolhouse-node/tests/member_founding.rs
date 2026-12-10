//! Pool drafts can be prepared by an agent without obtaining a person's credential.
mod kit;
use kit::*;
use serde_json::json;
use tempfile::tempdir;

#[test]
fn an_agent_can_prepare_a_founding_draft_with_an_existing_public_key() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let (_, token) = session(&mut n, "demo", "agent");
    let public: String = key(7).verifying_key().as_bytes().iter().map(|b| format!("{b:02x}")).collect();
    let params = json!({"title":"home", "policy":"secure", "project":"", "keys":[{"key":public, "person":"owner", "label":"owner"}]});
    let unnamed = req(&mut n, "pool_draft_found", "", "", params.clone());
    assert_eq!(code(&unnamed), "denied");
    let draft = req(&mut n, "pool_draft_found", "", &token, params);
    assert_eq!(draft["ok"], true, "a live agent may prepare a non-signing draft: {draft}");
    assert!(draft["result"]["card"].is_null(), "an agent draft cannot create a person approval card");
    let mut charter = draft["result"]["charter"].clone();
    let bytes = poolhouse_node::fsutil::unhex(draft["result"]["accept"][0]["sign_bytes"].as_str().unwrap()).unwrap();
    let signature = poolhouse_node::gov::signer::RigSigner::sign_as(7, &bytes);
    charter["admins"][0]["acceptance"] = json!(signature);
    // The signatures of the charter are what found a pool: no grant stands before them, and a pool that no other device is in is no one's loss.
    let founded = req(&mut n, "pool_found", "", &token, json!({"charter":charter}));
    assert_eq!(founded["ok"], true, "a session of the device founds with a signed charter and no grant: {founded}");
    let computer = req(&mut n, "pool_draft_found", "", &token, json!({"title":"home", "policy":"secure", "project":"", "keys":[{"computer":true, "person":"owner", "label":"owner"}]}));
    assert_eq!(code(&computer), "denied", "an agent cannot create a person's credential");
    ok(req(&mut n, "retire", "demo", &token, json!({})));
    assert_eq!(code(&req(&mut n, "pool_draft_found", "", &token, json!({"title":"home", "policy":"secure", "project":"", "keys":[]}))), "denied");
}

#[test]
fn open_stranger_cannot_prepare_pool_operations() {
    let owner = kit::netkit::device();
    let stranger = kit::netkit::device();
    kit::govnode::found(&owner, kit::gov::person(kit::govnode::ANN, "fixture"), "open");
    stranger.net.join_pool(owner.addr(), "", &owner.fp()).unwrap();
    let result = stranger.call("op_draft", "", &stranger.token, json!({"op":"add_device", "args":{}}));
    assert_eq!(result["error"]["code"], "denied", "an open stranger receives no implicit pool access");
}

#[test]
fn a_member_can_prepare_an_operation_without_a_person_card() {
    let owner = kit::netkit::device();
    kit::govnode::found(&owner, kit::gov::person(kit::govnode::ANN, "fixture"), "secure");
    let (_, token) = owner.session("demo", "drafting-agent");
    let result = owner.call("op_draft", "", &token, json!({"op":"add_device", "args":{}}));
    assert_eq!(result["ok"], true, "a member may inspect the operation: {result}");
    assert!(result["result"]["card"].is_null(), "an agent does not create a person's approval card");
    assert!(result["result"]["card_why"].as_str().is_some_and(|why| why.contains("person's own session")), "and the draft says why it has none: {result}");
    let propose = owner.call("pool_propose", "", &token, json!({"kind":"remove", "body":{}}));
    assert_eq!(propose["error"]["code"], "denied", "draft access does not grant governance signing");
    let cosign = owner.call("pool_cosign", "", &token, json!({"act":"missing"}));
    assert_eq!(cosign["ok"], false, "an act the pool does not hold is cosigned by nobody: {cosign}");
}
