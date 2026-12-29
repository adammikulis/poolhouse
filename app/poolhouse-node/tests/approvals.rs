//! An agent asks, a phone's key answers: the request's text, what a decision is checked against, and what an approval does. The phone
//! is a P-256 key made in the test and the node is the real one; a decision reaches it through the node's `decide`.

mod kit;

use kit::grants::{person, Person};
use kit::phone::{ask, FakePhone, Rig};
use kit::*;
use poolhouse_node::approvals::challenge;
use poolhouse_node::fsutil::{hex, sha256_hex};
use poolhouse_node::grants::{check, Scope};
use poolhouse_node::identity::Holder;
use serde_json::{json, Value};

fn holder(name: &str) -> Holder {
    Holder { board: "demo".into(), name: name.into() }
}

fn live(rig: &Rig, name: &str, action: &str, resource: &str) -> bool {
    check(&mut rig.node.lock().unwrap(), &holder(name), action, &Scope::on(resource)).unwrap()
}

/// The sentence a refusal carries, without the code the local API puts in front of it.
fn message(reply: &Value) -> String {
    let text = reply["error"]["message"].as_str().unwrap_or("");
    for code in ["denied: ", "invalid: ", "quota: "] {
        if let Some(rest) = text.strip_prefix(code) {
            return rest.to_string();
        }
    }
    text.to_string()
}

/// A rig with one phone added and one agent session, and the agent's request for ``asks``: the phone, the session's name and token, the request.
fn asked(asks: Value) -> (Rig, FakePhone, String, String, Value) {
    let rig = Rig::new();
    let mut phone = FakePhone::new("Pixel");
    rig.add(&phone);
    let (name, token) = rig.session("demo", "agent-1");
    let made = ok(rig.ask("demo", &token, asks, json!({"note": "adding the Linux box", "job": ""})));
    (rig, phone, name, token, made)
}

#[test]
fn an_approved_request_writes_grants_that_count_and_a_second_decision_is_refused() {
    let (rig, phone, name, token, made) = asked(json!([ask("add_device", "*"), ask("link_write", "demo>lab")]));
    assert_eq!(made["state"], "pending");
    assert!(!live(&rig, &name, "add_device", "*"), "nothing is granted before a person decides");
    let seen = rig.get(made["id"].as_str().unwrap());
    let reply = rig.decide(phone.decision(&seen, "approve"));
    assert_eq!(reply["ok"], true, "{reply}");
    assert_eq!(reply["result"]["state"], "approved");
    assert!(live(&rig, &name, "add_device", "*") && live(&rig, &name, "link_write", "demo>lab"), "two asks, one tap, two grants");
    assert!(!live(&rig, &name, "add_device", "*"), "a grant of one use is spent by its use");
    let status = ok(rig.call("approval_status", "demo", &token, json!({"id": made["id"]})));
    assert_eq!((status["state"].as_str(), status["grants"].as_array().unwrap().len()), (Some("approved"), 2));
    let again = rig.decide(phone.decision(&seen, "approve"));
    assert_eq!(message(&again), "That request was already approved, so it cannot be decided again.", "{again}");
    let listing = ok(rig.call("grants", "demo", &token, json!({})));
    let gids: Vec<&str> = listing["grants"].as_array().unwrap().iter().filter(|g| g["carried_by"] == "node").map(|g| g["status"].as_str().unwrap()).collect();
    assert_eq!(gids.len(), 2, "{listing}");
}

#[test]
fn a_deny_is_signed_and_changes_nothing_but_what_the_agent_is_told() {
    let (rig, phone, name, token, made) = asked(json!([ask("add_device", "*")]));
    let seen = rig.get(made["id"].as_str().unwrap());
    let mut forged = phone.decision(&seen, "deny");
    forged["sig"] = json!("30".to_string() + &"00".repeat(40));
    assert_eq!(message(&rig.decide(forged)), "That signature does not match this request, so nothing changed.");
    let reply = rig.decide(phone.decision(&seen, "deny"));
    assert_eq!(reply["result"]["state"], "denied", "{reply}");
    assert!(!live(&rig, &name, "add_device", "*"));
    assert_eq!(ok(rig.call("approval_status", "demo", &token, json!({"id": made["id"]})))["state"], "denied");
}

#[test]
fn a_signature_for_other_text_another_node_or_the_other_decision_is_refused() {
    let (rig, phone, name, _, made) = asked(json!([ask("add_device", "*")]));
    let seen = rig.get(made["id"].as_str().unwrap());
    let sign = |view: &Value, decision: &str| json!({"id": view["id"], "decision": decision, "key": phone.fingerprint(), "sig": phone.sign(&challenge::bytes(&view["challenge"], decision, &phone.fingerprint()))});

    let mut edited = seen.clone();
    edited["challenge"]["text"] = json!(seen["text"].as_str().unwrap().replace("once", "twenty times"));
    assert_eq!(message(&rig.decide(sign(&edited, "approve"))), "That signature does not match this request, so nothing was approved.", "text the node did not write");

    let mut elsewhere = seen.clone();
    elsewhere["challenge"]["node"] = json!(sha256_hex(b"another node"));
    assert_eq!(message(&rig.decide(sign(&elsewhere, "approve"))), "That signature does not match this request, so nothing was approved.", "a challenge for another node");

    let mut other_ask = seen.clone();
    other_ask["challenge"]["action"]["grants"][0]["resource"] = json!("*lab");
    assert_eq!(message(&rig.decide(sign(&other_ask, "approve"))), "That signature does not match this request, so nothing was approved.", "another ask");

    let mut flipped = sign(&seen, "deny");
    flipped["decision"] = json!("approve");
    assert_eq!(message(&rig.decide(flipped)), "That signature does not match this request, so nothing was approved.", "a signed deny is not an approval");

    let mut drift = phone.decision(&seen, "approve");
    drift["text_sha256"] = json!(sha256_hex(b"what the screen showed"));
    assert_eq!(message(&rig.decide(drift)), "The text you were shown is not the text of this request, so nothing was signed.");
    assert!(!live(&rig, &name, "add_device", "*"), "no refusal granted anything");
    assert_eq!(ok(rig.call("approval_pending", "", &rig.session("demo", "agent-1").1, json!({})))["approvals"].as_array().unwrap().len(), 1, "the request stayed pending");
}

#[test]
fn a_request_that_ended_cannot_be_decided_and_the_agent_is_told_expired() {
    let (rig, phone, name, token, made) = asked(json!([ask("add_device", "*")]));
    let id = made["id"].as_str().unwrap().to_string();
    let seen = rig.get(&id);
    rig.node.lock().unwrap().approvals.update(&id, |a| a.expires_ms = a.created_ms + 1).unwrap();
    std::thread::sleep(std::time::Duration::from_millis(5));
    let reply = rig.decide(phone.decision(&seen, "approve"));
    assert_eq!(message(&reply), "That request ended before it was decided; ask again if it is still needed.", "{reply}");
    assert_eq!(ok(rig.call("approval_status", "demo", &token, json!({"id": id})))["state"], "expired");
    assert!(!live(&rig, &name, "add_device", "*"));
}

#[test]
fn no_session_decides_and_the_one_that_asked_does_not_even_carry_the_answer() {
    let (rig, phone, name, token, made) = asked(json!([ask("add_device", "*")]));
    let id = made["id"].as_str().unwrap();
    let seen = rig.get(id);
    let (_, other) = rig.session("demo", "agent-2");
    let own_key = Person { key: ed25519_dalek::SigningKey::from_bytes(&[0x33; 32]) };
    let bytes = challenge::bytes(&seen["challenge"], "approve", &own_key.fingerprint());
    let sig = hex(&ed25519_dalek::Signer::sign(&own_key.key, &bytes).to_bytes());
    let attempt = json!({"id": id, "decision": "approve", "key": own_key.fingerprint(), "sig": sig});
    assert_eq!(message(&rig.call("approval_decide", "", &other, attempt.clone())), "That key is not one of your keys on this device, so nothing was approved.", "a key a session made itself");
    assert_eq!(message(&rig.call("approval_decide", "", &token, phone_decision(&phone, &seen))), "The session that asked cannot carry the answer to its own request.");
    for field in ["from", "as", "actor"] {
        let mut sneaky = attempt.clone();
        sneaky[field] = json!("person");
        assert_eq!(code(&rig.call("approval_decide", "", &other, sneaky)), "denied", "{field} names nobody the node would believe");
    }
    assert!(!live(&rig, &name, "add_device", "*"));
    let floor = rig.ask("demo", &token, json!([ask("grant_issue", "*")]), json!({}));
    assert_eq!(message(&floor), "grant_issue is a floor: no grant, from anyone, covers it", "an agent cannot ask for what no one may grant: {floor}");
    assert_eq!(message(&rig.ask("demo", &token, json!([ask("person_enroll", "*")]), json!({}))), "person_enroll is a floor: no grant, from anyone, covers it");
}

fn phone_decision(phone: &FakePhone, seen: &Value) -> Value {
    phone.decision(seen, "approve")
}

#[test]
fn a_person_key_that_signs_with_a_typed_yes_decides_the_same_requests() {
    let rig = Rig::new();
    let (name, token) = rig.session("demo", "agent-1");
    let (_, carrier) = rig.session("demo", "person-terminal");
    kit::grants::enrolled(rig.dir.path(), &mut |m, b, t, p| rig.call(m, b, t, p), &carrier);
    ok(rig.ask("demo", &token, json!([ask("add_device", "*")]), json!({})));
    let typed = person();
    assert!(ok(rig.call("approval_pending", "", &carrier, json!({})))["approvals"].as_array().unwrap().is_empty(), "the session that carries the answer reads none of what others asked");
    let now = kit::phone::now();
    let list_sig = hex(&ed25519_dalek::Signer::sign(&typed.key, &challenge::list_bytes(&rig.device(), now)).to_bytes());
    let seen = ok(rig.call("approval_pending", "", &carrier, json!({"key": typed.fingerprint(), "sig": list_sig, "at_ms": now})))["approvals"][0].clone();
    let sign = |view: &Value, decision: &str| {
        let bytes = challenge::bytes(&view["challenge"], decision, &typed.fingerprint());
        json!({"id": view["id"], "decision": decision, "key": typed.fingerprint(), "sig": hex(&ed25519_dalek::Signer::sign(&typed.key, &bytes).to_bytes()), "pick": rig.shown(view["id"].as_str().unwrap())})
    };
    let mut edited = seen.clone();
    edited["challenge"]["text"] = json!("something else");
    assert_eq!(message(&rig.call("approval_decide", "", &carrier, sign(&edited, "approve"))), "That signature does not match this request, so nothing was approved.");
    assert!(!live(&rig, &name, "add_device", "*"));
    let done = ok(rig.call("approval_decide", "", &carrier, sign(&seen, "approve")));
    assert_eq!(done["state"], "approved");
    assert!(live(&rig, &name, "add_device", "*"), "a grant approved by an Ed25519 key counts like one signed the old way");
}

#[test]
fn the_text_carries_every_field_a_person_needs_flags_first_and_the_pool_line_near_the_top() {
    let (rig, phone, _, _, made) = asked(json!([ask("add_device", "*"), {"action": "link_write", "resource": "demo>lab", "lasts_ms": 3_600_000, "review": true}]));
    let seen = rig.get(made["id"].as_str().unwrap());
    let text = seen["text"].as_str().unwrap();
    let labels: Vec<&str> = text.lines().map(|l| l.split(':').next().unwrap().split(' ').next().unwrap()).collect();
    let order = ["FLAG", "POOL", "RISK", "WHO", "ASK", "SCOPE", "ASK", "SCOPE", "CANNOT", "WHY", "DENY", "EXPIRES"];
    let mut at = 0;
    for label in order {
        at += 1 + labels[at..].iter().position(|l| *l == label).unwrap_or_else(|| panic!("{label} is missing or out of order in:\n{text}"));
    }
    assert_eq!(labels[0], "FLAG", "flags come first");
    assert!(text.contains("POOL: SECURE. Each device needs your code to join."), "{text}");
    assert!(text.contains("RISK: SENSITIVE."), "{text}");
    assert!(text.contains("WHO: agent-") && text.contains("which says it is claude-sonnet-5-5 in claude-code (unverified), a main session, on device"), "{text}");
    assert!(text.contains("ASK 1: Make a short code that lets one more device join this pool."), "{text}");
    assert!(text.contains("ASK 2: Share the board demo with the board lab, read and write."), "{text}");
    assert!(text.contains("SCOPE 1:") && text.contains("10 minutes from the moment you approve") && text.contains("once;"), "{text}");
    assert!(text.contains("each use needs an independent review"), "{text}");
    assert!(text.contains("CANNOT: Nothing beyond what is listed") && text.contains("It can never approve anything or act as you."), "{text}");
    assert!(text.contains("WHY: The agent says: \"adding the Linux box\" (not checked by anyone)."), "{text}");
    assert!(text.contains("DENY: If you deny, the agent is told no and nothing changes."), "{text}");
    assert!(text.contains("EXPIRES: This request ends at "), "{text}");
    assert!(text.contains("No grant you signed has ever named") && text.contains("first request for add_device"), "{text}");
    assert!(text.is_ascii() && text.len() <= challenge::MAX_TEXT);
    assert_eq!(seen["challenge"]["text"], seen["text"], "what is signed is what is shown");
    assert_eq!(seen["risk"], "sensitive");
    assert!(seen["title"].as_str().unwrap().ends_with("asks for 2 things"), "{seen}");
}

#[test]
fn a_request_that_does_not_connect_anything_states_no_pool_line_and_a_routine_one_says_so() {
    let (rig, phone, _, _, made) = asked(json!([ask("note_verify", "note-1")]));
    let text = rig.get(made["id"].as_str().unwrap())["text"].as_str().unwrap().to_string();
    assert!(!text.contains("POOL:") && text.contains("RISK: ROUTINE."), "{text}");
}

#[test]
fn what_an_agent_believes_about_the_pool_is_checked_against_the_node() {
    let rig = Rig::new();
    let mut phone = FakePhone::new("Pixel");
    rig.add(&phone);
    let (_, token) = rig.session("demo", "agent-1");
    let refused = rig.ask("demo", &token, json!([ask("add_device", "*")]), json!({"expect_policy": "open"}));
    assert_eq!(message(&refused), "The pool is secure, not open as you wrote; ask again with what is true.", "{refused}");
    ok(rig.ask("demo", &token, json!([ask("add_device", "*")]), json!({"expect_policy": "secure"})));
}

#[test]
fn a_request_asking_for_more_than_the_last_grant_is_flagged() {
    let rig = Rig::new();
    let mut phone = FakePhone::new("Pixel");
    rig.add(&phone);
    let (name, token) = rig.session("demo", "agent-1");
    let first = ok(rig.ask("demo", &token, json!([ask("add_device", "*")]), json!({})));
    let seen = rig.get(first["id"].as_str().unwrap());
    ok(rig.decide(phone.decision(&seen, "approve")));
    assert!(live(&rig, &name, "add_device", "*"));
    let greedy = ok(rig.ask("demo", &token, json!([{"action": "add_device", "resource": "*", "lasts_ms": 7 * 24 * 3_600_000u64}]), json!({})));
    let text = rig.get(greedy["id"].as_str().unwrap())["text"].as_str().unwrap().to_string();
    assert!(text.contains("It asks for more than its last add_device grant: a longer time, more uses."), "{text}");
    assert!(text.contains("The add_device grant would last more than a day."), "{text}");
    assert!(!text.contains("No grant you signed has ever named"), "it was named by the first approval: {text}");
    assert!(!text.contains("first request for add_device"), "{text}");
}

#[test]
fn a_subagent_asking_is_flagged_and_the_grant_names_only_that_session() {
    let rig = Rig::new();
    let mut phone = FakePhone::new("Pixel");
    rig.add(&phone);
    let (lead, lead_token) = rig.session("demo", "lead");
    let child = ok(rig.call("register", "demo", &lead_token, json!({"model": "claude-sonnet-5-5", "harness": "claude-code", "session": "child"})));
    let made = ok(rig.ask("demo", child["token"].as_str().unwrap(), json!([ask("sync_now", "*")]), json!({})));
    let seen = rig.get(made["id"].as_str().unwrap());
    assert!(seen["text"].as_str().unwrap().contains(&format!("A subagent of {lead} is asking")), "{seen}");
    assert!(seen["text"].as_str().unwrap().contains(&format!("a subagent of {lead}")), "{seen}");
    ok(rig.decide(phone.decision(&seen, "approve")));
    let name = child["name"].as_str().unwrap();
    assert!(live(&rig, name, "sync_now", "*") && !live(&rig, &lead, "sync_now", "*"), "the grant is for the one that asked");
}

#[test]
fn limits_bound_what_an_agent_may_ask() {
    let rig = Rig::new();
    let mut phone = FakePhone::new("Pixel");
    rig.add(&phone);
    let (_, token) = rig.session("demo", "agent-1");
    assert_eq!(code(&rig.ask("demo", &token, json!([]), json!({}))), "invalid");
    assert_eq!(code(&rig.ask("demo", &token, json!((0..9).map(|i| ask("link_read", &format!("a>b{i}"))).collect::<Vec<_>>()), json!({}))), "invalid", "nine asks");
    assert_eq!(code(&rig.ask("demo", &token, json!([ask("add_device", "*"), ask("add_device", "*")]), json!({}))), "invalid", "one ask twice");
    assert_eq!(code(&rig.ask("demo", &token, json!([{"action": "add_device", "lasts_ms": 1000}]), json!({}))), "invalid", "under a minute");
    assert_eq!(code(&rig.ask("demo", &token, json!([{"action": "add_device", "lasts_ms": 31 * 24 * 3_600_000u64}]), json!({}))), "invalid", "over thirty days");
    assert_eq!(code(&rig.ask("demo", &token, json!([ask("add_device", "*")]), json!({"note": "caf\u{e9}"}))), "invalid", "text that is not plain");
    assert_eq!(code(&rig.ask("demo", &token, json!([ask("add_device", "*")]), json!({"ttl_s": 5}))), "invalid", "a request that lives under a minute");
    assert_eq!(code(&rig.ask("demo", &token, json!([ask("add_device", "*")]), json!({"note": "x".repeat(161)}))), "invalid", "a note over 160 characters");
    let made = ok(rig.ask("demo", &token, json!([ask("link_read", "a>b")]), json!({})));
    let other = rig.ask("demo", &token, json!([ask("link_read", "a>z")]), json!({}));
    assert_eq!(code(&other), "denied", "a second request while one waits is told what waits, never a count or a wait: {other}");
    assert!(message(&other).contains(made["id"].as_str().unwrap()), "{other}");
}

#[test]
fn a_session_reads_and_withdraws_only_its_own_requests() {
    let (rig, phone, _, token, made) = asked(json!([ask("add_device", "*")]));
    let id = made["id"].as_str().unwrap();
    let (_, other) = rig.session("demo", "agent-2");
    assert_eq!(code(&rig.call("approval_status", "demo", &other, json!({"id": id}))), "denied");
    assert_eq!(code(&rig.call("approval_cancel", "demo", &other, json!({"id": id}))), "denied");
    assert_eq!(ok(rig.call("approval_cancel", "demo", &token, json!({"id": id})))["state"], "cancelled");
    let seen = rig.get(id);
    assert_eq!(message(&rig.decide(phone.decision(&seen, "approve"))), "That request was withdrawn by the session that made it.");
    assert_eq!(ok(rig.call("approvals", "demo", &token, json!({})))["approvals"].as_array().unwrap().len(), 1);
}

#[test]
fn a_request_waits_across_a_restart_and_is_still_decided_once() {
    let (rig, phone, name, _, made) = asked(json!([ask("add_device", "*")]));
    let id = made["id"].as_str().unwrap().to_string();
    let seen = rig.get(&id);
    let Rig { node, dir } = rig;
    drop(node);
    let rig = Rig { node: std::sync::Mutex::new(poolhouse_node::node::Node::open(dir.path()).unwrap()), dir };
    let reply = rig.decide(phone.decision(&seen, "approve"));
    assert_eq!(reply["result"]["state"], "approved", "{reply}");
    assert!(check(&mut rig.node.lock().unwrap(), &holder(&name), "add_device", &Scope::on("*")).unwrap(), "the grant is on the board and the key is held after a restart");
}

#[test]
fn a_grant_entry_copied_from_an_approval_and_changed_counts_for_nothing() {
    use poolhouse_node::grants::spec::{parse_issue, signing_bytes};
    let (rig, phone, _, _, made) = asked(json!([ask("add_device", "*")]));
    let id = made["id"].as_str().unwrap();
    let decision = phone.decision(&rig.get(id), "approve");
    ok(rig.decide(decision.clone()));
    let (other, _) = rig.session("demo", "agent-2");
    let node = rig.node.lock().unwrap();
    let approved = node.approvals.get(id).cloned().unwrap();
    let (device, key, sig) = (node.cert.fingerprint(), phone.fingerprint(), decision["sig"].as_str().unwrap().to_string());
    let entry = || poolhouse_node::approvals::challenge::grant_entries(&approved, &device, approved.decided_ms, &key, &sig, "approve").remove(0);
    let whole = entry();
    assert!(parse_issue(&whole).is_ok() && node.persons.signed(&key, &signing_bytes(&whole), &sig), "the entry the node wrote is read and verifies");

    let mut other_session = entry();
    other_session.insert("to".into(), json!({"kind": "session", "name": other}));
    assert!(parse_issue(&other_session).is_ok() && !node.persons.signed(&key, &signing_bytes(&other_session), &sig), "a signature for one session is not good for another");
    let mut other_text = entry();
    other_text["approval"]["text"] = json!(format!("{}\nWHY: nothing to see", approved.text));
    assert!(!node.persons.signed(&key, &signing_bytes(&other_text), &sig), "nor for other words");
    let mut other_board = entry();
    other_board.insert("board".into(), json!("lab"));
    other_board["scope"]["board"] = json!("lab");
    assert!(!node.persons.signed(&key, &signing_bytes(&other_board), &sig), "nor for another board");
    let mut other_key = entry();
    other_key.insert("person".into(), json!(sha256_hex(b"another key")));
    assert!(!node.persons.signed(&key, &signing_bytes(&other_key), &sig), "nor for another key");

    type Change<'a> = Box<dyn Fn(&mut serde_json::Map<String, Value>) + 'a>;
    let tweaks: [(&str, Change); 6] = [
        ("a start a second after the request ended", Box::new(|b| { let late = approved.expires_ms + 1000; b.insert("at_ms".into(), json!(late)); b.insert("until_ms".into(), json!(late + 600_000)); })),
        ("a gid the approval does not name", Box::new(|b| { b.insert("gid".into(), json!("g-0000000000000001")); })),
        ("a resource the approval does not name", Box::new(|b| { b["scope"]["resource"] = json!("*lab"); })),
        ("no limit on uses", Box::new(|b| { b.remove("uses"); })),
        ("a longer time", Box::new(|b| { let end = b["until_ms"].as_u64().unwrap(); b.insert("until_ms".into(), json!(end + 1)); })),
        ("a start after the request ended", Box::new(|b| { let late = approved.expires_ms + 10 * 60 * 1000; b.insert("at_ms".into(), json!(late)); b.insert("until_ms".into(), json!(late + 600_000)); })),
    ];
    for (what, change) in &tweaks {
        let mut body = entry();
        change(&mut body);
        assert!(parse_issue(&body).is_err(), "an entry with {what} is not one of the asks that were approved");
    }
}

#[test]
fn the_vectors_a_second_implementation_made_are_the_bytes_and_the_signature_this_node_checks() {
    let file: Value = serde_json::from_str(include_str!("../../../tests/fixtures/phone-approval-vectors.json")).unwrap();
    let key = file["key"]["fingerprint"].as_str().unwrap();
    let bytes = challenge::bytes(&file["challenge"], "approve", key);
    assert_eq!(String::from_utf8(bytes.clone()).unwrap(), file["approve_bytes"].as_str().unwrap(), "the same canonical bytes as Python's");
    assert!(poolhouse_node::grants::person::verifies_p256(file["key"]["public"].as_str().unwrap(), &bytes, file["approve_signature"].as_str().unwrap()));
    let deny = challenge::bytes(&file["challenge"], "deny", key);
    assert_eq!(String::from_utf8(deny.clone()).unwrap(), file["deny_bytes"].as_str().unwrap());
    assert!(poolhouse_node::grants::person::verifies_p256(file["key"]["public"].as_str().unwrap(), &deny, file["deny_signature"].as_str().unwrap()));
    assert!(!poolhouse_node::grants::person::verifies_p256(file["key"]["public"].as_str().unwrap(), &deny, file["approve_signature"].as_str().unwrap()), "an approval is not a deny");
    for (decision, bytes_key, sig_key) in [("block", "block_bytes", "block_signature"), ("approve_repeat", "approve_repeat_bytes", "approve_repeat_signature")] {
        let bytes = challenge::bytes(&file["challenge"], decision, key);
        assert_eq!(String::from_utf8(bytes.clone()).unwrap(), file[bytes_key].as_str().unwrap(), "{decision}: the same canonical bytes as Python's");
        assert!(poolhouse_node::grants::person::verifies_p256(file["key"]["public"].as_str().unwrap(), &bytes, file[sig_key].as_str().unwrap()), "{decision}");
        assert!(!poolhouse_node::grants::person::verifies_p256(file["key"]["public"].as_str().unwrap(), &bytes, file["approve_signature"].as_str().unwrap()), "an approval is not a {decision}");
    }
    assert!(poolhouse_node::approvals::context::Context::from_object(&file["challenge"]["context"]).is_some(), "the vector's context is one the node would write");
}
