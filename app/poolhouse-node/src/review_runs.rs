//! Node-owned provisional review runs, persisted in the shared task log.
use std::collections::BTreeMap;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use crate::{error::{Error, Result}, fold::Entry, node::Node, row::Kind};
const KIND: &str = "review_run";
const BRANCH_SUBJECT: &str = "review-runs";
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Target { pub task: Option<String>, pub proposal: Option<String>, pub branch: String, pub base: String, pub head: String }
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum State { Queued, Running, Provisional, Cancelled, NeedsFreshAttempt }
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub struct Run { pub id: String, pub requester: String, pub target: Target, pub execution_identity: String, pub state: State, pub process_incarnation: Option<String>, pub outcome: Option<String> }
fn trusted_entry(foreign: bool, actor: &str, kind: &str) -> bool { !foreign && actor == "node" && kind == KIND }
fn transition(old: &Run, new: &Run) -> bool {
    if old.id != new.id || old.requester != new.requester || old.target != new.target || old.execution_identity != new.execution_identity { return false; }
    match (&old.state, &new.state) {
        (State::Queued, State::Running) => old.process_incarnation.is_none() && new.process_incarnation.as_ref().is_some_and(|p| !p.is_empty()) && new.outcome.is_none(),
        (State::Queued, State::Cancelled | State::NeedsFreshAttempt) => new.process_incarnation.is_none() && new.outcome.is_none(),
        (State::Running, State::Provisional) => old.process_incarnation == new.process_incarnation && new.outcome.as_ref().is_some_and(|o| !o.is_empty()),
        (State::Running, State::Cancelled | State::NeedsFreshAttempt) => old.process_incarnation == new.process_incarnation && new.outcome.is_none(),
        _ => false,
    }
}
fn digest(s: &str) -> bool { matches!(s.len(), 40 | 64) && s.bytes().all(|c| c.is_ascii_hexdigit()) }
fn validate(target: &Target, identity: &str) -> Result<()> {
    if target.branch.is_empty() || target.branch.len() > 500 || target.branch.contains(['\n', '\r']) || !digest(&target.base) || !digest(&target.head) || identity.is_empty() || identity.len() > 200 || target.task.as_ref().is_some_and(|s| s.is_empty() || s.len() > 128) || target.proposal.as_ref().is_some_and(|s| s.is_empty() || s.len() > 200) || target.proposal.is_some() != target.task.is_some() {
        return Err(Error::Invalid("a review needs an exact branch, commit pair, reviewer and matching task/proposal".into()));
    }
    Ok(())
}
fn subject(run: &Run) -> &str { run.target.task.as_deref().unwrap_or(BRANCH_SUBJECT) }
fn write(node: &mut Node, board: &str, run: &Run) -> Result<()> {
    let body = json!({"op":"record", "task":subject(run), "kind":KIND, "rid":run.id, "record":run});
    crate::fold::check_local(Kind::Task, "node", &body, "")?;
    node.host(board)?.board.append_node(Kind::Task, "node", body, "")?;
    Ok(())
}
fn fold(entries: &[Entry]) -> BTreeMap<String, Run> {
    let mut runs = BTreeMap::<String, Run>::new();
    for e in entries {
        if e.kind != Kind::Task || !trusted_entry(e.foreign, &e.actor, e.fields.get("kind").and_then(Value::as_str).unwrap_or("")) || e.fields.get("op").and_then(Value::as_str) != Some("record") { continue; }
        let Ok(run) = serde_json::from_value::<Run>(e.fields.get("record").cloned().unwrap_or(Value::Null)) else { continue };
        if e.fields.get("rid").and_then(Value::as_str) != Some(&run.id) || e.fields.get("task").and_then(Value::as_str) != Some(subject(&run)) || validate(&run.target, &run.execution_identity).is_err() { continue; }
        match runs.get(&run.id) {
            None if run.state == State::Queued && run.process_incarnation.is_none() && run.outcome.is_none() && !run.requester.is_empty() => { runs.insert(run.id.clone(), run); },
            Some(old) if transition(old, &run) => { runs.insert(run.id.clone(), run); },
            _ => (),
        }
    }
    runs
}
/// The caller authenticates and resolves the target and reviewer before invoking this node-internal function.
pub(crate) fn create(node: &mut Node, board: &str, token: &str, target: Target, execution_identity: String) -> Result<Run> {
    let access = node.access(token, board, true)?;
    access.of_board(board, "starts a review")?;
    validate(&target, &execution_identity)?;
    let run = Run { id: format!("review-{}", crate::fsutil::random_hex(16)?), requester: access.actor, target, execution_identity, state: State::Queued, process_incarnation: None, outcome: None };
    write(node, board, &run)?; Ok(run)
}
pub(crate) fn list(node: &mut Node, board: &str) -> Result<Vec<Run>> { Ok(fold(&node.view(board)?).into_values().collect()) }
pub(crate) fn get(node: &mut Node, board: &str, id: &str) -> Result<Run> { list(node, board)?.into_iter().find(|r| r.id == id).ok_or_else(|| Error::Invalid("review run not found".into())) }
/// Only the node's process supervisor supplies its owned child's incarnation and provisional result.
pub(crate) fn update(node: &mut Node, board: &str, id: &str, state: State, process_incarnation: Option<String>, outcome: Option<String>) -> Result<Run> {
    let old = get(node, board, id)?;
    let run = Run { state, process_incarnation, outcome, ..old.clone() };
    if !transition(&old, &run) { return Err(Error::Denied("invalid review-run transition".into())); }
    write(node, board, &run)?; Ok(run)
}
/// After restart, no prior process custody is inferred from a PID or other persisted identifier.
pub(crate) fn recover(node: &mut Node, board: &str) -> Result<Vec<Run>> {
    let mut recovered = Vec::new();
    for run in list(node, board)? {
        if matches!(run.state, State::Queued | State::Running) { recovered.push(update(node, board, &run.id, State::NeedsFreshAttempt, run.process_incarnation, None)?); }
    }
    Ok(recovered)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_forged_and_out_of_order_records() {
        let run = Run { id: "review-1".into(), requester: "agent".into(), target: Target { task: None, proposal: None, branch: "feature".into(), base: "a".repeat(40), head: "b".repeat(40) }, execution_identity: "checker".into(), state: State::Queued, process_incarnation: None, outcome: None };
        assert!(!transition(&run, &Run { state: State::Provisional, outcome: Some("ok".into()), ..run.clone() }));
        assert!(!trusted_entry(false, "agent", "review_run"));
        assert!(!trusted_entry(true, "node", "review_run"));
        assert!(trusted_entry(false, "node", "review_run"));
    }
    #[test]
    fn persists_run_and_recovers_unfinished_without_accepting_it() {
        let dir = tempfile::tempdir().unwrap();
        let mut node = Node::open(dir.path()).unwrap();
        node.host("demo").unwrap();
        let token = node.tokens.issue("demo", "agent", &[]).unwrap();
        let target = Target { task: None, proposal: None, branch: "feature".into(), base: "a".repeat(40), head: "b".repeat(40) };
        assert!(create(&mut node, "demo", "invalid", target.clone(), "checker".into()).is_err());
        let run = create(&mut node, "demo", &token, target, "checker".into()).unwrap();
        assert_eq!(run.requester, "agent");
        let running = update(&mut node, "demo", &run.id, State::Running, Some("process-incarnation".into()), None).unwrap();
        assert!(update(&mut node, "demo", &run.id, State::Provisional, Some("different-process".into()), Some("accepted".into())).is_err());
        drop(node);
        let mut node = Node::open(dir.path()).unwrap();
        node.host("demo").unwrap();
        assert_eq!(get(&mut node, "demo", &run.id).unwrap(), running);
        assert_eq!(recover(&mut node, "demo").unwrap()[0].state, State::NeedsFreshAttempt);
        assert!(get(&mut node, "demo", &run.id).unwrap().outcome.is_none());
        assert!(recover(&mut node, "demo").unwrap().is_empty());
    }

}
