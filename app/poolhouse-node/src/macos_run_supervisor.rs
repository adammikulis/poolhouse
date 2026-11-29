//! Provisional dedicated process for one run; no guarantee covers escaped descendants.
use crate::macos_run_relay::{forward_frame, MAX_FRAME};
use crate::macos_run_spawn::{initialize_sole_waiter, Run};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::path::Path;
use std::sync::mpsc;
use std::thread;
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize)]
pub struct Request { pub program: String, pub args: Vec<String>, pub env: std::collections::BTreeMap<String, String>, pub stdin: StdinMode }

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StdinMode { Closed, Stream }

const MAX_LAUNCH_ARGS: usize = 4096;
fn validate_launch_metadata(request: &Request) -> io::Result<()> {
    if request.args.len() > MAX_LAUNCH_ARGS || request.env.len() > MAX_LAUNCH_ARGS {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "too many launch arguments"));
    }
    // Each input byte can expand to at most six JSON bytes (e.g. a control
    // character encoded as \u00XX); three bytes per argument cover punctuation.
    let mut estimated = 64usize.saturating_add(request.program.len().saturating_mul(6))
        .saturating_add(request.args.len().saturating_mul(3));
    for arg in &request.args { estimated = estimated.saturating_add(arg.len().saturating_mul(6)); }
    for (key, value) in &request.env {
        if key.is_empty() || key.contains('=') || key.contains('\0') || value.contains('\0') { return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid environment")); }
        estimated = estimated.saturating_add(key.len().saturating_add(value.len()).saturating_mul(6)).saturating_add(8);
    }
    if estimated > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidInput, "launch metadata too large")); }
    Ok(())
}

fn enqueue_completion(tx: &mpsc::SyncSender<(u8, Vec<u8>)>, mut event: (u8, Vec<u8>), deadline: std::time::Instant) -> io::Result<()> {
    loop {
        match tx.try_send(event) {
            Ok(()) => return Ok(()),
            Err(mpsc::TrySendError::Disconnected(_)) => return Err(io::Error::other("output consumer disconnected")),
            Err(mpsc::TrySendError::Full(value)) => event = value,
        }
        if std::time::Instant::now() >= deadline { return Err(io::Error::new(io::ErrorKind::TimedOut, "output completion unconfirmed")); }
        std::thread::sleep(std::time::Duration::from_millis(10));
    }
}

/// `recvmsg` on Darwin cannot set CLOEXEC atomically. Only the dedicated
/// single-thread helper may receive a directory capability; no helper threads
/// or subprocesses may start until every received fd has CLOEXEC set. This
/// snapshot checks the startup invariant, but cannot police future native code.
fn require_single_threaded_helper() -> io::Result<()> {
    let mut info: libc::proc_taskinfo = unsafe { std::mem::zeroed() };
    let size = std::mem::size_of_val(&info);
    let got = unsafe { libc::proc_pidinfo(libc::getpid(), libc::PROC_PIDTASKINFO, 0, (&mut info as *mut libc::proc_taskinfo).cast(), size as i32) };
    if got != size as i32 { return Err(io::Error::other("cannot verify helper thread state")); }
    if info.pti_threadnum != 1 { return Err(io::Error::other("directory transfer requires single-thread helper")); }
    Ok(())
}

/// The helper owns its child and is the sole waiter. stdin and stdout carry only
/// broker frames after the initial launch request; child stdio is separate.
/// EOF, a malformed frame, or a broken receiver cancels the run.
/// # Safety
/// Call only as the dedicated, disposable helper process entry point, before
/// any threads or children are created. The process must hold no unrelated
/// state or work: truncated descriptor transfer terminates it immediately.
/// The thread-count check is a snapshot and does not establish these conditions.
///
/// ```compile_fail
/// let _ = poolhouse_node::macos_run_supervisor::helper_main();
/// ```
pub unsafe fn helper_main() -> io::Result<()> {
    require_single_threaded_helper()?;
    unsafe { initialize_sole_waiter()?; }
    // Receive the capability before starting helper threads or subprocesses.
    let cwd = unsafe { crate::macos_fd_transfer::receive_directory(0)? };
    let input_socket = unsafe { crate::macos_fd_transfer::receive_input(0)? };
    let mut input = io::stdin();
    let mut header = [0u8; 4]; input.read_exact(&mut header)?;
    let size = u32::from_be_bytes(header) as usize;
    if size > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidData, "launch request too large")); }
    let mut data = vec![0; size]; input.read_exact(&mut data)?;
    let request: Request = serde_json::from_slice(&data)?;
    validate_launch_metadata(&request)?;
    // No child is started until the node sends the explicit authorization.
    use std::os::fd::FromRawFd;
    let mut control = unsafe { std::os::unix::net::UnixStream::from_raw_fd(2) };
    let mut authorization = [0]; control.read_exact(&mut authorization)?;
    if authorization != *b"S" { return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid start authorization")); }
    let args: Vec<&str> = request.args.iter().map(String::as_str).collect();
    let input_interrupt = input_socket.try_clone()?;
    let mut child = Run::spawn(Path::new(&request.program), &args, &cwd, &request.env)?;
    let pid = child.id();
    let mut wire = io::stdout();
    wire.write_all(&4u32.to_be_bytes())?; wire.write_all(&pid.to_be_bytes())?; wire.flush()?;
    let mut outgoing = child.channel.try_clone()?;
    let mut incoming = child.channel.try_clone()?;
    let stderr = child.stderr.try_clone()?;
    let stdout = child.stdout.try_clone()?;
    let (done, receiver) = mpsc::channel();
    let (stdin_tx, stdin_rx) = mpsc::channel::<io::Result<()>>();
    if request.stdin == StdinMode::Stream {
        let mut sink = child.stdin.try_clone()?;
        let input_done = done.clone();
        thread::spawn(move || {
            let mut source = input_socket;
            let result = io::copy(&mut source, &mut sink).map(|_| ());
            let _ = sink.shutdown(std::net::Shutdown::Write);
            if let Err(error) = &result { let _ = input_done.send(Err(io::Error::other(error.to_string()))); }
            let _ = stdin_tx.send(result);
        });
    } else {
        drop(input_socket);
        child.stdin.shutdown(std::net::Shutdown::Write)?;
        let _ = stdin_tx.send(Ok(()));
    }
    // Child output streams into a bounded queue. Backpressure affects only
    // output producers; cancellation is read on the other socket direction.
    let mut event_writer = control.try_clone()?;
    let (output_tx, output_rx) = mpsc::sync_channel::<(u8, Vec<u8>)>(32);
    let writer_done = done.clone();
    let (flushed_tx, flushed_rx) = mpsc::channel();
    thread::spawn(move || {
        let mut ended = [false; 2]; let mut outcome: Option<Vec<u8>> = None; let mut output_error = false;
        let result = loop {
            let (kind, bytes) = match output_rx.recv() { Ok(v) => v, Err(_) => break Err(io::Error::other("output producers ended without receipt")) };
            match kind {
                1 | 2 => {
                    if let Err(e) = event_writer.write_all(&[kind]).and_then(|_| event_writer.write_all(&(bytes.len() as u32).to_be_bytes())).and_then(|_| event_writer.write_all(&bytes)) { break Err(e); }
                },
                3 | 4 => ended[(kind - 3) as usize] = true,
                5 => outcome = Some(bytes),
                6 => output_error = true,
                _ => break Err(io::Error::other("invalid internal output event")),
            }
            if ended.iter().all(|v| *v) && outcome.is_some() {
                let mut receipt = outcome.take().unwrap();
                if output_error { receipt[0] = 0; }
                break event_writer.write_all(&[3]).and_then(|_| event_writer.write_all(&5u32.to_be_bytes())).and_then(|_| event_writer.write_all(&receipt));
            }
        };
        if result.is_err() { let _ = writer_done.send(Err(io::Error::other("output consumer disconnected"))); }
        let _ = flushed_tx.send(result.is_ok());
    });
    for (kind, mut stream) in [(1u8, stdout), (2u8, stderr)] {
        let output_tx = output_tx.clone(); let output_done = done.clone();
        thread::spawn(move || {
            let mut buffer = [0u8; 8192];
            loop { match stream.read(&mut buffer) {
                Ok(0) => break,
                Ok(n) => if output_tx.send((kind, buffer[..n].to_vec())).is_err() { return; },
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(e) => { let _ = output_tx.send((6, Vec::new())); let _ = output_done.send(Err(e)); break; }
            } }
            let _ = output_tx.send((kind + 2, Vec::new()));
        });
    }
    // Control reads remain independent from blocked output writes.
    let cancel_done = done.clone();
    thread::spawn(move || {
        let mut byte = [0]; let _ = control.read(&mut byte);
        let _ = cancel_done.send(Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled")));
    });
    let input_done = done.clone();
    thread::spawn(move || {
        let result = loop { match forward_frame(&mut input, &mut outgoing) { Ok(true) => (), Ok(false) => break Ok(()), Err(e) => break Err(e) } };
        let _ = input_done.send(result);
    });
    thread::spawn(move || {
        let mut output = io::stdout();
        let result = loop { match forward_frame(&mut incoming, &mut output) { Ok(true) => { if let Err(e) = output.flush() { break Err(e); } }, Ok(false) => break Ok(()), Err(e) => break Err(e) } };
        let _ = done.send(result);
    });
    // fd3 EOF only closes the broker channel; the process may still work.
    let (status, mut relay_ok) = loop {
        match receiver.recv_timeout(std::time::Duration::from_millis(20)) {
            Ok(Err(_)) | Err(mpsc::RecvTimeoutError::Disconnected) => {
                let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
                break (child.cancel_bounded(deadline), false);
            },
            Ok(Ok(())) | Err(mpsc::RecvTimeoutError::Timeout) => (),
        }
        match child.try_wait() {
            Ok(Some(status)) => break (Ok(status), true),
            Ok(None) => (),
            Err(e) => break (Err(e), false),
        }
    };
    // Successful status also requires the complete stdin stream to have been
    // handed to the child's pipe. A child exit or stalled producer is not EOF.
    if status.is_ok() && relay_ok {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
        loop {
            if matches!(receiver.try_recv(), Ok(Err(_)) | Err(mpsc::TryRecvError::Disconnected)) { relay_ok = false; break; }
            let remaining = deadline.saturating_duration_since(std::time::Instant::now());
            if remaining.is_zero() { relay_ok = false; break; }
            match stdin_rx.recv_timeout(remaining.min(std::time::Duration::from_millis(20))) {
                Ok(Ok(())) => break,
                Ok(Err(_)) | Err(mpsc::RecvTimeoutError::Disconnected) => { relay_ok = false; break; },
                Err(mpsc::RecvTimeoutError::Timeout) => (),
            }
        }
    }
    if !relay_ok { let _ = input_interrupt.shutdown(std::net::Shutdown::Read); }
    // If custody could not be resolved, do not invoke blocking Drop cleanup.
    // The helper will exit with an explicitly uncertain result.
    if status.is_err() { std::mem::forget(child); }
    let mut receipt = Vec::with_capacity(5);
    receipt.push(u8::from(status.is_ok() && relay_ok));
    receipt.extend_from_slice(&status.as_ref().copied().unwrap_or_default().to_be_bytes());
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    enqueue_completion(&output_tx, (5, receipt), deadline)?;
    if !flushed_rx.recv_timeout(deadline.saturating_duration_since(std::time::Instant::now())).unwrap_or(false) {
        return Err(io::Error::other("output completion unconfirmed"));
    }
    if !relay_ok { return Err(io::Error::other("run cancelled or channel failed")); }
    status?; Ok(())
}

/// Node-held helper and run channel. Child output uses a bounded streaming
/// queue; total traffic has no lifetime limit and must be accounted by the
/// resource-budget integration. The child identity is helper-reported and bound to
/// this retained helper connection; it is not an independent review authority.
#[derive(Clone, Copy, PartialEq, Eq)]
enum StartState { Pending, Started, Cancelled, Completed }
// Retain custody if an unexpectedly dead reaper cannot accept its helper.
// Retention is not bounded until the broker provides a resource queue.
struct FailedReaper { child: std::process::Child, cause: ReapFailure, attempts: u32 }
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReapFailure { ReaperUnavailable, WaitFailed { os_error: Option<i32> } }
fn failed_reapers() -> &'static std::sync::Mutex<std::collections::VecDeque<FailedReaper>> {
    static FAILED: std::sync::OnceLock<std::sync::Mutex<std::collections::VecDeque<FailedReaper>>> = std::sync::OnceLock::new();
    FAILED.get_or_init(|| std::sync::Mutex::new(std::collections::VecDeque::new()))
}
/// Diagnostic only; a process ID is not an authority or a signal target.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReapIssue { pub helper_pid: u32, pub cause: ReapFailure, pub attempts: u32 }
/// One bounded page of outstanding helpers. Retry rotates pending entries.
pub fn unreaped_helper_issues() -> Vec<ReapIssue> {
    failed_reapers().lock().unwrap_or_else(|e| e.into_inner()).iter().take(64)
        .map(|p| ReapIssue { helper_pid: p.child.id(), cause: p.cause.clone(), attempts: p.attempts }).collect()
}
/// Helpers retained after an unexpected reaper-thread failure need recovery.
pub fn unreaped_helpers() -> usize { failed_reapers().lock().unwrap_or_else(|e| e.into_inner()).len() }
fn retry_batch<T>(pending: &mut std::collections::VecDeque<T>, limit: usize, mut done: impl FnMut(&mut T) -> bool) -> usize {
    let count = pending.len().min(limit);
    for _ in 0..count {
        let mut value = pending.pop_front().expect("count bounded by queue length");
        match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| done(&mut value))) {
            Ok(true) => (),
            Ok(false) => pending.push_back(value),
            Err(panic) => { pending.push_back(value); std::panic::resume_unwind(panic); },
        }
    }
    count
}
/// Attempt at most 64 nonblocking collections; unresolved handles stay owned.
pub fn retry_unreaped_helpers() -> usize {
    let mut pending = failed_reapers().lock().unwrap_or_else(|e| e.into_inner());
    retry_batch(&mut pending, 64, |entry| {
        entry.attempts = entry.attempts.saturating_add(1);
        match entry.child.try_wait() {
            Ok(Some(_)) => true,
            Ok(None) => false,
            Err(error) => { entry.cause = ReapFailure::WaitFailed { os_error: error.raw_os_error() }; false },
        }
    });
    pending.len()
}
/// Scheduler health is diagnostic and reflects the last observed state;
/// failure never drops retained child handles. Reaping a helper does not prove
/// its descendants exited or mark its run complete.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RetrySchedulerHealth { pub active: bool, pub watchdog_active: bool, pub last_error: Option<String> }
struct RetryScheduler { wake: Option<mpsc::SyncSender<()>>, last_error: Option<String>, generation: u64, next_start: Option<std::time::Instant>, watchdog_active: bool, watchdog_next_start: Option<std::time::Instant> }
fn retry_scheduler() -> &'static std::sync::Mutex<RetryScheduler> {
    static SCHEDULER: std::sync::OnceLock<std::sync::Mutex<RetryScheduler>> = std::sync::OnceLock::new();
    SCHEDULER.get_or_init(|| std::sync::Mutex::new(RetryScheduler { wake: None, last_error: None, generation: 0, next_start: None, watchdog_active: false, watchdog_next_start: None }))
}
pub fn retry_scheduler_health() -> RetrySchedulerHealth {
    let state = retry_scheduler().lock().unwrap_or_else(|e| e.into_inner());
    RetrySchedulerHealth { active: state.wake.is_some(), watchdog_active: state.watchdog_active, last_error: state.last_error.clone() }
}
#[cfg(test)]
static WATCHDOG_START_FAILURES: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
#[cfg(test)]
static WATCHDOG_EXIT_ONCE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
#[cfg(test)]
fn inject_watchdog_exit_and_start_failures(n: usize) {
    WATCHDOG_START_FAILURES.store(n, std::sync::atomic::Ordering::Release);
    WATCHDOG_EXIT_ONCE.store(true, std::sync::atomic::Ordering::Release);
}
#[cfg(test)]
fn watchdog_start_failures_remaining() -> usize { WATCHDOG_START_FAILURES.load(std::sync::atomic::Ordering::Acquire) }
#[cfg(test)]
static RESTART_FAILURES: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
#[cfg(test)]
fn inject_scheduler_restart_failures(n: usize) { RESTART_FAILURES.store(n, std::sync::atomic::Ordering::Release); }
#[cfg(test)]
fn scheduler_restart_failures_remaining() -> usize { RESTART_FAILURES.load(std::sync::atomic::Ordering::Acquire) }
#[cfg(test)]
static PANIC_RETRY_ONCE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
#[cfg(test)]
static PANIC_RETRY_COUNT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
#[cfg(test)]
static EXIT_RETRY_ONCE: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
#[cfg(test)]
static EXIT_RETRY_COUNT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
#[cfg(test)]
static EXIT_RETRY_REMAINING: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
#[cfg(test)]
fn inject_scheduler_panic_once() {
    PANIC_RETRY_COUNT.store(0, std::sync::atomic::Ordering::Release);
    PANIC_RETRY_ONCE.store(true, std::sync::atomic::Ordering::Release);
}
#[cfg(test)]
fn scheduler_panic_count() -> usize { PANIC_RETRY_COUNT.load(std::sync::atomic::Ordering::Acquire) }
struct WorkerExit(Option<Box<dyn FnOnce() + Send>>);
impl Drop for WorkerExit { fn drop(&mut self) { if let Some(callback) = self.0.take() { callback(); } } }
fn install_retry_scheduler(state: &mut RetryScheduler, start: impl FnOnce(Box<dyn FnOnce() + Send>) -> io::Result<()>, on_exit: impl FnOnce(u64) + Send + 'static) -> io::Result<()> {
    if state.wake.is_some() { return Ok(()); }
    state.generation = match state.generation.checked_add(1) {
        Some(next) => next,
        None => { state.last_error = Some("reaper scheduler generation exhausted".into()); return Err(io::Error::other("reaper scheduler generation exhausted")); }
    };
    let generation = state.generation;
    let (tx, rx) = mpsc::sync_channel::<()>(1);
    let job = Box::new(move || {
        let _guard = WorkerExit(Some(Box::new(move || on_exit(generation))));
        loop {
            match rx.recv_timeout(std::time::Duration::from_secs(1)) {
                Ok(()) => (),
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    if unreaped_helpers() != 0 { let _ = ensure_retry_watchdog(); }
                    continue;
                },
                Err(mpsc::RecvTimeoutError::Disconnected) => return,
            }
            loop {
                #[cfg(test)]
                if EXIT_RETRY_ONCE.swap(false, std::sync::atomic::Ordering::AcqRel)
                    || EXIT_RETRY_REMAINING.fetch_update(std::sync::atomic::Ordering::AcqRel, std::sync::atomic::Ordering::Acquire, |n| n.checked_sub(1)).is_ok() {
                    EXIT_RETRY_COUNT.fetch_add(1, std::sync::atomic::Ordering::AcqRel);
                    return;
                }
                if unreaped_helpers() != 0 { let _ = ensure_retry_watchdog(); }
                let result = std::panic::catch_unwind(|| {
                    #[cfg(test)]
                    if PANIC_RETRY_ONCE.swap(false, std::sync::atomic::Ordering::AcqRel) {
                        PANIC_RETRY_COUNT.fetch_add(1, std::sync::atomic::Ordering::AcqRel);
                        panic!("injected retry panic");
                    }
                    retry_unreaped_helpers()
                });
                match result {
                    Ok(0) => break,
                    Ok(_) => (),
                    Err(_) => {
                        let mut state = retry_scheduler().lock().unwrap_or_else(|e| e.into_inner());
                        if state.generation == generation { state.last_error = Some("reaper retry worker panicked; retrying".into()); }
                    },
                }
                match rx.recv_timeout(std::time::Duration::from_secs(1)) {
                    Ok(()) | Err(mpsc::RecvTimeoutError::Timeout) => (),
                    Err(mpsc::RecvTimeoutError::Disconnected) => return,
                }
            }
        }
    });
    match start(job) {
        Ok(()) => { state.wake = Some(tx); Ok(()) },
        Err(error) => { state.last_error = Some(error.to_string()); Err(error) },
    }
}
fn scheduler_worker_exit(generation: u64) {
    {
        let mut state = retry_scheduler().lock().unwrap_or_else(|e| e.into_inner());
        if state.generation != generation { return; }
        state.wake = None;
        state.last_error = Some("reaper retry worker exited".into());
    }
    // This exiting worker remains an independent retry anchor until a
    // watchdog exists; no retained Child handle is reopened or signalled.
    while unreaped_helpers() != 0 {
        if ensure_retry_watchdog().is_ok() { break; }
        std::thread::sleep(std::time::Duration::from_secs(1));
    }
}
/// Start or restart the scheduler; later calls can recover after thread failure.
fn ensure_retry_scheduler() -> io::Result<()> {
    let mut state = retry_scheduler().lock().unwrap_or_else(|e| e.into_inner());
    if state.wake.is_some() { return Ok(()); }
    let now = std::time::Instant::now();
    if state.next_start.is_some_and(|next| now < next) { return Err(io::Error::new(io::ErrorKind::WouldBlock, "reaper restart backoff")); }
    state.next_start = Some(now + std::time::Duration::from_secs(1));
    install_retry_scheduler(&mut state, |job| {
        #[cfg(test)]
        if RESTART_FAILURES.fetch_update(std::sync::atomic::Ordering::AcqRel, std::sync::atomic::Ordering::Acquire, |n| n.checked_sub(1)).is_ok() {
            return Err(io::Error::other("injected scheduler restart failure"));
        }
        std::thread::Builder::new().name("run-reap-retry".into()).spawn(job).map(|_| ())
    }, scheduler_worker_exit)
}
struct WatchdogExit;
impl Drop for WatchdogExit {
    fn drop(&mut self) {
        let mut state = retry_scheduler().lock().unwrap_or_else(|e| e.into_inner());
        state.watchdog_active = false;
        state.last_error = Some("reaper watchdog exited".into());
        drop(state);
        while unreaped_helpers() != 0 {
            std::thread::sleep(std::time::Duration::from_secs(1));
            if ensure_retry_watchdog().is_ok() { break; }
            // An active worker periodically retries watchdog creation. If it
            // exits, its own exit guard takes over that responsibility.
            if retry_scheduler_health().active { break; }
        }
    }
}
fn install_retry_watchdog(state: &mut RetryScheduler, start: impl FnOnce(Box<dyn FnOnce() + Send>) -> io::Result<()>) -> io::Result<()> {
    if state.watchdog_active { return Ok(()); }
    let job = Box::new(|| {
        let _guard = WatchdogExit;
        loop {
            std::thread::sleep(std::time::Duration::from_secs(1));
            #[cfg(test)]
            if WATCHDOG_EXIT_ONCE.swap(false, std::sync::atomic::Ordering::AcqRel) { return; }
            if std::panic::catch_unwind(|| {
                if unreaped_helpers() != 0 { schedule_reap_retry(); }
            }).is_err() {
                retry_scheduler().lock().unwrap_or_else(|e| e.into_inner()).last_error = Some("reaper watchdog panicked; retrying".into());
            }
        }
    });
    match start(job) {
        Ok(()) => { state.watchdog_active = true; Ok(()) },
        Err(error) => { state.last_error = Some(format!("reaper watchdog unavailable: {error}")); Err(error) },
    }
}
fn ensure_retry_watchdog() -> io::Result<()> {
    let mut state = retry_scheduler().lock().unwrap_or_else(|e| e.into_inner());
    if state.watchdog_active { return Ok(()); }
    let now = std::time::Instant::now();
    if state.watchdog_next_start.is_some_and(|next| now < next) { return Err(io::Error::new(io::ErrorKind::WouldBlock, "reaper watchdog backoff")); }
    state.watchdog_next_start = Some(now + std::time::Duration::from_secs(1));
    install_retry_watchdog(&mut state, |job| {
        #[cfg(test)]
        if WATCHDOG_START_FAILURES.fetch_update(std::sync::atomic::Ordering::AcqRel, std::sync::atomic::Ordering::Acquire, |n| n.checked_sub(1)).is_ok() {
            return Err(io::Error::other("injected watchdog start failure"));
        }
        std::thread::Builder::new().name("run-reap-watchdog".into()).spawn(job).map(|_| ())
    })
}

fn schedule_reap_retry() {
    // If all thread creation fails, retained handles remain and health reports it.
    let _ = ensure_retry_watchdog();
    // One restart attempt handles an unexpectedly exited worker; a persistent
    // spawn failure remains visible and the owned handles remain retained.
    for _ in 0..2 {
        if ensure_retry_scheduler().is_err() { return; }
        let mut state = retry_scheduler().lock().unwrap_or_else(|e| e.into_inner());
        match state.wake.as_ref().map(|tx| tx.try_send(())) {
            Some(Ok(())) | Some(Err(mpsc::TrySendError::Full(()))) => return,
            Some(Err(mpsc::TrySendError::Disconnected(()))) | None => {
                state.wake = None; state.last_error = Some("reaper retry scheduler stopped".into());
            },
        }
    }
}

/// Retry starting a failed scheduler and wake it for retained handles.
pub fn recover_retry_scheduler() -> io::Result<()> {
    ensure_retry_watchdog()?;
    ensure_retry_scheduler()?;
    schedule_reap_retry();
    let state = retry_scheduler_health();
    if state.active { Ok(()) } else { Err(io::Error::other(state.last_error.unwrap_or_else(|| "reaper retry scheduler unavailable".into()))) }
}
fn retain_failed_reaper(failed: FailedReaper) {
    failed_reapers().lock().unwrap_or_else(|e| e.into_inner()).push_back(failed);
    schedule_reap_retry();
}
fn spawn_reaper() -> io::Result<mpsc::Sender<std::process::Child>> {
    let (tx, rx) = mpsc::channel::<std::process::Child>();
    std::thread::Builder::new().name("run-helper-reap".into()).spawn(move || {
        if let Ok(mut child) = rx.recv() {
            loop { match child.wait() {
                Ok(_) => break,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) => { retain_failed_reaper(FailedReaper { child, cause: ReapFailure::WaitFailed { os_error: error.raw_os_error() }, attempts: 0 }); break; }
            } }
        }
    })?;
    Ok(tx)
}
pub struct Controller {
    helper: Option<std::process::Child>,
    reaper: mpsc::Sender<std::process::Child>,
    channel: std::os::unix::net::UnixStream,
    input: std::os::unix::net::UnixStream,
    input_mode: StdinMode,
    input_taken: std::sync::atomic::AtomicBool,
    control: std::os::unix::net::UnixStream,
    started: Option<mpsc::Receiver<io::Result<u32>>>,
    child_pid: Option<u32>,
    events_taken: std::sync::atomic::AtomicBool,
    output_receipt: std::sync::Arc<std::sync::atomic::AtomicU8>,
    state: std::sync::Arc<std::sync::Mutex<StartState>>,
}
impl Controller {
    pub fn spawn(binary: &Path, request: &Request, cwd: &std::fs::File) -> io::Result<Self> {
        Self::spawn_inner(binary, request, cwd, |stream| stream.try_clone(), |job| { std::thread::Builder::new().name("run-helper-start".into()).spawn(job).map(|_| ()) }, spawn_reaper)
    }
    fn spawn_inner(binary: &Path, request: &Request, cwd: &std::fs::File, clone: impl Fn(&std::os::unix::net::UnixStream) -> io::Result<std::os::unix::net::UnixStream>, start: impl FnOnce(Box<dyn FnOnce() + Send>) -> io::Result<()>, reaper: impl FnOnce() -> io::Result<mpsc::Sender<std::process::Child>>) -> io::Result<Self> {
        use std::os::fd::OwnedFd;
        use std::process::{Command, Stdio};
        use std::time::Duration;
        if !binary.is_absolute() { return Err(io::Error::new(io::ErrorKind::InvalidInput, "absolute helper path required")); }
        if !cwd.metadata()?.is_dir() { return Err(io::Error::new(io::ErrorKind::InvalidInput, "working directory handle required")); }
        validate_launch_metadata(request)?;
        let cwd = cwd.try_clone()?;
        let payload = serde_json::to_vec(request)?;
        if payload.len() > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidInput, "launch request too large")); }
        let (channel, child_channel) = std::os::unix::net::UnixStream::pair()?;
        let (control, child_control) = std::os::unix::net::UnixStream::pair()?;
        let (input, child_input_socket) = std::os::unix::net::UnixStream::pair()?;
        // All fallible duplication and timeout setup happens before launch.
        let mut handshake = clone(&channel)?;
        let child_input: OwnedFd = clone(&child_channel)?.into();
        let child_output: OwnedFd = child_channel.into();
        let child_control: OwnedFd = child_control.into();
        handshake.set_read_timeout(Some(Duration::from_secs(10)))?;
        handshake.set_write_timeout(Some(Duration::from_secs(10)))?;
        let (started_tx, started_rx) = mpsc::channel();
        // Establish a reaper before a helper can exist.
        let reaper = reaper()?;
        // A later launch retries scheduler startup after a transient failure.
        if unreaped_helpers() != 0 { schedule_reap_retry(); }
        let helper = crate::owned_process::spawn_node(Command::new(binary).arg("__owned_run_helper").env_clear()
            .stdin(Stdio::from(child_input)).stdout(Stdio::from(child_output)).stderr(Stdio::from(child_control)))?;
        // Establish cleanup ownership before the fallible thread launch.
        let controller = Self { helper: Some(helper), reaper, channel, input, input_mode: request.stdin, input_taken: std::sync::atomic::AtomicBool::new(false), control, started: Some(started_rx), child_pid: None, events_taken: std::sync::atomic::AtomicBool::new(false), output_receipt: std::sync::Arc::new(std::sync::atomic::AtomicU8::new(0)), state: std::sync::Arc::new(std::sync::Mutex::new(StartState::Pending)) };
        start(Box::new(move || {
            let result = (|| -> io::Result<u32> {
                crate::macos_fd_transfer::send_directory(&handshake, &cwd)?;
                crate::macos_fd_transfer::send_fds(&handshake, &[child_input_socket.as_raw_fd()], b'I')?;
                handshake.write_all(&(payload.len() as u32).to_be_bytes())?; handshake.write_all(&payload)?;
                let mut ack = [0; 8]; handshake.read_exact(&mut ack)?;
                if &ack[..4] != 4u32.to_be_bytes().as_slice() { return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid child launch receipt")); }
                let pid = u32::from_be_bytes(ack[4..].try_into().unwrap());
                if pid == 0 { return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid child identity")); }
                handshake.set_read_timeout(None)?; handshake.set_write_timeout(None)?;
                Ok(pid)
            })();
            let _ = started_tx.send(result);
        }))?;
        Ok(controller)
    }
    /// Authorize launch once. Cancellation winning the state lock prevents it.
    pub fn start(&self) -> io::Result<()> {
        {
            let mut state = self.state.lock().map_err(|_| io::Error::other("run state poisoned"))?;
            if *state != StartState::Pending { return Err(io::Error::new(io::ErrorKind::Interrupted, "run no longer pending")); }
            *state = StartState::Started;
        }
        (&self.control).write_all(b"S")
    }
    /// Wait at most ten seconds for the launch receipt; the PID is diagnostic, not authority.
    pub fn wait_started(&mut self) -> io::Result<u32> {
        self.wait_started_timeout(std::time::Duration::from_secs(10))
    }
    /// A timeout retains the helper and receipt receiver so callers can cancel or retry.
    pub fn wait_started_timeout(&mut self, timeout: std::time::Duration) -> io::Result<u32> {
        if *self.state.lock().map_err(|_| io::Error::other("run state poisoned"))? == StartState::Cancelled { return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled")); }
        if let Some(pid) = self.child_pid { return Ok(pid); }
        let receiver = self.started.take().ok_or_else(|| io::Error::other("startup already failed"))?;
        let result = match receiver.recv_timeout(timeout) {
            Ok(result) => result,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                self.started = Some(receiver);
                return Err(io::Error::new(io::ErrorKind::TimedOut, "run startup is unconfirmed"));
            },
            Err(mpsc::RecvTimeoutError::Disconnected) => return Err(io::Error::other("startup worker failed")),
        };
        let pid = result?;
        if *self.state.lock().map_err(|_| io::Error::other("run state poisoned"))? == StartState::Cancelled { return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled")); }
        self.child_pid = Some(pid); Ok(pid)
    }
    pub fn helper_pid(&self) -> u32 { self.helper.as_ref().unwrap().id() }
    pub fn channel(&self) -> io::Result<std::os::unix::net::UnixStream> {
        if *self.state.lock().map_err(|_| io::Error::other("run state poisoned"))? == StartState::Cancelled { return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled")); }
        if self.child_pid.is_none() { return Err(io::Error::other("run not started")); }
        self.channel.try_clone()
    }
    /// Take the private stdin stream once; shut down its write side to send EOF.
    pub fn stdin(&self) -> io::Result<std::os::unix::net::UnixStream> {
        if *self.state.lock().map_err(|_| io::Error::other("run state poisoned"))? == StartState::Cancelled { return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled")); }
        if self.input_mode != StdinMode::Stream || self.child_pid.is_none() { return Err(io::Error::other("run stdin is unavailable")); }
        if self.input_taken.swap(true, std::sync::atomic::Ordering::AcqRel) { return Err(io::Error::other("run stdin already taken")); }
        match self.input.try_clone() { Ok(input) => Ok(input), Err(error) => { self.input_taken.store(false, std::sync::atomic::Ordering::Release); Err(error) } }
    }
    /// Take the output stream once. Slow readers apply bounded backpressure.
    pub fn events(&self) -> io::Result<OutputReader> {
        if self.child_pid.is_none() { return Err(io::Error::other("run not started")); }
        if self.events_taken.swap(true, std::sync::atomic::Ordering::AcqRel) { return Err(io::Error::other("output already taken")); }
        match self.control.try_clone() {
            Ok(stream) => Ok(OutputReader { stream, receipt: self.output_receipt.clone() }),
            Err(e) => { self.events_taken.store(false, std::sync::atomic::Ordering::Release); Err(e) }
        }
    }
    /// Obtain a separately owned cancellation channel before waiting for startup.
    pub fn cancel_handle(&self) -> io::Result<CancelHandle> {
        Ok(CancelHandle { control: self.control.try_clone()?, channel: self.channel.try_clone()?, input: self.input.try_clone()?, state: self.state.clone() })
    }
    pub fn cancel(&self) -> io::Result<()> {
        cancel_run(&self.state, &self.control, &self.channel, &self.input)
    }
    /// Success requires the caller to consume a confirmed output receipt. It
    /// does not establish that escaped descendants have exited.
    pub fn wait(&mut self) -> io::Result<()> {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        let status = loop {
            if let Some(status) = self.helper.as_mut().ok_or_else(|| io::Error::other("helper unavailable"))?.try_wait()? { break status; }
            if std::time::Instant::now() >= deadline { return Err(io::Error::new(io::ErrorKind::TimedOut, "helper completion uncertain")); }
            std::thread::sleep(std::time::Duration::from_millis(10));
        };
        if !status.success() || self.output_receipt.load(std::sync::atomic::Ordering::Acquire) != 2 {
            return Err(io::Error::other("run cleanup or channel ended uncertain"));
        }
        let mut state = self.state.lock().map_err(|_| io::Error::other("run state poisoned"))?;
        match *state {
            StartState::Started => { *state = StartState::Completed; Ok(()) },
            StartState::Completed => Ok(()),
            StartState::Pending | StartState::Cancelled => Err(io::Error::other("run cleanup or channel ended uncertain")),
        }
    }
}
/// A direct child/output observation. It does not authorize a run result or prove tree death.
pub enum OutputEvent { Stdout(Vec<u8>), Stderr(Vec<u8>), DirectChildComplete { output_complete: bool, status: Option<i32> } }
pub struct OutputReader { stream: std::os::unix::net::UnixStream, receipt: std::sync::Arc<std::sync::atomic::AtomicU8> }
impl OutputReader {
    pub fn next(&mut self) -> io::Result<OutputEvent> {
        if self.receipt.load(std::sync::atomic::Ordering::Acquire) != 0 { return Err(io::Error::new(io::ErrorKind::InvalidData, "output already complete")); }
        let mut header = [0u8; 5]; self.stream.read_exact(&mut header)?;
        let size = u32::from_be_bytes(header[1..].try_into().unwrap()) as usize;
        if size > 8192 { return Err(io::Error::new(io::ErrorKind::InvalidData, "oversized output frame")); }
        let mut bytes = vec![0; size]; self.stream.read_exact(&mut bytes)?;
        match header[0] {
            1 => Ok(OutputEvent::Stdout(bytes)), 2 => Ok(OutputEvent::Stderr(bytes)),
            3 if size == 5 && bytes[0] <= 1 => {
                let confirmed = bytes[0] == 1;
                let status = i32::from_be_bytes(bytes[1..].try_into().unwrap());
                let success = confirmed && libc::WIFEXITED(status) && libc::WEXITSTATUS(status) == 0;
                self.receipt.store(if success { 2 } else { 1 }, std::sync::atomic::Ordering::Release);
                Ok(OutputEvent::DirectChildComplete { output_complete: confirmed, status: confirmed.then_some(status) })
            },
            _ => Err(io::Error::new(io::ErrorKind::InvalidData, "invalid output frame")),
        }
    }
}
fn cancel_run(state: &std::sync::Mutex<StartState>, control: &std::os::unix::net::UnixStream,
              channel: &std::os::unix::net::UnixStream, input: &std::os::unix::net::UnixStream) -> io::Result<()> {
    {
        let mut state = state.lock().map_err(|_| io::Error::other("run state poisoned"))?;
        if *state == StartState::Completed { return Err(io::Error::new(io::ErrorKind::AlreadyExists, "run already completed")); }
        *state = StartState::Cancelled;
    }
    let result = control.shutdown(std::net::Shutdown::Write);
    let _ = channel.shutdown(std::net::Shutdown::Both);
    let _ = input.shutdown(std::net::Shutdown::Both);
    result
}

/// Cancellation remains available while another thread waits for startup or data.
pub struct CancelHandle {
    control: std::os::unix::net::UnixStream,
    channel: std::os::unix::net::UnixStream,
    input: std::os::unix::net::UnixStream,
    state: std::sync::Arc<std::sync::Mutex<StartState>>,
}
impl CancelHandle {
    pub fn cancel(&self) -> io::Result<()> {
        cancel_run(&self.state, &self.control, &self.channel, &self.input)
    }
}
impl Drop for Controller {
    fn drop(&mut self) {
        let _ = self.cancel();
        if let Some(helper) = self.helper.take() {
            if let Err(e) = self.reaper.send(helper) {
                retain_failed_reaper(FailedReaper { child: e.0, cause: ReapFailure::ReaperUnavailable, attempts: 0 });
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::Cell;
    fn reaper_test_lock() -> std::sync::MutexGuard<'static, ()> {
        static LOCK: std::sync::OnceLock<std::sync::Mutex<()>> = std::sync::OnceLock::new();
        LOCK.get_or_init(|| std::sync::Mutex::new(())).lock().unwrap_or_else(|e| e.into_inner())
    }
    use std::os::unix::fs::PermissionsExt;
    #[test]
    fn clone_failure_before_launch_never_starts_helper() {
        let dir = tempfile::tempdir().unwrap();
        let binary = dir.path().join("helper");
        let marker = dir.path().join("ran");
        std::fs::write(&binary, format!("#!/bin/sh\n: > '{}'\n", marker.display())).unwrap();
        std::fs::set_permissions(&binary, std::fs::Permissions::from_mode(0o700)).unwrap();
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let count = Cell::new(0);
        let result = Controller::spawn_inner(&binary, &request, &std::fs::File::open("/tmp").unwrap(), |stream| {
            let n = count.get() + 1; count.set(n);
            if n == 2 { Err(io::Error::other("injected duplication failure")) } else { stream.try_clone() }
        }, |_| Ok(()), spawn_reaper);
        assert!(result.is_err()); assert_eq!(count.get(), 2); assert!(!marker.exists());
    }
    #[test]
    fn thread_launch_failure_closes_control_of_spawned_helper() {
        let dir = tempfile::tempdir().unwrap();
        let binary = dir.path().join("helper");
        let marker = dir.path().join("exited");
        std::fs::write(&binary, format!("#!/bin/sh\n/bin/dd bs=1 count=1 <&2 >/dev/null 2>&1\n: > '{}'\n", marker.display())).unwrap();
        std::fs::set_permissions(&binary, std::fs::Permissions::from_mode(0o700)).unwrap();
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(&binary, &request, &std::fs::File::open("/tmp").unwrap(), |stream| stream.try_clone(), |_| Err(io::Error::other("injected thread failure")), spawn_reaper);
        assert!(result.is_err());
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while !marker.exists() { assert!(std::time::Instant::now() < deadline); std::thread::sleep(std::time::Duration::from_millis(10)); }
    }

    #[test]
    fn truncated_output_or_receipt_never_confirms_completion() {
        for bytes in [&b"\x01\0\0"[..], &b"\x03\0\0\0\x05\x01\0"[..]] {
            let (mut writer, reader) = std::os::unix::net::UnixStream::pair().unwrap();
            let receipt = std::sync::Arc::new(std::sync::atomic::AtomicU8::new(0));
            let mut reader = OutputReader { stream: reader, receipt: receipt.clone() };
            writer.write_all(bytes).unwrap(); drop(writer);
            assert!(reader.next().is_err());
            assert_eq!(receipt.load(std::sync::atomic::Ordering::Acquire), 0);
        }
    }

    #[test]
    fn completion_waits_for_full_queue_to_drain_until_deadline() {
        let (tx, rx) = mpsc::sync_channel(1);
        tx.send((1, b"queued".to_vec())).unwrap();
        let worker = std::thread::spawn(move || enqueue_completion(&tx, (5, b"receipt".to_vec()), std::time::Instant::now() + std::time::Duration::from_secs(2)));
        std::thread::sleep(std::time::Duration::from_millis(50));
        assert_eq!(rx.recv().unwrap().1, b"queued");
        assert_eq!(rx.recv().unwrap().1, b"receipt");
        worker.join().unwrap().unwrap();
    }
    #[test]
    fn completion_full_queue_timeout_is_unconfirmed() {
        let (tx, _rx) = mpsc::sync_channel(1); tx.send((1, vec![])).unwrap();
        let error = enqueue_completion(&tx, (5, vec![]), std::time::Instant::now() + std::time::Duration::from_millis(30)).unwrap_err();
        assert_eq!(error.kind(), io::ErrorKind::TimedOut);
    }

    #[test]
    fn reaper_start_failure_prevents_helper_launch() {
        let dir = tempfile::tempdir().unwrap(); let binary = dir.path().join("helper"); let marker = dir.path().join("ran");
        std::fs::write(&binary, format!("#!/bin/sh\n: > '{}'\n", marker.display())).unwrap();
        std::fs::set_permissions(&binary, std::fs::Permissions::from_mode(0o700)).unwrap();
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(&binary, &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Ok(()), || Err(io::Error::other("injected reaper creation failure")));
        assert!(result.is_err()); assert!(!marker.exists());
    }

    #[test]
    fn dead_reaper_retains_helper_for_nonblocking_retry() {
        let _guard = reaper_test_lock();
        let baseline = unreaped_helpers();
        let dir = tempfile::tempdir().unwrap(); let helper = dir.path().join("slow");
        std::fs::write(&helper, "#!/bin/sh\nexec /bin/sleep 0.5\n").unwrap();
        std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o700)).unwrap();
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(&helper, &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err()); assert_eq!(unreaped_helpers(), baseline + 1);
        assert!(unreaped_helper_issues().iter().any(|issue| issue.cause == ReapFailure::ReaperUnavailable));
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while retry_unreaped_helpers() > baseline { assert!(std::time::Instant::now() < deadline); std::thread::sleep(std::time::Duration::from_millis(10)); }
    }

    #[test]
    fn multithreaded_process_cannot_receive_helper_capability() {
        let (ready_tx, ready_rx) = mpsc::channel(); let (done_tx, done_rx) = mpsc::channel();
        let worker = std::thread::spawn(move || { ready_tx.send(()).unwrap(); let _ = done_rx.recv(); });
        ready_rx.recv().unwrap();
        assert!(require_single_threaded_helper().is_err());
        done_tx.send(()).unwrap(); worker.join().unwrap();
    }

    #[test]
    fn retry_work_is_bounded_and_rotates_unresolved_entries() {
        let mut pending: std::collections::VecDeque<_> = (0..100).collect();
        let mut visited = Vec::new();
        let attempted = retry_batch(&mut pending, 8, |item| { visited.push(*item); false });
        assert_eq!(attempted, 8); assert_eq!(visited, (0..8).collect::<Vec<_>>());
        assert_eq!(pending.front(), Some(&8)); assert_eq!(pending.len(), 100);
    }

    #[test]
    fn oversized_launch_metadata_is_rejected_before_resource_setup() {
        let cwd = std::fs::File::open("/tmp").unwrap();
        let cases = [
            Request { program: "/bin/sh".into(), args: vec![String::new(); 4097], env: Default::default(), stdin: StdinMode::Closed },
            Request { program: "/bin/sh".into(), args: vec!["a".repeat(180_000)], env: Default::default(), stdin: StdinMode::Closed },
            Request { program: "/bin/sh".into(), args: vec!["\0".repeat(180_000)], env: Default::default(), stdin: StdinMode::Closed },
            Request { program: "/bin/sh".into(), args: vec![], env: [("KEY".into(), "x".repeat(180_000))].into_iter().collect(), stdin: StdinMode::Closed },
            Request { program: "/bin/sh".into(), args: vec![], env: [("BAD=NAME".into(), "value".into())].into_iter().collect(), stdin: StdinMode::Closed },
            Request { program: "/bin/sh".into(), args: vec![], env: [("OK".into(), "bad\0value".into())].into_iter().collect(), stdin: StdinMode::Closed },
        ];
        for request in cases {
            let clone_called = Cell::new(false);
            let result = Controller::spawn_inner(Path::new("/bin/sh"), &request, &cwd, |_| {
                clone_called.set(true); Err(io::Error::other("setup reached"))
            }, |_| panic!("startup thread reached"), || panic!("reaper reached"));
            assert!(matches!(result, Err(e) if e.kind() == io::ErrorKind::InvalidInput));
            assert!(!clone_called.get());
        }
    }

    #[test]
    fn within_budget_launch_reaches_resource_setup() {
        let cwd = std::fs::File::open("/tmp").unwrap();
        let request = Request { program: "/bin/sh".into(), args: vec!["a".repeat(100_000)], env: Default::default(), stdin: StdinMode::Closed };
        let clone_called = Cell::new(false);
        let result = Controller::spawn_inner(Path::new("/bin/sh"), &request, &cwd, |_| {
            clone_called.set(true); Err(io::Error::other("setup reached"))
        }, |_| panic!("startup thread reached"), || panic!("reaper reached"));
        assert!(matches!(result, Err(e) if e.kind() == io::ErrorKind::Other));
        assert!(clone_called.get());
    }

    #[test]
    fn failed_reaper_is_automatically_retried_without_pid_signal() {
        let _guard = reaper_test_lock();
        let baseline = unreaped_helpers();
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(Path::new("/usr/bin/true"), &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err());
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(4);
        while unreaped_helpers() > baseline {
            assert!(std::time::Instant::now() < deadline, "automatic retry did not collect helper");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(retry_scheduler_health().active);
    }

    #[test]
    fn scheduler_start_failure_is_visible_and_retryable() {
        let mut state = RetryScheduler { wake: None, last_error: None, generation: 0, next_start: None, watchdog_active: false, watchdog_next_start: None };
        assert!(install_retry_scheduler(&mut state, |_| Err(io::Error::other("injected scheduler failure")), |_| {}).is_err());
        assert!(state.wake.is_none()); assert!(state.last_error.as_deref().unwrap().contains("injected scheduler failure"));
        install_retry_scheduler(&mut state, |job| std::thread::Builder::new().spawn(job).map(|_| ()), |_| {}).unwrap();
        assert!(state.wake.is_some()); assert!(state.last_error.as_deref().unwrap().contains("injected scheduler failure"));
    }

    #[test]
    fn scheduler_panic_recovers_queued_handle_without_another_submission() {
        let _guard = reaper_test_lock();
        let baseline = unreaped_helpers();
        inject_scheduler_panic_once();
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(Path::new("/usr/bin/true"), &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err());
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while scheduler_panic_count() == 0 || unreaped_helpers() > baseline {
            assert!(std::time::Instant::now() < deadline, "scheduler failed to recover after panic");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(retry_scheduler_health().active);
        assert!(retry_scheduler_health().last_error.as_deref().unwrap().contains("panicked"));
    }

    #[test]
    fn retry_panic_preserves_the_removed_entry() {
        let mut pending = std::collections::VecDeque::from([11, 22]);
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            retry_batch(&mut pending, 2, |_| panic!("injected per-entry panic"));
        }));
        assert!(result.is_err()); assert_eq!(pending, std::collections::VecDeque::from([22, 11]));
    }

    #[test]
    fn scheduler_exit_restarts_with_queued_handle_without_another_submission() {
        let _guard = reaper_test_lock(); let baseline = unreaped_helpers();
        EXIT_RETRY_COUNT.store(0, std::sync::atomic::Ordering::Release);
        EXIT_RETRY_ONCE.store(true, std::sync::atomic::Ordering::Release);
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(Path::new("/usr/bin/true"), &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err());
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        while EXIT_RETRY_COUNT.load(std::sync::atomic::Ordering::Acquire) == 0 || unreaped_helpers() > baseline {
            assert!(std::time::Instant::now() < deadline, "scheduler failed to restart");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(retry_scheduler_health().active);
        assert!(retry_scheduler_health().last_error.as_deref().unwrap().contains("exited"));
    }

    #[test]
    fn scheduler_generation_does_not_wrap() {
        let mut state = RetryScheduler { wake: None, last_error: None, generation: u64::MAX, next_start: None, watchdog_active: false, watchdog_next_start: None };
        assert!(install_retry_scheduler(&mut state, |_| panic!("must not spawn"), |_| {}).is_err());
        assert!(state.last_error.as_deref().unwrap().contains("generation exhausted"));
    }

    #[test]
    fn restart_failures_back_off_and_recover_without_new_events() {
        let _guard = reaper_test_lock();
        recover_retry_scheduler().unwrap();
        let baseline = unreaped_helpers();
        EXIT_RETRY_COUNT.store(0, std::sync::atomic::Ordering::Release);
        EXIT_RETRY_ONCE.store(true, std::sync::atomic::Ordering::Release);
        inject_scheduler_restart_failures(3);
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(Path::new("/usr/bin/true"), &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err()); let start = std::time::Instant::now();
        let deadline = start + std::time::Duration::from_secs(9);
        while scheduler_restart_failures_remaining() != 0 || EXIT_RETRY_COUNT.load(std::sync::atomic::Ordering::Acquire) == 0 || unreaped_helpers() > baseline {
            assert!(std::time::Instant::now() < deadline, "scheduler failed to recover");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(start.elapsed() >= std::time::Duration::from_secs(2));
        assert!(retry_scheduler_health().active);
        assert!(retry_scheduler_health().last_error.as_deref().unwrap().contains("injected scheduler restart failure"));
    }

    #[test]
    fn repeated_worker_exit_is_backed_off_and_recovers() {
        let _guard = reaper_test_lock(); recover_retry_scheduler().unwrap(); let baseline = unreaped_helpers();
        EXIT_RETRY_COUNT.store(0, std::sync::atomic::Ordering::Release);
        EXIT_RETRY_REMAINING.store(3, std::sync::atomic::Ordering::Release);
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(Path::new("/usr/bin/true"), &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err()); let start = std::time::Instant::now();
        let deadline = start + std::time::Duration::from_secs(9);
        while EXIT_RETRY_COUNT.load(std::sync::atomic::Ordering::Acquire) < 3 || unreaped_helpers() > baseline {
            assert!(std::time::Instant::now() < deadline, "scheduler failed to recover");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(start.elapsed() >= std::time::Duration::from_secs(2));
        assert!(retry_scheduler_health().active);
    }

    #[test]
    fn watchdog_creation_failure_is_visible_and_does_not_claim_active() {
        let mut state = RetryScheduler { wake: None, last_error: None, generation: 0, next_start: None, watchdog_active: false, watchdog_next_start: None };
        assert!(install_retry_watchdog(&mut state, |_| Err(io::Error::other("injected thread failure"))).is_err());
        assert!(!state.watchdog_active);
        assert!(state.last_error.as_deref().unwrap().contains("watchdog unavailable"));
    }

    #[test]
    fn worker_and_watchdog_partial_failure_recovers_without_new_submission() {
        let _guard = reaper_test_lock(); recover_retry_scheduler().unwrap(); let baseline = unreaped_helpers();
        let dir = tempfile::tempdir().unwrap(); let helper = dir.path().join("slow");
        std::fs::write(&helper, "#!/bin/sh\nexec /bin/sleep 4\n").unwrap();
        std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o700)).unwrap();
        inject_watchdog_exit_and_start_failures(3);
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(&helper, &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err());
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(12);
        while retry_scheduler_health().watchdog_active { assert!(std::time::Instant::now() < deadline); std::thread::sleep(std::time::Duration::from_millis(20)); }
        EXIT_RETRY_COUNT.store(0, std::sync::atomic::Ordering::Release);
        EXIT_RETRY_ONCE.store(true, std::sync::atomic::Ordering::Release);
        let retry_start = std::time::Instant::now();
        while watchdog_start_failures_remaining() != 0 || EXIT_RETRY_COUNT.load(std::sync::atomic::Ordering::Acquire) == 0 || unreaped_helpers() > baseline {
            assert!(std::time::Instant::now() < deadline, "partial failure remained stuck");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(retry_start.elapsed() >= std::time::Duration::from_secs(2));
        assert!(retry_scheduler_health().active); assert!(retry_scheduler_health().watchdog_active);
    }

    #[test]
    fn live_worker_rearms_failed_watchdog_without_new_submission() {
        let _guard = reaper_test_lock(); recover_retry_scheduler().unwrap(); let baseline = unreaped_helpers();
        let dir = tempfile::tempdir().unwrap(); let helper = dir.path().join("slow");
        std::fs::write(&helper, "#!/bin/sh\nexec /bin/sleep 4\n").unwrap();
        std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o700)).unwrap();
        inject_watchdog_exit_and_start_failures(3);
        let request = Request { program: "/bin/sleep".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
        let result = Controller::spawn_inner(&helper, &request, &std::fs::File::open("/tmp").unwrap(), |s| s.try_clone(), |_| Err(io::Error::other("injected startup failure")), || {
            let (tx, rx) = mpsc::channel(); drop(rx); Ok(tx)
        });
        assert!(result.is_err()); let deadline = std::time::Instant::now() + std::time::Duration::from_secs(12);
        while retry_scheduler_health().watchdog_active { assert!(std::time::Instant::now() < deadline); std::thread::sleep(std::time::Duration::from_millis(20)); }
        let retry_start = std::time::Instant::now();
        while watchdog_start_failures_remaining() != 0 || unreaped_helpers() > baseline || !retry_scheduler_health().watchdog_active {
            assert!(std::time::Instant::now() < deadline, "live worker failed to rearm watchdog");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        assert!(retry_start.elapsed() >= std::time::Duration::from_secs(2));
        assert!(retry_scheduler_health().active);
    }

}
