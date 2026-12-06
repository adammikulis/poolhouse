//! The receiving side of test shards: who may send, the tree arriving, the run under a lease.
//!
//! Every op is a peer op, so the sender is the certificate it showed and a pool member by the
//! record at that moment. A shard belongs to the device that created it: only that device sees
//! its result or cancels it. The sender names a tier, test files and a time limit; the command
//! is built here from the saved consent, never from the request.

use std::collections::BTreeMap;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};

use super::consent::{self, Consent, Places};
use super::spec::{self, Spec};
use super::{proc, runtime};
use crate::error::{Error, Result};
use crate::fsutil::{hex, random_hex, unhex};
use crate::lease::table::{Event, Why};
use crate::lease::types::{Class, Lease, Request, Resource, State, LOCAL};
use crate::lease::rpc;
use crate::node::Node;
use crate::poolops::{wall_ms, POOL_BOARD};

pub const MOST_RUNNING: usize = 2;
pub const MOST_OPEN: usize = 6;
pub const MOST_KEPT: usize = 40;
pub const CHUNK: usize = 256 << 10;
pub const MOST_RESULT: u64 = 900 << 10;
const STALE_UPLOAD: Duration = Duration::from_secs(600);
/// Seconds past the shard time limit before requesting cancellation.
const GRACE_S: u64 = 120;
/// How long an executor that was asked to cancel may take to end before its group is ended for it: what the executor itself allows (the 10 s the
/// runner gets after SIGTERM in `poolhouse.owned_process.GRACE_S`, two 2 s waits for its output in `shard_run.CUT_S`) and a second over.
const KILL_AFTER: Duration = Duration::from_secs(15);
/// How long the group of an ended executor gets to be empty after it was signalled: the time a process in the middle of a slow system call
/// (a stalled network disk) needs to come out of it so that the signal lands.
const GONE_WITHIN: Duration = Duration::from_secs(30);
const SHARDS: &str = "shards";
/// What the holder name of a shard's lease starts with.
const HOLDER: &str = "shard-";

/// How many of ``leases`` are of shards this device runs for another one. A shard lives in this node, so it ends with it.
pub(crate) fn held_here(leases: &[Lease]) -> usize {
    leases.iter().filter(|l| l.state == State::Held && l.remote && l.board == POOL_BOARD && l.name.starts_with(HOLDER)).count()
}

const BOOT: &str = "import sys; sys.path.insert(0, sys.argv[1]); from poolhouse.fleet.shard_exec import run; raise SystemExit(run(sys.argv[2]))";
/// Variables that mark a shell as an agent's, or point a tree somewhere else: none reaches a run.
const DROPPED: [&str; 19] = ["CLAUDECODE", "AI_AGENT", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ATTENDED", "CODEX_THREAD_ID",
    "CODEX_SESSION_ID", "POOLHOUSE_AGENT", "POOLHOUSE_NONINTERACTIVE", "POOLHOUSE_WORKSPACE_TOKEN", "POOLHOUSE_WORKSPACE_AGENT",
    "POOLHOUSE_WORKSPACE_DENYLIST", "POOLHOUSE_SESSION_HARNESS", "POOLHOUSE_SESSION_ID", "POOLHOUSE_BOARD", "DEV_TEST_JOB",
    "DEV_TEST_AGENT", "PYTHONPATH", "PYTHONHOME", "POOLHOUSE_DEVICE_KEY_PASSPHRASE"];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Phase {
    Uploading,
    Running,
    Unresolved,
    Done,
    Failed,
    Cancelled,
}

impl Phase {
    fn word(self) -> &'static str {
        match self {
            Phase::Uploading => "uploading",
            Phase::Running => "running",
            Phase::Unresolved => "unresolved",
            Phase::Done => "done",
            Phase::Failed => "failed",
            Phase::Cancelled => "cancelled",
        }
    }

    fn open(self) -> bool {
        matches!(self, Phase::Uploading | Phase::Running | Phase::Unresolved)
    }
}

struct Job {
    owner: String,
    phase: Phase,
    dir: PathBuf,
    got: u64,
    hasher: Sha256,
    cancel: bool,
    touched: Instant,
    result: Option<Value>,
    error: String,
    created_ms: u64,
}

pub struct Shards {
    node: Arc<Mutex<Node>>,
    #[allow(dead_code)] // Mandatory production owner, wired into launch in the next reviewed batch.
    pub(super) live_workers: Arc<super::worker::LiveWorkers>,
    root: PathBuf,
    stop: Arc<AtomicBool>,
    jobs: Mutex<BTreeMap<String, Job>>,
    refused: Mutex<BTreeMap<String, Instant>>,
}

fn lock<T>(m: &Mutex<T>) -> Result<MutexGuard<'_, T>> {
    m.lock().map_err(|_| Error::Damaged("shards poisoned".into()))
}

fn field<'a>(req: &'a Value, key: &str) -> Result<&'a str> {
    req.get(key).and_then(Value::as_str).ok_or_else(|| Error::Invalid(format!("{key} is text")))
}

/// ``req`` holds no field outside ``allowed`` (and the envelope's `op` and `by`).
fn only(req: &Value, allowed: &[&str]) -> Result<()> {
    let m = req.as_object().ok_or_else(|| Error::Invalid("a shard request is an object".into()))?;
    match m.keys().find(|k| !matches!(k.as_str(), "op" | "by") && !allowed.contains(&k.as_str())) {
        Some(k) => Err(Error::Invalid(format!("a shard takes no field called {}", k.chars().take(40).collect::<String>()))),
        None => Ok(()),
    }
}

/// Who the sender says it is, as a label for the audit trail only: the certificate decides.
fn label(req: &Value) -> String {
    req.get("by").and_then(Value::as_str).unwrap_or("").chars().filter(|c| c.is_ascii_alphanumeric() || matches!(c, '@' | '/' | '.' | '_' | '-')).take(60).collect()
}

fn unknown() -> Error {
    Error::Invalid("no such shard".into())
}

/// Why this device does not take the tests of a device, in the words the sender is shown (it is `denied` or the `reason` of `shard_caps`). Membership
/// is the only rule: a device that turned sharing off is the one exception, and that is a setting of the device.
pub(crate) fn not_taken(consent: &Consent) -> String {
    match consent.mode {
        consent::Mode::Off => "test shards are off on this device: it turned test sharing off, and the members of its pool send it tests again once it is on".into(),
        consent::Mode::On => "this device takes tests only from the members of its pool that were invited, by a join code or at founding (a device that joined under policy open is not one), and you are not one here".into(),
    }
}

impl Shards {
    /// The host for ``node``; prior shard directories remain available for recovery.
    pub fn new(node: Arc<Mutex<Node>>, dir: &Path, stop: Arc<AtomicBool>) -> Result<Arc<Shards>> {
        let root = dir.join(SHARDS);
        crate::fsutil::private_dir(&root)?;
        let live_workers=super::worker::LiveWorkers::new(node.clone())?;
        Ok(Arc::new(Shards { node, live_workers, root, stop, jobs: Mutex::new(BTreeMap::new()), refused: Mutex::new(BTreeMap::new()) }))
    }

    pub fn handle(self: &Arc<Shards>, node: &mut Node, fp: &str, op: &str, req: &Value) -> Result<Value> {
        self.forget_stale()?;
        if op != "shard_caps" {
            self.allowed(node, fp, op)?;
        }
        match op {
            "shard_caps" => only(req, &[]).and_then(|()| self.caps(node, fp)),
            "shard_put" => only(req, &["id", "offset", "data"]).and_then(|()| self.put(fp, req)),
            "shard_start" => self.start(node, fp, req),
            "shard_status" => only(req, &["id"]).and_then(|()| self.status(fp, req)),
            "shard_cancel" => only(req, &["id"]).and_then(|()| self.cancel(fp, req)),
            _ => Err(Error::Invalid("unknown op".into())),
        }
    }

    /// A device this one does not take tests from asks nothing but `shard_caps` (`Consent::reaches`); the refusal is on the pool board,
    /// at most once a minute for each device.
    fn allowed(&self, node: &mut Node, fp: &str, op: &str) -> Result<()> {
        let consent = consent::load_or_off(&node.dir);
        let member = consent.reaches(node, fp);
        if member {
            return Ok(());
        }
        let due = lock(&self.refused)?.get(fp).is_none_or(|at| at.elapsed() > Duration::from_secs(60));
        if due {
            lock(&self.refused)?.insert(fp.into(), Instant::now());
            let name = node.members.get(fp).map(|d| d.name.clone()).unwrap_or_default();
            node.record_event("shard_refused", fp, &format!("{op} from {name} {}: not taken here ({})", &fp[..8], consent.mode.word()))?;
        }
        Err(Error::Denied(not_taken(&consent)))
    }

    fn caps(&self, node: &Node, fp: &str) -> Result<Value> {
        let consent = consent::load_or_off(&node.dir);
        let mut reason = String::new();
        let mut python = Value::Null;
        let allowed = consent.reaches(node, fp);
        if !allowed {
            reason = not_taken(&consent);
        } else {
            let places = &node.shard_places;
            // The same question `shard_start` asks, so that what this device advertises is what it then starts.
            match places.usable().and_then(|()| runtime::python_version(&places.python)).and_then(|v| runtime::fence_ready(&places.python, &places.repo).map(|()| v)) {
                Ok(v) => python = json!(v),
                Err(e) => reason = e.to_string(),
            }
        }
        let running = lock(&self.jobs)?.values().filter(|j| matches!(j.phase, Phase::Running | Phase::Unresolved)).count();
        let name = node.members.get(&node.cert.fingerprint()).map(|d| d.name.clone()).unwrap_or_default();
        Ok(json!({"accepts": reason.is_empty(), "reason": reason, "platform": runtime::platform(), "python": python, "name": name, "allowed": allowed,
                  "fingerprint": node.cert.fingerprint(), "active": running, "most_active": MOST_RUNNING, "free": MOST_RUNNING.saturating_sub(running)}))
    }

    fn put(&self, fp: &str, req: &Value) -> Result<Value> {
        let id = field(req, "id")?;
        let offset = req.get("offset").and_then(Value::as_u64).ok_or_else(|| Error::Invalid("offset is a whole number".into()))?;
        let data = unhex(field(req, "data")?).filter(|d| !d.is_empty() && d.len() <= CHUNK).ok_or_else(|| Error::Invalid(format!("data is 1 to {CHUNK} bytes of hex")))?;
        if !spec::valid_id(id) {
            return Err(Error::Invalid("the shard id is 32 lowercase hex digits".into()));
        }
        let mut jobs = lock(&self.jobs)?;
        if offset == 0 && !jobs.contains_key(id) {
            if jobs.values().filter(|j| j.phase.open()).count() >= MOST_OPEN || jobs.values().filter(|j| j.owner == fp && j.phase == Phase::Uploading).count() >= 2 {
                return Err(crate::limits::refuse("this device is taking as many shards as it can; try again shortly", format!("{MOST_OPEN} open and 2 uploading from one device"), "MOST_OPEN", "shard/host.rs"));
            }
            let dir = self.root.join(id);
            std::fs::create_dir(&dir)?;
            jobs.insert(id.into(), Job { owner: fp.into(), phase: Phase::Uploading, dir, got: 0, hasher: Sha256::new(), cancel: false,
                                          touched: Instant::now(), result: None, error: String::new(), created_ms: wall_ms() });
        }
        let job = jobs.get_mut(id).filter(|j| j.owner == fp).ok_or_else(unknown)?;
        if job.phase != Phase::Uploading || job.got != offset || job.got + data.len() as u64 > spec::MOST_PACKED {
            return Err(Error::Invalid("a tree arrives once, in order, and is at most 24 MiB".into()));
        }
        let mut file = crate::sys::private_file(OpenOptions::new().create(true).append(true)).open(job.dir.join("tree.tgz"))?;
        file.write_all(&data)?;
        job.hasher.update(&data);
        job.got += data.len() as u64;
        job.touched = Instant::now();
        Ok(json!({"id": id, "got": job.got}))
    }

    fn forget_stale(&self) -> Result<()> {
        let mut jobs = lock(&self.jobs)?;
        let old: Vec<String> = jobs.iter().filter(|(_, j)| j.phase == Phase::Uploading && j.touched.elapsed() > STALE_UPLOAD).map(|(i, _)| i.clone()).collect();
        for id in old {
            if let Some(j) = jobs.remove(&id) {
                let _ = std::fs::remove_dir_all(j.dir);
            }
        }
        let mut done: Vec<(u64, String)> = jobs.iter().filter(|(_, j)| !j.phase.open()).map(|(i, j)| (j.created_ms, i.clone())).collect();
        done.sort();
        while done.len() > MOST_KEPT {
            let (_, id) = done.remove(0);
            if let Some(j) = jobs.remove(&id) {
                let _ = std::fs::remove_dir_all(j.dir);
            }
        }
        Ok(())
    }

    fn start(self: &Arc<Shards>, node: &mut Node, fp: &str, req: &Value) -> Result<Value> {
        let places = node.shard_places.clone();
        places.usable()?;
        let spec = spec::parse(req)?;
        let version = runtime::python_version(&places.python)?;
        runtime::fence_ready(&places.python, &places.repo)?;
        let by = label(req);
        let dir = {
            let mut jobs = lock(&self.jobs)?;
            if jobs.values().filter(|j| matches!(j.phase, Phase::Running | Phase::Unresolved)).count() >= MOST_RUNNING {
                return Err(crate::limits::refuse("as many shards as may run are already running here", MOST_RUNNING, "MOST_RUNNING", "shard/host.rs"));
            }
            let job = jobs.get_mut(&spec.id).filter(|j| j.owner == fp).ok_or_else(unknown)?;
            if job.phase != Phase::Uploading || job.got != spec.size {
                return Err(Error::Invalid("the whole tree must arrive before the shard starts".into()));
            }
            if hex(&job.hasher.clone().finalize()) != spec.tree_sha256 {
                let gone = jobs.remove(&spec.id);
                gone.into_iter().for_each(|j| drop(std::fs::remove_dir_all(j.dir)));
                return Err(Error::Invalid("the tree does not match its digest".into()));
            }
            job.dir.clone()
        };
        let device = node.members.get(fp).map(|d| d.name.clone()).unwrap_or_default();
        // Who sent it, for the executor's record of what a member ran here (`fleet/member_watch.py`); the run starts without it.
        let _ = std::fs::write(dir.join("sender.json"), json!({"device": device, "fingerprint": fp, "by": by}).to_string());
        // The watcher is started before what it watches, so a device with no thread for it starts no shard.
        let (hand, handed) = std::sync::mpsc::channel::<(proc::OwnedExecutor, String, String)>();
        let (host, id, allowed_s) = (self.clone(), spec.id.clone(), spec.timeout_s + GRACE_S);
        std::thread::Builder::new().name("shard-watch".into()).spawn(move || {
            if let Ok((child, owner, lease)) = handed.recv() {
                host.watch(&id, (child, owner), &lease, allowed_s, KILL_AFTER, GONE_WITHIN);
            }
        })?;
        let lease = self.take_slots(node, &spec)?;
        let child = match launch(&places, &spec, &dir) {
            Ok(c) => c,
            Err(e) => {
                self.give_back(node, &lease);
                return Err(e);
            }
        };
        node.record_event("shard_start", &spec.id, &format!("from {device} {} by {by}: {} {} files, python {version}", &fp[..8], spec.tier, spec.files.len()))?;
        if let Some(j) = lock(&self.jobs)?.get_mut(&spec.id) {
            j.phase = Phase::Running;
        }
        hand.send((child, fp.to_string(), lease)).map_err(|_| Error::Damaged("the shard watcher ended".into()))?;
        Ok(json!({"id": req["id"], "state": "running", "python": version}))
    }

    /// The device's CPU slots for this shard from the lease service; a quota refusal when none are free.
    fn take_slots(&self, node: &mut Node, spec: &Spec) -> Result<String> {
        let name = format!("{HOLDER}{}", &spec.id[..8]);
        let count = (node.leases.cfg.cpu_slots / 2).max(1);
        let request = Request { board: POOL_BOARD.into(), name: name.clone(), resources: vec![Resource::CpuSlots { device: LOCAL.into(), count }],
            class: Class::Background, estimate_s: Some(spec.timeout_s), ttl_s: Some(spec.timeout_s + GRACE_S + 300), pid: 0, remote: true, local: false, wait: false, tag: String::new(), quiet: false };
        rpc::tick(node, &[POOL_BOARD])?;
        let (now, id) = (node.leases.now(), format!("l{}", random_hex(8)?));
        let tree = node.tree_leases(POOL_BOARD, &name);
        let id = node.leases.enqueue(now, &request, (id, tree))?;
        rpc::tick(node, &[POOL_BOARD])?;
        let held = node.leases.table.find(&id).is_some_and(|l| l.state == State::Held);
        if !held {
            let _ = node.leases.table.release(&id, &format!("{POOL_BOARD}/{name}"));
            node.leases.save()?;
            return Err(crate::limits::refuse("this device's CPU slots are in use; try again shortly", node.leases.cfg.cpu_slots, "cpu_slots", "lease-config.json"));
        }
        node.leases.save()?;
        Ok(id)
    }

    fn give_back(&self, node: &mut Node, lease: &str) {
        let Some(l) = node.leases.table.find(lease).cloned() else { return };
        if node.leases.table.release(lease, &l.holder).is_ok() {
            let _ = node.leases.save();
            let _ = rpc::mirror(node, &[Event::Ended(l, Why::Released)]);
            let _ = rpc::tick(node, &[POOL_BOARD]);
        }
    }

    /// Follow one executor to its end: ask it to cancel when told to (or past its time), end the run's group and then the executor's when it has not
    /// ended ``kill_after`` later, then sweep what the executor left in its group and say whether everything is gone.
    ///
    /// The end of the executor is seen without reaping it (`exited`), so that its number, which is its group's, is held until the sweep has been
    /// made: signalling a number after it was reaped could reach another process's group.
    fn watch(&self, id: &str, (mut child, owner): (proc::OwnedExecutor, String), lease: &str, allowed_s: u64, kill_after: Duration, gone_within: Duration) {
        let dir = lock(&self.jobs).ok().and_then(|jobs| jobs.get(id).map(|job| job.dir.clone()));
        let mut ticks = 0u32;
        let deadline = Instant::now() + Duration::from_secs(allowed_s);
        let mut asked: Option<Instant> = None;
        let mut cancelled = false;
        while !matches!(child.exited(), Ok(true)) {
            ticks += 1;
            cancelled = cancelled || (ticks % 10 == 0 && !self.still_allowed(&owner)) || self.stop.load(Ordering::SeqCst) || lock(&self.jobs).map_or(true, |j| j.get(id).is_none_or(|x| x.cancel));
            if cancelled || Instant::now() > deadline {
                cancelled = true;
                match asked {
                    None => {
                        let _ = child.cancel();
                        asked = Some(Instant::now());
                    }
                    Some(at) if at.elapsed() > kill_after => {
                        // A hung executor does not read its control pipe. The run is in a session of its own, which the executor started and a kill of
                        // the executor's group does not reach: end the run's group while the executor still holds its number, then the executor's.
                        if let Some(dir) = &dir {
                            let _ = child.kill_run(dir);
                        }
                        let _ = child.kill_group();
                        asked = Some(Instant::now());
                    }
                    Some(_) => {}
                }
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        // What is left in the executor's group is what a test left behind it; the executor is not reaped yet, so the number is still its group's.
        let signalled = child.kill_group().is_ok();
        let gone = signalled && child.group_gone(gone_within);
        self.finish(id, child.code(), cancelled, gone, lease);
    }

    /// Settle a shard whose executor ended. ``gone``: nothing of its group is left, so its slots and tree are given back; otherwise it stays
    /// unresolved, holding both, which is said in its error.
    fn finish(&self, id: &str, code: Option<i32>, cancelled: bool, gone: bool, lease: &str) {
        let Some((phase, owner, dir)) = lock(&self.jobs).ok().and_then(|mut jobs| {
            jobs.get_mut(id).map(|job| {
                let (phase, result, error) = outcome(&job.dir, code, cancelled || job.cancel, gone);
                job.phase = phase;
                job.result = result;
                job.error = error;
                (phase, job.owner.clone(), job.dir.clone())
            })
        }) else { return };
        if phase != Phase::Unresolved { let _ = std::fs::remove_file(dir.join("tree.tgz")); }
        if let Ok(mut node) = self.node.lock() {
            if phase != Phase::Unresolved { self.give_back(&mut node, lease); }
            let who = node.members.get(&owner).map(|d| d.name.clone()).unwrap_or_default();
            let _ = node.record_event("shard_done", id, &format!("{} for {who}: exit {}", phase.word(), code.map_or(-1, i64::from)));
        }
    }

    /// Whether this device still takes the tests of the sender of a running shard: turning shards off, or the sender leaving or being put out of the
    /// pool, ends its runs.
    fn still_allowed(&self, owner: &str) -> bool {
        let Ok(node) = self.node.lock() else { return false };
        consent::load_or_off(&node.dir).reaches(&node, owner)
    }

    fn status(&self, fp: &str, req: &Value) -> Result<Value> {
        let id = field(req, "id")?;
        let jobs = lock(&self.jobs)?;
        let job = jobs.get(id).filter(|j| j.owner == fp).ok_or_else(unknown)?;
        let mut out = json!({"id": id, "state": job.phase.word(), "got": job.got});
        if let Some(r) = &job.result {
            out["result"] = r.clone();
        }
        if !job.error.is_empty() {
            out["error"] = json!(job.error);
        }
        Ok(out)
    }

    fn cancel(&self, fp: &str, req: &Value) -> Result<Value> {
        let id = field(req, "id")?;
        let mut jobs = lock(&self.jobs)?;
        let job = jobs.get_mut(id).filter(|j| j.owner == fp).ok_or_else(unknown)?;
        match job.phase {
            Phase::Uploading => {
                let gone = jobs.remove(id);
                gone.into_iter().for_each(|j| drop(std::fs::remove_dir_all(j.dir)));
                Ok(json!({"id": id, "state": "cancelled"}))
            }
            Phase::Running => {
                job.cancel = true;
                Ok(json!({"id": id, "state": "cancelling"}))
            }
            done => Ok(json!({"id": id, "state": done.word()})),
        }
    }
}

/// How a finished executor ended: its result when it wrote one that fits, else why it did not. ``gone``: nothing of its group is left; when
/// something is, the shard stays unresolved (it keeps its slots and counts as running), whatever else is known.
fn outcome(dir: &Path, code: Option<i32>, cancelled: bool, gone: bool) -> (Phase, Option<Value>, String) {
    if !gone {
        return (Phase::Unresolved, None, "the executor ended but a process of its group is still there after it was ended; its slots stay held".into());
    }
    if cancelled {
        return (Phase::Cancelled, None, "cancelled; the executor and everything in its group are gone (a process that left the group on its own is not tracked)".into());
    }
    match runtime::read_result(dir) {
        Ok(Some(result)) => (Phase::Done, Some(result), String::new()),
        Ok(None) => (Phase::Failed, None, format!("the executor ended (exit {}) without a result: {}", code.map_or(-1, i64::from), runtime::tail(&dir.join("executor.log")))),
        Err(e) => (Phase::Failed, None, e.to_string()),
    }
}

/// Start the executor with a private cancellation channel.
fn launch(places: &Places, spec: &Spec, dir: &Path) -> Result<proc::OwnedExecutor> {
    let job = json!({"id": spec.id, "tree_sha256": spec.tree_sha256, "tier": spec.tier, "files": spec.files, "timeout_s": spec.timeout_s});
    std::fs::write(dir.join("spec.json"), serde_json::to_vec(&job)?)?;
    let log = crate::sys::private_file(OpenOptions::new().create(true).write(true).truncate(true)).open(dir.join("executor.log"))?;
    let mut cmd = Command::new(&places.python);
    cmd.args(["-E", "-c", BOOT]).arg(Path::new(&places.repo).join("src")).arg(dir)
        .current_dir(dir).stdout(log.try_clone()?).stderr(log);
    for name in DROPPED {
        cmd.env_remove(name);
    }
    proc::OwnedExecutor::spawn(&mut cmd).map_err(|e| Error::Invalid(format!("python {} did not start: {e}", places.python)))
}

/// A `Map` of the fields of ``req`` that a local caller may pass on (everything but `op` and `by`).
pub fn passable(args: &Map<String, Value>) -> Result<()> {
    match args.keys().find(|k| matches!(k.as_str(), "op" | "by")) {
        Some(k) => Err(Error::Denied(format!("`{k}` is not an argument: the node says which device and session ask"))),
        None => Ok(()),
    }
}

#[cfg(test)]
mod custody_tests {
    use super::*;

    #[test]
    fn a_cancelled_executor_is_unresolved_until_its_group_is_gone_and_cancelled_after() {
        let temp = tempfile::tempdir().unwrap();
        assert_eq!(outcome(temp.path(), Some(0), true, false).0, Phase::Unresolved);
        assert_eq!(outcome(temp.path(), Some(0), true, true).0, Phase::Cancelled);
        assert!(!Phase::Cancelled.open(), "a cancelled shard no longer counts toward what may run");
    }

    /// A node, its shard host and a held lease for the shard ``id``, with a running job whose executor wrote nothing and whose tree is on disk.
    fn running(temp: &Path, id: &str, lease: &str) -> (Arc<Mutex<Node>>, Arc<Shards>, PathBuf) {
        use crate::lease::table::Foreign;
        let node = Arc::new(Mutex::new(Node::open(temp).unwrap()));
        let host = Shards::new(node.clone(), temp, Arc::new(AtomicBool::new(false))).unwrap();
        let dir = host.root.join(id);
        std::fs::create_dir(&dir).unwrap();
        std::fs::write(dir.join("tree.tgz"), b"retained work").unwrap();
        {
            let mut node = node.lock().unwrap();
            node.leases.clock = Box::new(|| 1000);
            let request = Request { board: POOL_BOARD.into(), name: format!("shard-{}", &id[..8]),
                resources: vec![Resource::CpuSlots { device: LOCAL.into(), count: 1 }],
                class: Class::Interactive, estimate_s: None, ttl_s: Some(60), pid: 0,
                remote: true, local: true, wait: true, tag: String::new(), quiet: false };
            node.leases.enqueue(1000, &request, (lease.into(), 0)).unwrap();
            node.leases.tick(&Foreign::new()).unwrap();
            assert_eq!(node.leases.table.find(lease).unwrap().state, State::Held);
        }
        host.jobs.lock().unwrap().insert(id.into(), Job { owner: String::new(), phase: Phase::Running,
            dir: dir.clone(), got: 0, hasher: Sha256::new(), cancel: true, touched: Instant::now(),
            result: None, error: String::new(), created_ms: 0 });
        (node, host, dir)
    }

    #[test]
    fn a_cancelled_run_whose_group_is_not_gone_keeps_its_lease_and_tree() {
        let temp = tempfile::tempdir().unwrap();
        let id = "a".repeat(32);
        let (node, host, dir) = running(temp.path(), &id, "shard-fixture-lease");
        host.finish(&id, Some(0), false, false, "shard-fixture-lease");
        assert_eq!(host.jobs.lock().unwrap().get(&id).unwrap().phase, Phase::Unresolved);
        assert_eq!(node.lock().unwrap().leases.table.find("shard-fixture-lease").unwrap().state, State::Held);
        assert_eq!(std::fs::read(dir.join("tree.tgz")).unwrap(), b"retained work");
    }

    #[test]
    fn two_cancelled_runs_whose_groups_are_gone_leave_the_device_able_to_take_tests_again() {
        let temp = tempfile::tempdir().unwrap();
        let (first, second) = ("a".repeat(32), "b".repeat(32));
        let (node, host, dir) = running(temp.path(), &first, "shard-fixture-one");
        {
            // The second shard is on the same node and host: a second job, lease and tree.
            use crate::lease::table::Foreign;
            let mut held = node.lock().unwrap();
            let request = Request { board: POOL_BOARD.into(), name: format!("shard-{}", &second[..8]),
                resources: vec![Resource::CpuSlots { device: LOCAL.into(), count: 1 }],
                class: Class::Interactive, estimate_s: None, ttl_s: Some(60), pid: 0,
                remote: true, local: true, wait: true, tag: String::new(), quiet: false };
            held.leases.enqueue(1000, &request, ("shard-fixture-two".into(), 0)).unwrap();
            held.leases.tick(&Foreign::new()).unwrap();
        }
        let other = host.root.join(&second);
        std::fs::create_dir(&other).unwrap();
        std::fs::write(other.join("tree.tgz"), b"more work").unwrap();
        host.jobs.lock().unwrap().insert(second.clone(), Job { owner: String::new(), phase: Phase::Running, dir: other.clone(), got: 0,
            hasher: Sha256::new(), cancel: true, touched: Instant::now(), result: None, error: String::new(), created_ms: 1 });
        let busy = host.caps(&node.lock().unwrap(), "x").unwrap();
        assert_eq!(busy["active"], MOST_RUNNING, "two running shards fill the device");
        host.finish(&first, Some(0), false, true, "shard-fixture-one");
        host.finish(&second, Some(0), false, true, "shard-fixture-two");
        let free = host.caps(&node.lock().unwrap(), "x").unwrap();
        assert_eq!((free["active"].clone(), free["free"].clone()), (json!(0), json!(MOST_RUNNING)), "two cancels no longer wedge the device: {free}");
        assert!(!dir.join("tree.tgz").exists() && !other.join("tree.tgz").exists(), "their trees are deleted");
        assert!(host.jobs.lock().unwrap().values().all(|j| !j.phase.open() && j.phase == Phase::Cancelled));
        let node = node.lock().unwrap();
        assert!(["shard-fixture-one", "shard-fixture-two"].iter().all(|l| node.leases.table.find(l).is_none_or(|l| l.state != State::Held)), "their slots are given back");
    }

    #[cfg(unix)]
    #[test]
    fn a_hung_executor_is_ended_through_its_group_after_the_grace_and_the_shard_is_cancelled() {
        let temp = tempfile::tempdir().unwrap();
        let id = "c".repeat(32);
        let (node, host, dir) = running(temp.path(), &id, "shard-fixture-hung");
        // An executor that never reads its control pipe and holds a child in its group.
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "sleep 300 & sleep 300"]).current_dir(&dir);
        let executor = proc::OwnedExecutor::spawn(&mut command).unwrap();
        let began = Instant::now();
        host.watch(&id, (executor, String::new()), "shard-fixture-hung", 3600, Duration::from_millis(500), Duration::from_millis(800));
        assert!(began.elapsed() < Duration::from_secs(20), "the watch ended the hung executor: {:?}", began.elapsed());
        let jobs = host.jobs.lock().unwrap();
        assert_eq!(jobs.get(&id).unwrap().phase, Phase::Cancelled, "{}", jobs.get(&id).unwrap().error);
        assert!(!dir.join("tree.tgz").exists());
        assert!(node.lock().unwrap().leases.table.find("shard-fixture-hung").is_none_or(|l| l.state != State::Held), "its slots are given back");
    }

    /// A real executor that starts a run in a session of its own, says where it is (`run.group`, as the real executor does) and then hangs.
    #[cfg(unix)]
    const HUNG_WITH_A_RUN: &str = "import os, subprocess, sys, time\n\
        run = subprocess.Popen(['sleep', '317'], start_new_session=True)\n\
        open(os.path.join(sys.argv[1], 'run.group'), 'w').write(str(run.pid))\n\
        time.sleep(300)\n";

    #[cfg(unix)]
    #[test]
    fn a_hung_executors_run_in_its_own_session_is_ended_with_it_and_the_shard_is_gone_only_then() {
        let temp = tempfile::tempdir().unwrap();
        let id = "d".repeat(32);
        let (node, host, dir) = running(temp.path(), &id, "shard-fixture-run");
        let mut command = Command::new("python3");
        command.args(["-c", HUNG_WITH_A_RUN]).arg(&dir).current_dir(&dir);
        let executor = proc::OwnedExecutor::spawn(&mut command).unwrap();
        let until = Instant::now() + Duration::from_secs(20);
        let run = loop {
            if let Some(group) = std::fs::read_to_string(dir.join(proc::RUN_GROUP)).ok().and_then(|t| t.trim().parse::<i32>().ok()) { break group; }
            assert!(Instant::now() < until, "the run never started");
            std::thread::sleep(Duration::from_millis(20));
        };
        // SAFETY: signal 0 only asks whether a member of the group exists.
        let alive = |group: i32| unsafe { libc::killpg(group, 0) == 0 };
        assert!(alive(run), "the run is going, in a session of its own");
        host.watch(&id, (executor, String::new()), "shard-fixture-run", 3600, Duration::from_millis(500), Duration::from_millis(800));
        let until = Instant::now() + Duration::from_secs(10);
        while alive(run) && Instant::now() < until { std::thread::sleep(Duration::from_millis(20)); }
        assert!(!alive(run), "the run's own session is still there after the shard was called gone");
        assert_eq!(host.jobs.lock().unwrap().get(&id).unwrap().phase, Phase::Cancelled);
        assert!(node.lock().unwrap().leases.table.find("shard-fixture-run").is_none_or(|l| l.state != State::Held));
    }

    #[cfg(unix)]
    #[test]
    fn a_hung_executor_whose_run_is_not_known_to_the_node_stays_unresolved_with_its_slots() {
        let temp = tempfile::tempdir().unwrap();
        let id = "e".repeat(32);
        let (node, host, dir) = running(temp.path(), &id, "shard-fixture-unknown");
        // It said that a run was starting, and hangs before it says which group.
        let mut command = Command::new("python3");
        command.args(["-c", "import os, sys, time\nopen(os.path.join(sys.argv[1], 'run.group'), 'w').write('starting')\ntime.sleep(300)\n"]).arg(&dir).current_dir(&dir);
        let executor = proc::OwnedExecutor::spawn(&mut command).unwrap();
        let until = Instant::now() + Duration::from_secs(20);
        while !dir.join(proc::RUN_GROUP).exists() {
            assert!(Instant::now() < until, "the executor never started");
            std::thread::sleep(Duration::from_millis(20));
        }
        host.watch(&id, (executor, String::new()), "shard-fixture-unknown", 3600, Duration::from_millis(300), Duration::from_millis(800));
        assert_eq!(host.jobs.lock().unwrap().get(&id).unwrap().phase, Phase::Unresolved, "nothing says the run is gone");
        assert_eq!(node.lock().unwrap().leases.table.find("shard-fixture-unknown").unwrap().state, State::Held);
    }

    #[cfg(unix)]
    #[test]
    fn a_group_that_is_not_a_sessions_own_or_is_this_nodes_is_never_signalled_as_a_run() {
        let temp = tempfile::tempdir().unwrap();
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "sleep 5"]);
        let mut executor = proc::OwnedExecutor::spawn(&mut command).unwrap();
        // SAFETY: plain system calls with integers.
        let (mine, other) = unsafe { (libc::getpgrp(), libc::getppid()) };
        for group in [mine, other, 1, 0, -5] {
            std::fs::write(temp.path().join(proc::RUN_GROUP), group.to_string()).unwrap();
            assert_eq!(executor.kill_run(temp.path()).unwrap(), None, "group {group} is no run of ours");
        }
        executor.kill_group().unwrap();
    }

    #[test]
    fn restart_preserves_existing_shard_work() {
        let temp = tempfile::tempdir().unwrap();
        let old = temp.path().join("shards").join("previous");
        std::fs::create_dir_all(&old).unwrap();
        std::fs::write(old.join("output.log"), b"unfinished work").unwrap();
        let node = Arc::new(Mutex::new(Node::open(temp.path()).unwrap()));
        let _host = Shards::new(node, temp.path(), Arc::new(AtomicBool::new(false))).unwrap();
        assert_eq!(std::fs::read(old.join("output.log")).unwrap(), b"unfinished work");
    }
}
