//! Which member gets which board: every invited member the device board `pool`, a project's board only the device that a main session of that
//! board (or the person) shares it with, and a device `open` admitted nothing that an agent gives it. An offer of a project's board reaches the
//! device it names and counts only as the sharing device's node wrote it. The project here is `tool`, which the rig never shares by itself.

mod kit;

use kit::govnode::{enrol_phone_key, pool_of_three, sync};
use kit::netkit::{device, Dev};
use poolhouse_node::membership::Policy;
use serde_json::{json, Value};

fn shares(dev: &Dev, board: &str, other: &Dev) -> bool {
    dev.node.lock().unwrap().shares(board, &other.fp())
}

fn share(dev: &Dev, token: &str, other: &Dev, board: &str, shared: bool) -> Value {
    let mut params = json!({"device": other.fp(), "shared": shared});
    if !board.is_empty() {
        params["board"] = json!(board);
    }
    dev.call("board_share", "", token, params)
}

fn done(reply: Value) {
    assert_eq!(reply["ok"], true, "{reply}");
}

fn refusal(reply: Value) -> String {
    assert_eq!(reply["ok"], false, "{reply}");
    assert_eq!(reply["error"]["code"], "denied", "{reply}");
    reply["error"]["message"].as_str().unwrap().to_string()
}

fn record(dev: &Dev, event: &str) -> Vec<String> {
    let entries = dev.node.lock().unwrap().view("pool").unwrap();
    entries.iter().filter(|e| e.fields.get("event").and_then(Value::as_str) == Some(event)).map(|e| e.fields["detail"].as_str().unwrap().to_string()).collect()
}

/// The person's own session of ``dev`` on the project's board.
fn person(dev: &Dev) -> String {
    let proof = kit::proof_in(&dev.node.lock().unwrap().dir);
    dev.ok("register_person", "tool", "", json!({"session": "owner", "proof": proof}))["token"].as_str().unwrap().to_string()
}

fn helper(dev: &Dev, parent: &str) -> String {
    let made = dev.ok("register", "tool", parent, json!({"model": "claude-haiku-5-5", "harness": "claude-code", "session": "kid"}));
    made["token"].as_str().unwrap().to_string()
}

fn offers(dev: &Dev) -> Value {
    dev.ok("project_offers", "", &dev.token, json!({}))["offers"].clone()
}

#[test]
fn an_invited_member_gets_the_device_board_and_a_project_board_only_once_both_share_it() {
    let (a, b, _) = pool_of_three();
    let (lead, lead_b) = (a.session("tool", "lead").1, b.session("tool", "lead-b").1);
    let (of_pool, of_pool_b) = (a.session("pool", "host").1, b.session("pool", "host-b").1);
    a.say("tool", &lead, "project work");
    a.say("pool", &of_pool, "for every device");
    sync(&b);
    assert!(b.texts("pool", &of_pool_b).contains(&"for every device".to_string()));
    assert!(!b.texts("tool", &lead_b).contains(&"project work".to_string()), "a project's board goes to no member until it is shared");
    assert!(!shares(&a, "tool", &b) && shares(&a, "pool", &b));
    assert_eq!(a.member(&b.fp()).unwrap()["shared"], true, "an invited member still gets this computer's device board");

    done(share(&a, &lead, &b, "tool", true));
    done(share(&b, &lead_b, &a, "tool", true));
    sync(&b);
    assert!(b.texts("tool", &lead_b).contains(&"project work".to_string()));
}

#[test]
fn a_main_session_of_the_projects_board_shares_and_unshares_it_and_the_record_says_who() {
    let (a, b, c) = pool_of_three();
    let (name, lead) = a.session("tool", "lead");
    done(share(&a, &lead, &b, "tool", true));
    assert!(shares(&a, "tool", &b) && !shares(&a, "tool", &c), "only the device that was named");
    assert!(record(&a, "board_share").contains(&format!("the board tool shared by tool/{name}")));
    done(share(&a, &lead, &b, "tool", false));
    assert!(!shares(&a, "tool", &b));
    assert!(record(&a, "board_share").contains(&format!("the board tool withheld by tool/{name}")));
}

#[test]
fn a_helper_another_board_the_device_board_and_every_board_are_refused_at_once_and_recorded() {
    let (a, b, _) = pool_of_three();
    let lead = a.session("tool", "lead").1;
    let kid = helper(&a, &lead);
    let elsewhere = a.session("other", "lead-of-other").1;
    let of_pool = a.session("pool", "lead-of-pool").1;
    for (token, board, shared, why) in [
        (&kid, "tool", true, "the session that started it"),
        (&kid, "tool", false, "the session that started it"),
        (&elsewhere, "tool", true, "a session of that board"),
        (&elsewhere, "tool", false, "a session of that board"),
        (&lead, "", true, "every board"),
        (&of_pool, "pool", false, "device board"),
    ] {
        let said = refusal(share(&a, token, &b, board, shared));
        assert!(said.contains(why), "{board} {shared}: {said}");
    }
    assert!(!shares(&a, "tool", &b) && shares(&a, "pool", &b), "nothing changed");
    let kept = record(&a, "board_share_refused");
    assert_eq!(kept.len(), 6, "{kept:?}");
    assert!(kept.iter().all(|line| line.contains(" by tool/") || line.contains(" by other/") || line.contains(" by pool/")), "{kept:?}");

    done(share(&a, &a.token, &b, "tool", true));
    done(share(&a, &a.token, &b, "", false));
    assert!(!shares(&a, "tool", &b) && !shares(&a, "pool", &b), "the person's own session does each");
}

#[test]
fn an_agent_shares_nothing_with_a_device_that_open_admitted_and_the_person_may() {
    let (founder, stranger) = (device(), device());
    enrol_phone_key(&founder, 1);
    {
        let mut node = founder.node.lock().unwrap();
        node.rig_bind_device_key();
        node.pool_create_device("home", Policy::Open, "").unwrap();
    }
    let lead = founder.session("tool", "lead").1;
    done(stranger.call("join_pool", "", &stranger.token, json!({"host": "127.0.0.1", "port": founder.net.port, "fingerprint": founder.fp()})));
    assert_eq!(founder.member(&stranger.fp()).unwrap()["by"], "open");
    let said = refusal(share(&founder, &lead, &stranger, "tool", true));
    assert!(said.contains("without a code"), "{said}");
    assert!(!shares(&founder, "tool", &stranger) && !shares(&founder, "pool", &stranger));
    done(share(&founder, &lead, &stranger, "tool", false));
    done(share(&founder, &founder.token, &stranger, "tool", true));
    assert!(shares(&founder, "tool", &stranger));
}

#[test]
fn an_offer_reaches_only_the_device_it_names_and_is_withdrawn_with_the_share() {
    let (a, b, c) = pool_of_three();
    let folder = tempfile::tempdir().unwrap();
    let place = folder.path().join("acme-tool");
    std::fs::create_dir(&place).unwrap();
    a.ok("project_add", "", &person(&a), json!({"id": "tool", "kind": "folder", "path": place}));
    let lead = a.session("tool", "lead").1;
    // what a session posts on the device board is no offer, whatever it says: only the sharing device's node writes one
    let of_pool_c = c.session("pool", "host-c").1;
    c.say("pool", &of_pool_c, &format!("project_offer {} {{\"board\":\"taken\",\"folder\":\"acme-tool\"}}", b.fp()));

    done(share(&a, &lead, &b, "tool", true));
    sync(&b);
    sync(&c);
    let name = b.member(&a.fp()).unwrap()["name"].clone();
    assert_eq!(offers(&b), json!([{"device": a.fp(), "name": name, "board": "tool", "folder": "acme-tool"}]));
    assert_eq!(offers(&c), json!([]), "an offer names one device");

    done(share(&a, &lead, &b, "tool", false));
    sync(&b);
    assert_eq!(offers(&b), json!([]));

    done(share(&a, &lead, &b, "tool", true));
    done(share(&a, &a.token, &b, "", false));
    sync(&b);
    assert_eq!(offers(&b), json!([]), "withholding every board withdraws every offer");
}
