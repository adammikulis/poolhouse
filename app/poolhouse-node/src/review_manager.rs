//! Transient process custody for node-requested review work.
use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex, atomic::{AtomicBool, Ordering}, mpsc::Sender};

use serde_json::{json, Value};

use crate::error::{Error, Result};
use crate::owned_process::Launch;
use crate::review_snapshot::ReviewSnapshot;
use crate::review_supervisor::{full_sha, ReviewCancel, ReviewRun};

#[derive(Clone)]
pub(crate) struct ReviewSpec {
    pub id: String,
    pub board: String,
    pub branch: String,
    pub head: String,
    pub task: String,
    pub model: String,
    pub state: PathBuf,
    pub source: PathBuf,
}

#[derive(Debug)]
pub(crate) enum ReviewEvent {
    Preparing { id: String, base: String, incarnation: String, proceed: std::sync::mpsc::SyncSender<bool> },
    Running { id: String, base: String, incarnation: String },
    Proposed { id: String, base: String, head: String, result: Value },
    Failed { id: String, reason: String },
    Stopped { id: String },
}

struct Control {
    stopped: AtomicBool,
    terminal: AtomicBool,
    cancel: Mutex<Option<ReviewCancel>>,
}

pub(crate) struct ReviewManager {
    active: Mutex<BTreeMap<String, Arc<Control>>>,
}

impl ReviewManager {
    pub(crate) fn new() -> Self { Self { active: Mutex::new(BTreeMap::new()) } }

    pub(crate) fn start(self: &Arc<Self>, spec: ReviewSpec, events: Sender<ReviewEvent>) -> Result<()> {
        if !crate::row::valid_name(&spec.id) || !crate::row::valid_name(&spec.board) || !full_sha(&spec.head) {
            return Err(Error::Invalid("review run needs valid identifiers and a full head commit".into()));
        }
        let control = Arc::new(Control { stopped: AtomicBool::new(false), terminal: AtomicBool::new(false), cancel: Mutex::new(None) });
        let mut active = self.active.lock().map_err(|_| Error::Damaged("review manager was poisoned".into()))?;
        if active.contains_key(&spec.id) { return Err(Error::Denied("review run is already active".into())); }
        active.insert(spec.id.clone(), control.clone());
        let (manager, id) = (self.clone(), spec.id.clone());
        if let Err(error) = std::thread::Builder::new().name("review-run".into()).spawn(move || {
            let outcome = execute(&spec, &control, &events);
            if let Ok(_guard) = control.cancel.lock() {
                let event = if control.stopped.load(Ordering::SeqCst) {
                    ReviewEvent::Stopped { id: spec.id.clone() }
                } else {
                    match outcome {
                        Ok((base, result)) => ReviewEvent::Proposed { id: spec.id.clone(), base, head: spec.head.clone(), result },
                        Err(error) => ReviewEvent::Failed { id: spec.id.clone(), reason: error.to_string() },
                    }
                };
                control.terminal.store(true, Ordering::SeqCst);
                let _ = events.send(event);
            }
            if let Ok(mut active) = manager.active.lock() { active.remove(&spec.id); }
        }) {
            active.remove(&id);
            return Err(error.into());
        }
        Ok(())
    }

    pub(crate) fn cancel(&self, id: &str) -> Result<bool> {
        let control = self.active.lock().map_err(|_| Error::Damaged("review manager was poisoned".into()))?.get(id).cloned();
        let Some(control) = control else { return Ok(false) };
        let guard = control.cancel.lock().map_err(|_| Error::Damaged("review cancellation was poisoned".into()))?;
        if control.terminal.load(Ordering::SeqCst) { return Ok(false); }
        control.stopped.store(true, Ordering::SeqCst);
        let cancel = guard.clone();
        drop(guard);
        if let Some(cancel) = cancel {
            std::thread::Builder::new().name("review-cancel".into()).spawn(move || { let _ = cancel.cancel(); })?;
        }
        Ok(true)
    }
}

fn execute(spec: &ReviewSpec, control: &Control, events: &Sender<ReviewEvent>) -> Result<(String, Value)> {
    let python = crate::review_runtime::for_current_node()
        .map_err(|_| Error::Denied("the matching review runtime is unavailable".into()))?;
    if control.stopped.load(Ordering::SeqCst) { return Err(Error::Denied("review stopped".into())); }
    let mut snapshot = ReviewSnapshot::for_branch(&spec.state, &spec.source, &spec.branch, &spec.head)
        .map_err(|_| Error::Denied("the review snapshot could not be prepared".into()))?;
    if control.stopped.load(Ordering::SeqCst) { return Err(Error::Denied("review stopped".into())); }
    let base = snapshot.base().to_string();
    let incarnation = crate::fsutil::random_hex(16)?;
    let (proceed, decision) = std::sync::mpsc::sync_channel(1);
    events.send(ReviewEvent::Preparing { id: spec.id.clone(), base: base.clone(), incarnation: incarnation.clone(), proceed })
        .map_err(|_| Error::Denied("the review record receiver stopped".into()))?;
    if !matches!(decision.recv_timeout(std::time::Duration::from_secs(30)), Ok(true))
        || control.stopped.load(Ordering::SeqCst) {
        return Err(Error::Denied("review preparation was not authorized".into()));
    }
    let mut launch = Launch::new(python.as_os_str()).args(["-I", "-m", "poolhouse", "review-worker"]).cwd(snapshot.path());
    for key in ["PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL"] {
        if let Some(value) = std::env::var_os(key) { launch.env.push((key.into(), Some(value))); }
    }
    if let Some(home) = spec.state.parent() { launch.env.push(("POOLHOUSE_HOME".into(), Some(home.as_os_str().into()))); }
    let request = json!({"name": spec.id, "board": spec.board, "directory": snapshot.path(), "base": base,
        "commit": spec.head, "task": spec.task, "model": spec.model});
    let mut run = ReviewRun::prepare(launch, &request, &base, &spec.head, &spec.state)?;
    {
        let mut guard = control.cancel.lock().map_err(|_| Error::Damaged("review cancellation was poisoned".into()))?;
        *guard = Some(run.cancel_handle());
        if control.stopped.load(Ordering::SeqCst) { return Err(Error::Denied("review stopped".into())); }
        // A reviewer may outlive its helper; preserve its checkout until custody is proven.
        snapshot.retain();
        run.start()?;
    }
    events.send(ReviewEvent::Running { id: spec.id.clone(), base: base.clone(), incarnation })
        .map_err(|_| Error::Denied("the review record receiver stopped".into()))?;
    let result = run.result()?;
    drop(run);
    snapshot.verify().map_err(|_| Error::Denied("the review snapshot changed during the run".into()))?;
    Ok((base, result))
}
