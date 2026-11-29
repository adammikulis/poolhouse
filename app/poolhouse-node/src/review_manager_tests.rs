//! Reviewer supervisor plumbing; no model is simulated.
use std::sync::{Arc, mpsc};

use crate::review_manager::{ReviewEvent, ReviewManager, ReviewSpec};

#[test]
fn unavailable_runtime_reports_a_failed_run_without_a_verdict() {
    let temp = tempfile::tempdir().unwrap();
    let manager = Arc::new(ReviewManager::new());
    let (sender, receiver) = mpsc::channel();
    let spec = ReviewSpec { id: "review-test".into(), board: "project".into(), branch: "work".into(),
        head: "a".repeat(40), task: "review".into(), model: String::new(),
        state: temp.path().into(), source: temp.path().into() };
    manager.start(spec, sender).unwrap();
    assert!(matches!(receiver.recv().unwrap(), ReviewEvent::Failed { .. }));
}
