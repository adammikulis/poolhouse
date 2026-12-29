//! A person's choice of actions that wait, made with their phone's key: what waits, who decides it and what cannot lift it. The node is
//! real, in a pool the phone joined with a code; the phone's key is a P-256 key made in the test.

mod kit;

use kit::grants::{person, Spec};
use kit::netkit::*;
use kit::phone::{ask, now, FakePhone};
use poolhouse_node::row::canonical;
use serde_json::{json, Value};

/// A node in a pool with a phone as its member, one agent session on `demo` and a board `lab` to link to.
struct Pool {
    computer: Dev,
    phone_device: Dev,
    phone: FakePhone,
    agent: (String, String),
}

fn pool() -> Pool {
    let (computer, phone_device) = (device(), device());
    computer.join_with_code(&phone_device);
    let agent = computer.session("demo", "agent-1");
    computer.session("lab", "other");
    mine(&computer, &phone_device);
    Pool { computer, phone_device, phone: FakePhone::new("Pixel"), agent }
}

/// The computer's person marks the phone as their own.
fn mine(computer: &Dev, phone: &Dev) {
    computer.ok("device_trust", "demo", &computer.token, json!({"device": phone.fp(), "trusted": true}));
}

impl Pool {
    /// The bytes and params a phone sends to say which actions of the computer wait for it, signed by ``phone``.
    fn choices(&self, phone: &FakePhone, actions: &[&str], at_ms: u64) -> Value {
        let mut sorted: Vec<&str> = actions.to_vec();
        sorted.sort_unstable();
        let body = json!({"op": "approval_waits", "node": self.computer.fp(), "key": phone.fingerprint(), "actions": sorted, "at_ms": at_ms});
        let sig = phone.sign(format!("poolhouse/approval-waits/v1\n{}", canonical(&body)).as_bytes());
        json!({"device": self.phone_device.fp(), "public": phone.public, "actions": sorted, "at_ms": at_ms, "sig": sig})
    }

    fn choose(&self, actions: &[&str]) -> Value {
        std::thread::sleep(std::time::Duration::from_millis(2));
        self.computer.call("approval_waits_set", "", &self.computer.token, self.choices(&self.phone, actions, now()))
    }

    fn link(&self) -> Value {
        self.computer.call("link", "demo", &self.agent.1, json!({"to": "lab", "channels": [], "mode": "rw"}))
    }

    fn request(&self) -> Value {
        self.computer.ok("approval_request", "demo", &self.agent.1, json!({"asks": [ask("link_write", "demo>lab")]}))
    }

    /// What ``phone`` answers to the request ``id``, carried by the computer's person session as its daemon carries it.
    fn answer(&self, phone: &FakePhone, id: &str, decision: &str) -> Value {
        let waiting = self.computer.ok("approval_pending", "", &self.computer.token, json!({}));
        let seen = waiting["approvals"].as_array().unwrap().iter().find(|a| a["id"] == id).expect("the request waits for the phone").clone();
        let mut body = phone.decision(&seen, decision);
        let shown = self.computer.ok("approval_status", "demo", &self.agent.1, json!({"id": id}));
        body["pick"] = shown["code"].clone();
        if body["pick"].is_null() {
            body.as_object_mut().unwrap().remove("pick");
        }
        self.computer.call("approval_decide", "", &self.computer.token, body)
    }
}

fn refused(reply: &Value, words: &str) {
    assert_eq!(reply["ok"], false, "{reply}");
    assert!(reply["error"]["message"].as_str().unwrap().contains(words), "{words}: {reply}");
}

fn done(reply: &Value) {
    assert_eq!(reply["ok"], true, "{reply}");
}

#[test]
fn a_chosen_action_waits_until_the_phone_approves_it() {
    let pool = pool();
    done(&pool.link());
    done(&pool.choose(&["link_write"]));
    refused(&pool.link(), "waits for the person's approval");
    let made = pool.request();
    assert_eq!(made["state"], "pending");
    refused(&pool.link(), "waits for the person's approval");
    let id = made["id"].as_str().unwrap();
    done(&pool.answer(&pool.phone, id, "approve"));
    assert_eq!(pool.computer.ok("approval_status", "demo", &pool.agent.1, json!({"id": id}))["state"], "approved");
    done(&pool.link());
    refused(&pool.link(), "waits for the person's approval");
}

#[test]
fn a_grant_the_devices_own_key_signed_before_the_choice_does_not_cover_what_waits() {
    let (computer, phone_device) = (device(), device());
    let agent = computer.session("demo", "agent-1");
    computer.session("lab", "other");
    let mut call = |m: &str, b: &str, t: &str, p: Value| computer.call(m, b, t, p);
    kit::grants::enrolled(computer.dir.path(), &mut call, &computer.token);
    let issue = person().issue_params("demo", "g-00000000000000b2", &Spec::session(&agent.0, "link_read").on("demo>lab"));
    done(&computer.call("grant_issue", "demo", &agent.1, issue));
    computer.join_with_code(&phone_device);
    mine(&computer, &phone_device);
    let pool = Pool { computer, phone_device, phone: FakePhone::new("Pixel"), agent };
    done(&pool.choose(&["link_read"]));
    let read_only = json!({"to": "lab", "channels": [], "mode": "ro"});
    refused(&pool.computer.call("link", "demo", &pool.agent.1, read_only.clone()), "waits for the person's approval");
    done(&pool.choose(&[]));
    done(&pool.computer.call("link", "demo", &pool.agent.1, read_only));
}

#[test]
fn a_deny_or_no_answer_means_it_does_not_happen() {
    let pool = pool();
    done(&pool.choose(&["link_write"]));
    let denied = pool.request()["id"].as_str().unwrap().to_string();
    done(&pool.answer(&pool.phone, &denied, "deny"));
    refused(&pool.link(), "waits for the person's approval");
    let unanswered = pool.computer.ok("approval_request", "demo", &pool.agent.1, json!({"asks": [ask("link_write", "demo>lab")], "ttl_s": 60}))["id"].as_str().unwrap().to_string();
    pool.computer.node.lock().unwrap().approvals.update(&unanswered, |a| a.expires_ms = a.created_ms + 1).unwrap();
    std::thread::sleep(std::time::Duration::from_millis(5));
    assert_eq!(pool.computer.ok("approval_status", "demo", &pool.agent.1, json!({"id": unanswered}))["state"], "expired");
    refused(&pool.link(), "waits for the person's approval");
}

#[test]
fn no_key_but_the_phones_decides_or_grants_what_waits() {
    let pool = pool();
    let device_key = person();
    let mut call = |m: &str, b: &str, t: &str, p: Value| pool.computer.call(m, b, t, p);
    kit::grants::enrolled(pool.computer.dir.path(), &mut call, &pool.computer.token);
    done(&pool.choose(&["link_write"]));
    let issue = device_key.issue_params("demo", "g-00000000000000b1", &Spec::session(&pool.agent.0, "link_write"));
    refused(&pool.computer.call("grant_issue", "demo", &pool.agent.1, issue), "waits for the person's approval");
    let id = pool.request()["id"].as_str().unwrap().to_string();
    let other = FakePhone::new("another");
    pool.computer.node.lock().unwrap().persons.add_claimed_key("p256", &other.public, "another", now(), poolhouse_node::gov::keys::Claim::phone_keystore()).unwrap();
    refused(&pool.answer(&other, &id, "approve"), "waits for the phone");
    refused(&pool.answer(&other, &id, "deny"), "waits for the phone");
    refused(&pool.link(), "waits for the person's approval");
}

#[test]
fn only_the_first_phone_and_a_persons_session_change_what_waits() {
    let pool = pool();
    let as_agent = pool.computer.call("approval_waits_set", "", &pool.agent.1, pool.choices(&pool.phone, &["link_write"], now()));
    refused(&as_agent, "person's own session");
    let mut forged = pool.choices(&pool.phone, &["link_write"], now());
    forged["actions"] = json!([]);
    refused(&pool.computer.call("approval_waits_set", "", &pool.computer.token, forged), "signature");
    let early = pool.choices(&pool.phone, &[], now());
    done(&pool.choose(&["link_write"]));
    refused(&pool.computer.call("approval_waits_set", "", &pool.computer.token, early), "older");
    let other = FakePhone::new("another");
    refused(&pool.computer.call("approval_waits_set", "", &pool.computer.token, pool.choices(&other, &[], now())), "Another phone");
    refused(&pool.link(), "waits for the person's approval");
    done(&pool.choose(&[]));
    done(&pool.link());
}

#[test]
fn the_phones_waits_lapse_when_the_pool_removes_it() {
    let pool = pool();
    done(&pool.choose(&["link_write"]));
    refused(&pool.link(), "waits for the person's approval");
    pool.computer.ok("member_remove", "", &pool.computer.token, json!({"fingerprint": pool.phone_device.fp()}));
    done(&pool.link());
}

#[test]
fn a_device_the_person_did_not_mark_as_theirs_decides_nothing_and_loses_its_place() {
    let pool = pool();
    let (guest, key) = (device(), FakePhone::new("a friend's"));
    pool.computer.join_with_code(&guest);
    let mut body = pool.choices(&key, &["link_write"], now());
    body["device"] = json!(guest.fp());
    refused(&pool.computer.call("approval_waits_set", "", &pool.computer.token, body), "This is my device");
    done(&pool.choose(&["link_write"]));
    pool.computer.ok("device_trust", "demo", &pool.computer.token, json!({"device": pool.phone_device.fp(), "trusted": false}));
    done(&pool.link());
}

#[test]
fn a_device_made_a_guest_is_the_owners_no_longer_whatever_was_said_of_it_before() {
    let pool = pool();
    done(&pool.choose(&["link_write"]));
    refused(&pool.link(), "waits for the person's approval");
    let (computer, moved) = (&pool.computer, &pool.phone_device);
    let body = kit::gov::admit_body(&moved.net.me, "moved", "join-code", "", &"ee".repeat(16));
    let draft = computer.ok("pool_draft", "", &computer.token, json!({"kind": "admit", "body": body}));
    let mut act: poolhouse_node::gov::act::Act = serde_json::from_value(draft["act"].clone()).unwrap();
    kit::gov::sign(&mut act, kit::govnode::ANN);
    computer.ok("pool_submit", "", &computer.token, json!({"act": act}));
    let member = computer.member(&moved.fp()).unwrap();
    assert_eq!(member["role"], "guest", "{member}");
    assert_eq!(member["trusted"], false, "{member}");
    done(&pool.link());
    refused(&pool.choose(&["link_write"]), "This is my device");
    let writers = poolhouse_node::device_trust::writers(&mut computer.node.lock().unwrap(), "demo").unwrap();
    let origin = moved.node.lock().unwrap().boards["demo"].board.origin().to_string();
    assert!(!writers.trusted.contains(&origin));
}

#[test]
fn choosing_nothing_takes_no_phones_place() {
    let pool = pool();
    let first = FakePhone::new("first");
    done(&pool.computer.call("approval_waits_set", "", &pool.computer.token, pool.choices(&first, &[], now())));
    done(&pool.choose(&["link_write"]));
    refused(&pool.link(), "waits for the person's approval");
}

#[test]
fn an_approval_to_share_covers_the_one_device_and_board_it_names() {
    let pool = pool();
    let (other, third) = (device(), device());
    pool.computer.join_with_code(&other);
    pool.computer.join_with_code(&third);
    done(&pool.choose(&["board_share"]));
    let share = |to: &Dev| pool.computer.call("board_share", "", &pool.agent.1, json!({"device": to.fp(), "board": "demo", "shared": true}));
    let of = |to: &Dev| format!("demo>{}", to.fp());
    for wide in ["*".to_string(), "demo".to_string(), "demo>*".to_string()] {
        let reply = pool.computer.call("approval_request", "demo", &pool.agent.1, json!({"asks": [ask("board_share", &wide)]}));
        refused(&reply, "name exactly");
    }
    let made = pool.computer.ok("approval_request", "demo", &pool.agent.1, json!({"asks": [ask("board_share", &of(&other))]}));
    let id = made["id"].as_str().unwrap();
    let text = made["text"].as_str().unwrap();
    assert!(text.contains("Share the board demo of this computer with the device") && text.contains(&other.fp()[..16]), "{text}");
    done(&pool.answer(&pool.phone, id, "approve"));
    refused(&share(&third), "waits for the person's approval");
    let shared = share(&other);
    assert!(!shared.to_string().contains("waits for the person's approval"), "{shared}");
}
