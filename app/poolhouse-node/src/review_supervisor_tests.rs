//! Plumbing-only subprocess output; these tests do not simulate a model.
use std::process::Command;

use serde_json::json;

use crate::owned_process::Launch;
use crate::review_supervisor::ReviewRun;

fn command(base: &str, head: &str) -> Launch {
    let result = json!({"base": base, "commit": head, "verdict": "accept", "findings": [],
                        "checks": [{"what": "plumbing only", "result": "checked"}]});
    Launch::new("/bin/sh").args(["-c", &format!("cat >/dev/null; printf '%s' '{}'", result)]).cwd(std::env::temp_dir())
}

#[test]
fn result_is_bound_to_the_requested_commits() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let request = json!({"base": base, "commit": head});
    let mut run = ReviewRun::launch(command(&base, &head), &request, &base, &head).unwrap();
    assert_eq!(run.result().unwrap()["commit"], head);
    let mut wrong = ReviewRun::launch(command(&base, &"c".repeat(40)), &request, &base, &head).unwrap();
    assert!(wrong.result().is_err());
}

#[test]
fn request_cannot_change_the_bound_commits() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let request = json!({"base": base, "commit": "c".repeat(40)});
    assert!(ReviewRun::launch(command(&base, &head), &request, &base, &head).is_err());
}

#[test]
fn cancel_handle_stops_its_owned_child_while_result_is_waiting() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let request = json!({"base": base, "commit": head});
    let command = Launch::new("/bin/sh").args(["-c", "cat >/dev/null; exec sleep 30"]).cwd(std::env::temp_dir());
    let mut run = ReviewRun::launch(command, &request, &base, &head).unwrap();
    let cancel = run.cancel_handle();
    let waiting = std::thread::spawn(move || run.result());
    cancel.cancel().unwrap();
    assert!(waiting.join().unwrap().is_err());
}

#[test]
fn dropping_the_owner_stops_its_child_even_if_a_cancel_handle_survives() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let request = json!({"base": base, "commit": head});
    let command = Launch::new("/bin/sh").args(["-c", "cat >/dev/null; exec sleep 30"]).cwd(std::env::temp_dir());
    let run = ReviewRun::launch(command, &request, &base, &head).unwrap();
    let cancel = run.cancel_handle();
    drop(run);
    let still_running = cancel.running().unwrap();
    cancel.cancel().unwrap();
    assert!(!still_running);
}

#[test]
fn cancel_does_not_signal_an_unrelated_process() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let request = json!({"base": base, "commit": head});
    let mut bystander = Command::new("sleep").arg("30").spawn().unwrap();
    let command = Launch::new("/bin/sh").args(["-c", "cat >/dev/null; exec sleep 30"]).cwd(std::env::temp_dir());
    let run = ReviewRun::launch(command, &request, &base, &head).unwrap();
    run.cancel_handle().cancel().unwrap();
    let still_running = bystander.try_wait().unwrap().is_none();
    bystander.kill().unwrap();
    bystander.wait().unwrap();
    assert!(still_running);
}
