//! Plumbing-only result validation; these tests do not simulate a model.
use serde_json::json;
use crate::review_supervisor::validate_result;

#[test]
fn result_is_bound_to_the_requested_commits() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let result = json!({"base": base, "commit": head, "verdict": "accept", "findings": [],
        "checks": [{"what": "plumbing only", "result": "checked"}]});
    let raw = serde_json::to_vec(&result).unwrap();
    assert_eq!(validate_result(&raw, &base, &head).unwrap()["commit"], head);
    assert!(validate_result(&raw, &base, &"c".repeat(40)).is_err());
}

#[test]
fn invalid_and_oversized_results_are_rejected() {
    let base = "a".repeat(40);
    let head = "b".repeat(40);
    let result = json!({"base": base, "commit": head, "verdict": "accept", "findings": [], "checks": []});
    assert!(validate_result(&serde_json::to_vec(&result).unwrap(), &base, &head).is_err());
    assert!(validate_result(&vec![0; 1_048_577], &base, &head).is_err());
}
