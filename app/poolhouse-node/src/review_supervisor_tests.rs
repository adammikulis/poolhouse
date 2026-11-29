//! Plumbing-only subprocess output; these tests do not simulate a model.
use std::process::Command;

use serde_json::json;

use crate::review_supervisor::ReviewRun;

fn command(base: &str, head: &str) -> Command {
    let mut command = Command::new("/bin/sh");
    let result = json!({"base": base, "commit": head, "verdict": "accept", "findings": [],
                        "checks": [{"what": "plumbing only", "result": "checked"}]});
    command.args(["-c", &format!("cat >/dev/null; printf '%s' '{}'", result)]);
    command
}

#[test]
fn result_is_bound_to_the_requested_commits() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let request = json!({"base": base, "commit": head});
    let mut run = ReviewRun::launch(&mut command(&base, &head), &request, &base, &head).unwrap();
    assert_eq!(run.result().unwrap()["commit"], head);
    let mut wrong = ReviewRun::launch(&mut command(&base, &"c".repeat(40)), &request, &base, &head).unwrap();
    assert!(wrong.result().is_err());
}

#[test]
fn request_cannot_change_the_bound_commits() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let request = json!({"base": base, "commit": "c".repeat(40)});
    assert!(ReviewRun::launch(&mut command(&base, &head), &request, &base, &head).is_err());
}
