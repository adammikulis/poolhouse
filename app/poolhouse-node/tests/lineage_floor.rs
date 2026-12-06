//! A token is a bearer secret in a file its user can read, so what it does to a pool, a project, a file, a note or a task is bound to the lineage that
//! registered it, with or without a grant: a token presented from another terminal still reads and sends, and does none of that. A stale token is
//! answered in the words that make its client register again. Nothing in a refusal sends anyone to a terminal, a phone or a person.
#![cfg(unix)]

mod kit;

use kit::procs::*;
use kit::*;
use poolhouse_node::lineage::Peer;
use poolhouse_node::node::Node;
use serde_json::{json, Value};
use tempfile::tempdir;

const SHA: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";

fn register(n: &mut Node, from: &Peer, session: &str, token: &str) -> Value {
    req_from(n, from, "register", "demo", token, json!({"model": "claude-sonnet-5-5", "harness": "claude-code", "session": session}))
}

/// Records a verification of a note that is not there: a session that is let through is told so, one that is not is refused before it looks.
fn verify(n: &mut Node, from: &Peer, token: &str) -> Value {
    req_from(n, from, "note_verify", "demo", token, json!({"note": "1", "exit": 0, "out_sha": SHA}))
}

fn said(reply: &Value) -> String {
    let said = reply["error"]["message"].as_str().unwrap().trim_start_matches("denied: ").to_string();
    for word in ["rebind", "phone", "tap ", "typed", "type yes", "new session"] {
        assert!(!said.to_lowercase().contains(word), "a refusal sends nobody anywhere ({word}): {said}");
    }
    said
}

#[test]
fn a_token_read_from_its_file_changes_nothing_from_another_live_terminal_and_still_reads_and_sends() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let first = ok(register(&mut n, &me(), "lead", ""));
    let token = first["token"].as_str().unwrap().to_string();
    let (inside, outside, harness) = (process(false), process(true), detached());
    for from in [me(), peer(&inside), peer(&harness)] {
        assert_ne!(code(&verify(&mut n, &from, &token)), "denied", "where it runs, the session is let through to the note");
    }
    let refused = verify(&mut n, &peer(&outside), &token);
    assert_eq!(code(&refused), "denied", "{refused}");
    let words = said(&refused);
    assert!(words.contains("still running") && words.contains("terminal"), "the refusal says why: {words}");
    assert!(!words.contains(&token), "{words}");
    for (method, board, params) in [("member_remove", "", json!({"fingerprint": "a".repeat(64)})), ("pool_leave", "", json!({})), ("device_trust", "demo", json!({"device": "a".repeat(64), "trusted": true})),
                                    ("task_create", "demo", json!({"title": "x", "acceptance": ["y"]})), ("pool_found", "", json!({})), ("project_add", "", json!({"id": "demo", "kind": "folder", "path": "/"}))] {
        let refused = req_from(&mut n, &peer(&outside), method, board, &token, params);
        assert_eq!(code(&refused), "denied", "{method}: {refused}");
        assert!(said(&refused).contains("still running"), "{method}: {refused}");
    }
    assert_eq!(req_from(&mut n, &peer(&outside), "whoami", "demo", &token, json!({}))["ok"], true, "a read is not a change");
    let sent = req_from(&mut n, &peer(&outside), "post", "demo", &token, json!({"kind": "message", "fields": {"type": "status", "body": "hello"}}));
    assert_eq!(sent["ok"], true, "{sent}");
    done(vec![inside, outside, harness]);
}

#[test]
fn a_stale_token_is_answered_as_unknown_and_registering_again_from_where_it_runs_works() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let (a, b) = (process(true), process(true));
    let first = ok(register(&mut n, &peer(&a), "walker", ""));
    let (name, stale) = (first["name"].as_str().unwrap().to_string(), first["token"].as_str().unwrap().to_string());
    done(vec![a]);

    let refused = verify(&mut n, &peer(&b), &stale);
    assert_eq!(code(&refused), "denied", "{refused}");
    assert!(said(&refused).starts_with("the token is not known"), "its client reads the words that make it register again: {refused}");
    let again = ok(register(&mut n, &peer(&b), "walker", ""));
    assert_eq!(again["name"], name.as_str(), "the same session, from the terminal it runs in now");
    assert_ne!(code(&verify(&mut n, &peer(&b), again["token"].as_str().unwrap())), "denied");
    assert_eq!(code(&verify(&mut n, &peer(&b), &stale)), "denied", "the stale token ended with the lineage it came from");
    done(vec![b]);
}

fn leave(n: &mut Node, from: &Peer, token: &str) -> Value {
    req_from(n, from, "pool_leave", "", token, json!({}))
}

/// Whether the call was turned away for not being a main session: a main session goes on to what a device with no pool says of leaving it.
fn turned_away_as_no_main_session(reply: &Value) -> bool {
    reply["error"]["message"].as_str().is_some_and(|m| m.contains("Only a main session"))
}

#[test]
fn a_registration_with_no_parent_token_in_the_terminal_of_a_running_main_session_is_its_helper_and_no_main_session() {
    let dir = tempdir().unwrap();
    let mut n = node(dir.path());
    let lead = ok(register(&mut n, &me(), "lead", ""))["token"].as_str().unwrap().to_string();
    // A helper that was told to claim to be a main session registers fresh, with no parent token, from the terminal its lead runs in.
    let helper = ok(register(&mut n, &me(), "injected-helper", ""))["token"].as_str().unwrap().to_string();
    assert!(turned_away_as_no_main_session(&leave(&mut n, &me(), &helper)), "the helper is no main session");
    assert!(!turned_away_as_no_main_session(&leave(&mut n, &me(), &lead)), "the session that was started first still is");
    // A second main session of another terminal is a main session of its own: nothing in common with the first.
    let apart = process(true);
    let other = ok(register(&mut n, &peer(&apart), "second-terminal", ""))["token"].as_str().unwrap().to_string();
    assert!(!turned_away_as_no_main_session(&leave(&mut n, &peer(&apart), &other)), "a main session of another terminal is not the first's helper");
    // The first one ended: the next session of the same terminal is the one the person started.
    ok(req_from(&mut n, &me(), "retire", "demo", &lead, json!({})));
    assert!(!turned_away_as_no_main_session(&leave(&mut n, &me(), &helper)), "with no main session left running in its terminal it is the first");
    done(vec![apart]);
}
