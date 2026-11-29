//! Authenticated requests for provisional node-owned review runs.
use std::sync::mpsc;
use serde_json::{json, Map, Value};
use crate::{error::{Error, Result}, node::Node, review_manager::{ReviewEvent, ReviewSpec}, review_runs::{self, State, Target}};
fn text<'a>(p: &'a Map<String, Value>, key: &str) -> Result<&'a str> {
    match p.get(key) { None => Ok(""), Some(Value::String(s)) => Ok(s), _ => Err(Error::Invalid(format!("{key} is text"))) }
}
pub(crate) fn call(node: &mut Node, method: &str, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let access = node.access(token, board, true)?;
    access.of_board(board, "uses a reviewer")?;
    if method != "reviewer_start" {
        let id = text(p, "run")?;
        let run = review_runs::get(node, board, id)?;
        if method == "reviewer_cancel" {
            if access.actor != run.requester { return Err(Error::Denied("only the requester can cancel this review".into())); }
            return Ok(json!({"cancelled": node.reviewer.cancel(id)?}));
        }
        return Ok(json!(run));
    }
    let (branch, head, task, model) = (text(p, "branch")?, text(p, "commit")?, text(p, "task")?, text(p, "model")?);
    if branch.is_empty() || branch.len() > 500 || !crate::review_supervisor::full_sha(head) || task.is_empty() || task.len() > 8000 || model.len() > 256 {
        return Err(Error::Invalid("review needs a branch, full commit and bounded task".into()));
    }
    let source = node.projects.get(board).and_then(|p| p.sources.iter().find(|s| s.kind == "git")).map(|s| s.path.clone())
        .ok_or_else(|| Error::Invalid("the project has no registered git source".into()))?;
    let server = node.local_server.clone();
    if server.upgrade().is_none() { return Err(Error::Denied("review needs a running node server".into())); }
    let target = Target { task: None, proposal: None, branch: branch.into(), base: None, head: head.into() };
    let run = review_runs::create(node, board, token, target, format!("reviewer-{}", crate::fsutil::random_hex(16)?))?;
    let spec = ReviewSpec { id: run.id.clone(), board: board.into(), branch: branch.into(), head: head.into(), task: task.into(), model: model.into(), state: node.dir.clone(), source };
    let (sender, receiver) = mpsc::channel();
    let (event_board, event_token, event_source) = (board.to_string(), token.to_string(), spec.source.clone());
    let event_thread = std::thread::Builder::new().name("review-events".into()).spawn(move || {
        while let Ok(event) = receiver.recv() {
            let Some(server) = server.upgrade() else { break };
            let Ok(mut node) = server.lock() else { break };
            match event {
                ReviewEvent::Preparing { id, base, incarnation, proceed } => {
                    let allowed = review_runs::start(&mut node, &event_board, &event_token, &id, &base, incarnation).is_ok();
                    let _ = proceed.send(allowed);
                }
                ReviewEvent::Running { .. } => (),
                ReviewEvent::Proposed { id, result, .. } => {
                    if let Ok(old) = review_runs::get(&mut node, &event_board, &id) {
                        let valid = node.access(&event_token, &event_board, true).is_ok_and(|access| access.actor == old.requester && access.of_board(&event_board, "finishes a review").is_ok())
                            && node.projects.get(&event_board).is_some_and(|p| p.sources.iter().any(|s| s.kind == "git" && s.path == event_source));
                        let outcome = valid.then(|| serde_json::to_string(&result).ok()).flatten();
                        let state = if outcome.is_some() { State::Provisional } else { State::NeedsFreshAttempt };
                        let _ = review_runs::update(&mut node, &event_board, &id, state, old.process_incarnation, outcome);
                    }
                }
                ReviewEvent::Failed { id, .. } => {
                    if let Ok(old) = review_runs::get(&mut node, &event_board, &id) {
                        if matches!(old.state, State::Running | State::Queued) {
                            let _ = review_runs::update(&mut node, &event_board, &id, State::NeedsFreshAttempt, old.process_incarnation, None);
                        }
                    }
                }
                ReviewEvent::Stopped { id, .. } => {
                    if let Ok(old) = review_runs::get(&mut node, &event_board, &id) {
                        if matches!(old.state, State::Running | State::Queued) {
                            let _ = review_runs::update(&mut node, &event_board, &id, State::Cancelled, old.process_incarnation, None);
                        }
                    }
                }
            }
        }
    });
    if let Err(error) = event_thread {
        let _ = review_runs::update(node, board, &run.id, State::NeedsFreshAttempt, None, None);
        return Err(error.into());
    }
    if let Err(error) = node.reviewer.start(spec, sender) {
        let _ = review_runs::update(node, board, &run.id, State::NeedsFreshAttempt, None, None);
        return Err(error);
    }
    Ok(json!(run))
}
