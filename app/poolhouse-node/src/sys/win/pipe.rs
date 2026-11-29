//! The local API over a named pipe: byte mode, overlapped so a read can time out and the
//! listener can poll like a non-blocking socket, a DACL that admits the current user alone,
//! remote clients refused, and the first instance created exclusively.

use std::cell::{Cell, UnsafeCell};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, OnceLock, atomic::{AtomicBool, AtomicUsize, Ordering}};
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{DuplicateHandle, GetLastError, DUPLICATE_SAME_ACCESS, GENERIC_READ, GENERIC_WRITE, HANDLE, WAIT_OBJECT_0, WAIT_TIMEOUT};
use windows_sys::Win32::Security::{RevertToSelf, TOKEN_QUERY};
use windows_sys::Win32::Storage::FileSystem::{
    CreateFileW, ReadFile, WriteFile, FILE_FLAG_FIRST_PIPE_INSTANCE, FILE_FLAG_OVERLAPPED, OPEN_EXISTING, PIPE_ACCESS_DUPLEX, SECURITY_IDENTIFICATION, SECURITY_SQOS_PRESENT,
};
use windows_sys::Win32::System::IO::{CancelIoEx, GetOverlappedResult, OVERLAPPED};
use windows_sys::Win32::System::Pipes::{
    ConnectNamedPipe, CreateNamedPipeW, DisconnectNamedPipe, GetNamedPipeClientProcessId, GetNamedPipeServerProcessId, ImpersonateNamedPipeClient, WaitNamedPipeW, PIPE_READMODE_BYTE, PIPE_REJECT_REMOTE_CLIENTS, PIPE_TYPE_BYTE,
    PIPE_UNLIMITED_INSTANCES, PIPE_WAIT,
};
use windows_sys::Win32::System::Threading::{CreateEventW, GetCurrentProcess, GetCurrentThread, OpenThreadToken, ResetEvent, SetEvent, WaitForSingleObject};

use super::acl::{only_me, process_principal, token_sid, Descriptor};
use super::{state_key, wide, Handle};
use crate::error::{Error, Result};
use crate::sys::Principal;

const ERROR_BROKEN_PIPE: u32 = 109;
const ERROR_PIPE_BUSY: u32 = 231;
const ERROR_IO_PENDING: u32 = 997;
const ERROR_IO_INCOMPLETE: u32 = 996;
const ERROR_OPERATION_ABORTED: u32 = 995;
const ERROR_NO_DATA: u32 = 232;
const ERROR_PIPE_NOT_CONNECTED: u32 = 233;
const ERROR_PIPE_CONNECTED: u32 = 535;
const ERROR_ACCESS_DENIED: u32 = 5;
const BUFFER: u32 = 64 * 1024;
const ACCEPT_POLL_MS: u32 = 10;
const CONNECT_WAIT: Duration = Duration::from_secs(2);

pub(in crate::sys) fn endpoint_of(state: &Path) -> PathBuf {
    PathBuf::from(format!(r"\\.\pipe\poolhouse-node-{}", state_key(state)))
}

fn last() -> u32 {
    // SAFETY: reads the calling thread's last error.
    unsafe { GetLastError() }
}

/// A manual-reset event, closed when dropped.
struct Event(Handle);

impl Event {
    fn new() -> std::io::Result<Event> {
        // SAFETY: an unnamed manual-reset, unsignalled event.
        Handle::checked(unsafe { CreateEventW(std::ptr::null(), 1, 0, std::ptr::null()) }).map(Event)
    }
}

#[derive(Default)]
struct IoState { poisoned: AtomicBool, pending: AtomicUsize, retained: AtomicUsize, gate: Mutex<()> }
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct PipeIoStatus { pub poisoned: bool, pub pending: usize, pub retained: usize }
/// Keeps a run's I/O accounting observable after its stream handles close.
#[derive(Clone)]
pub struct PipeIoTracker(Arc<IoState>);
impl PipeIoTracker { pub fn status(&self) -> PipeIoStatus { self.0.status() } }
impl IoState {
    fn status(&self) -> PipeIoStatus { PipeIoStatus { poisoned: self.poisoned.load(Ordering::Acquire), pending: self.pending.load(Ordering::Acquire), retained: self.retained.load(Ordering::Acquire) } }
}
struct OwnedIo { handle: Handle, event: Event, at: UnsafeCell<OVERLAPPED>, bytes: Vec<UnsafeCell<u8>>, state: Arc<IoState> }
// SAFETY: the operation and its buffers are pinned in a Box and accessed by one
// watcher at a time; UnsafeCell permits kernel mutation until completion. Neither
// the OVERLAPPED nor the backing allocation is freed while I/O is unconfirmed.
unsafe impl Send for OwnedIo {}
impl OwnedIo {
    fn poll(&self) -> std::io::Result<Option<usize>> {
        let mut count = 0u32;
        // SAFETY: handle and OVERLAPPED remain owned and valid; this never waits.
        if unsafe { GetOverlappedResult(self.handle.0, self.at.get(), &mut count, 0) } != 0 { return Ok(Some(count as usize)); }
        let error = std::io::Error::last_os_error();
        if error.raw_os_error() == Some(ERROR_IO_INCOMPLETE as i32) { Ok(None) } else { Err(error) }
    }
    fn complete(self: Box<Self>, count: usize) -> std::io::Result<(Vec<u8>, usize)> {
        let _gate = self.state.gate.lock().unwrap_or_else(|e| e.into_inner());
        if self.state.poisoned.load(Ordering::Acquire) { return Err(std::io::Error::other("pipe has unconfirmed I/O")); }
        if count > self.bytes.len() { return Err(std::io::Error::other("invalid pipe completion size")); }
        Ok((self.bytes.into_iter().map(UnsafeCell::into_inner).collect(), count))
    }
}
fn terminal_io_error(error: &std::io::Error) -> bool {
    matches!(error.raw_os_error(), Some(code) if [ERROR_OPERATION_ABORTED, ERROR_BROKEN_PIPE, ERROR_NO_DATA, ERROR_PIPE_NOT_CONNECTED].contains(&(code as u32)))
}
type RetainedIo = Arc<Mutex<Option<Box<OwnedIo>>>>;
#[derive(Default)]
struct IoRegistry { pending: std::collections::VecDeque<RetainedIo>, active: bool, watchdog: bool, restart_pending: bool, last_error: Option<String> }
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PipeIoSchedulerStatus { pub worker_active: bool, pub watchdog_active: bool, pub restart_pending: bool, pub retained: usize, pub last_error: Option<String> }
fn unconfirmed_io() -> &'static Mutex<IoRegistry> {
    static IO: OnceLock<Mutex<IoRegistry>> = OnceLock::new();
    IO.get_or_init(|| Mutex::new(IoRegistry::default()))
}
/// A snapshot of automatic watcher availability and retained operations.
pub fn pipe_io_scheduler_status() -> PipeIoSchedulerStatus {
    let state = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner());
    PipeIoSchedulerStatus { worker_active: state.active, watchdog_active: state.watchdog, restart_pending: state.restart_pending, retained: state.pending.len(), last_error: state.last_error.clone() }
}
// Batch size follows Windows MAXIMUM_WAIT_OBJECTS; operations are rotated,
// never discarded, so a large backlog cannot permanently starve later ones.
const RETRY_BATCH: usize = 64;
// A short backoff avoids repeatedly spawning threads during resource exhaustion.
const RETRY_BACKOFF: Duration = Duration::from_millis(100);
fn process_io_batch() {
    let batch = {
        let mut registry = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner());
        let count = registry.pending.len().min(RETRY_BATCH);
        (0..count).filter_map(|_| {
            let operation = registry.pending.pop_front()?;
            registry.pending.push_back(operation.clone());
            Some(operation)
        }).collect::<Vec<_>>()
    };
    for operation in batch {
        let (complete, failure) = {
            let held = operation.lock().unwrap_or_else(|e| e.into_inner());
            match held.as_ref() {
                None => (true, None),
                Some(owned) => {
                    let waited = unsafe { WaitForSingleObject((owned.event.0).0, 0) };
                    if waited == WAIT_OBJECT_0 {
                        match owned.poll() {
                            Ok(Some(_)) => (true, None),
                            Err(error) if terminal_io_error(&error) => (true, None),
                            Err(error) => (false, Some(error.to_string())),
                            Ok(None) => (false, None),
                        }
                    } else if waited == WAIT_TIMEOUT { (false, None) }
                    else { (false, Some(std::io::Error::last_os_error().to_string())) }
                }
            }
        };
        if let Some(error) = failure { unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner()).last_error = Some(error); }
        if !complete { continue; }
        let removed = {
            let mut registry = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner());
            registry.pending.iter().position(|item| Arc::ptr_eq(item, &operation)).and_then(|index| registry.pending.remove(index)).is_some()
        };
        if removed {
            let owned = operation.lock().unwrap_or_else(|e| e.into_inner()).take();
            if let Some(owned) = owned {
                let state = owned.state.clone();
                drop(owned);
                state.retained.fetch_sub(1, Ordering::AcqRel);
                state.pending.fetch_sub(1, Ordering::AcqRel);
            }
        }
    }
}
fn retry_loop() {
    loop {
        {
            let mut registry = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner());
            if registry.pending.is_empty() { registry.active = false; return; }
        }
        process_io_batch();
        std::thread::sleep(RETRY_BACKOFF);
    }
}
fn install_retry_worker(registry: &mut IoRegistry, spawn: impl FnOnce(Box<dyn FnOnce() + Send>) -> std::io::Result<()>) -> std::io::Result<()> {
    if registry.active || registry.pending.is_empty() { return Ok(()); }
    match spawn(Box::new(|| {
        if std::panic::catch_unwind(retry_loop).is_err() {
            { let mut registry = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner()); registry.active = false; registry.last_error = Some("pipe retry worker panicked".into()); }
            ensure_watchdog();
        }
    })) {
        Ok(()) => { registry.active = true; registry.last_error = None; Ok(()) },
        Err(error) => { registry.active = false; registry.last_error = Some(error.to_string()); Err(error) }
    }
}
fn start_retry_worker_with(spawn: impl FnOnce(Box<dyn FnOnce() + Send>) -> std::io::Result<()>) -> std::io::Result<()> {
    let mut registry = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner());
    install_retry_worker(&mut registry, spawn)
}
fn start_retry_worker() -> std::io::Result<()> {
    start_retry_worker_with(|job| std::thread::Builder::new().name("windows-pipe-retry".into()).spawn(job).map(|_| ()))
}
struct WatchdogExit { registry: &'static Mutex<IoRegistry>, restart: fn() }
impl Drop for WatchdogExit {
    fn drop(&mut self) {
        let restart = {
            let mut registry = self.registry.lock().unwrap_or_else(|e| e.into_inner());
            registry.watchdog = false;
            if !registry.active && !registry.pending.is_empty() {
                registry.last_error = Some("pipe watchdog exited with retained I/O".into());
                if registry.restart_pending { false } else { registry.restart_pending = true; true }
            } else { false }
        };
        if restart { (self.restart)(); }
    }
}
fn defer_watchdog() {
    if let Err(error) = std::thread::Builder::new().name("windows-pipe-restart".into()).spawn(|| {
        std::thread::sleep(RETRY_BACKOFF);
        unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner()).restart_pending = false;
        ensure_watchdog();
    }) {
        let mut registry = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner());
        registry.restart_pending = false;
        registry.last_error = Some(format!("pipe watchdog restart unavailable: {error}"));
    }
}
fn ensure_watchdog() {
    let mut registry = unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner());
    if registry.active || registry.watchdog || registry.pending.is_empty() { return; }
    match std::thread::Builder::new().name("windows-pipe-watchdog".into()).spawn(|| {
        let _exit = WatchdogExit { registry: unconfirmed_io(), restart: defer_watchdog };
        let result = std::panic::catch_unwind(|| loop {
            std::thread::sleep(RETRY_BACKOFF);
            if start_retry_worker().is_ok() { return; }
        });
        if result.is_err() { unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner()).last_error = Some("pipe watchdog panicked".into()); }
    }) {
        Ok(_) => registry.watchdog = true,
        Err(error) => { registry.watchdog = false; registry.last_error = Some(format!("pipe retry and watchdog unavailable: {error}")); }
    }
}
/// Retry worker startup after resource exhaustion; memory stays retained on failure.
pub fn retry_unconfirmed_pipe_io() { if start_retry_worker().is_err() { ensure_watchdog(); } }
fn enqueue_io(operation: Box<OwnedIo>) {
    {
        // This gate is the timeout/poison linearization point: another already
        // started operation may finish before it, but cannot start or publish
        // successful bytes after poisoning has acquired it.
        let _gate = operation.state.gate.lock().unwrap_or_else(|e| e.into_inner());
        operation.state.pending.fetch_add(1, Ordering::AcqRel);
        operation.state.retained.fetch_add(1, Ordering::AcqRel);
        operation.state.poisoned.store(true, Ordering::Release);
    }
    unconfirmed_io().lock().unwrap_or_else(|e| e.into_inner()).pending.push_back(Arc::new(Mutex::new(Some(operation))));
}
fn quarantine(operation: Box<OwnedIo>) { enqueue_io(operation); retry_unconfirmed_pipe_io(); }
#[cfg(test)]
fn quarantine_with(operation: Box<OwnedIo>, spawn: impl FnOnce(Box<dyn FnOnce() + Send>) -> std::io::Result<()>) {
    enqueue_io(operation);
    let _ = start_retry_worker_with(spawn);
}

/// One end of a connected pipe.
pub struct Stream {
    handle: Handle,
    read_timeout: Cell<Option<Duration>>,
    write_timeout: Cell<Option<Duration>>,
    io: Arc<IoState>,
}

impl Stream {
    fn new(handle: Handle) -> Stream {
        Stream { handle, read_timeout: Cell::new(None), write_timeout: Cell::new(None), io: Arc::new(IoState::default()) }
    }

    /// Duplicate this pipe handle without making it inheritable. Each stream
    /// has its own timeout and can perform an overlapped read or write independently.
    pub fn try_clone(&self) -> std::io::Result<Stream> {
        let mut handle = std::ptr::null_mut();
        // SAFETY: current-process pseudo-handles and the source handle are valid;
        // the system returns a separate, explicitly non-inheritable handle.
        if unsafe {
            DuplicateHandle(
                GetCurrentProcess(),
                self.handle.0,
                GetCurrentProcess(),
                &mut handle,
                0,
                0,
                DUPLICATE_SAME_ACCESS,
            )
        } == 0
        {
            return Err(std::io::Error::last_os_error());
        }
        let stream = Stream::new(Handle::checked(handle)?);
        stream.read_timeout.set(self.read_timeout.get());
        stream.write_timeout.set(self.write_timeout.get());
        let mut stream = stream;
        stream.io = self.io.clone();
        Ok(stream)
    }

    /// Disconnect a server-side pipe instance, waking pending I/O and fencing
    /// every duplicate handle for this connection.
    pub fn disconnect(&self) -> std::io::Result<()> {
        // SAFETY: self owns a connected server pipe handle.
        if unsafe { DisconnectNamedPipe(self.handle.0) } != 0 { return Ok(()); }
        let error = std::io::Error::last_os_error();
        if matches!(error.raw_os_error(), Some(109 | 233)) { Ok(()) } else { Err(error) }
    }

    /// The id of the process on the client end of this pipe, as the system says.
    pub fn client_pid(&self) -> Option<u32> {
        let mut pid = 0u32;
        // SAFETY: the handle is the connected server end of a pipe, valid while `self` lives, and `pid` is valid for the write.
        let found = unsafe { GetNamedPipeClientProcessId(self.handle.0, &mut pid) };
        (found != 0 && pid > 0).then_some(pid)
    }

    /// The process serving a connected client pipe.
    pub fn server_pid(&self) -> Option<u32> {
        let mut pid = 0u32;
        // SAFETY: the handle is a connected client pipe and `pid` is valid for the write.
        let found = unsafe { GetNamedPipeServerProcessId(self.handle.0, &mut pid) };
        (found != 0 && pid > 0).then_some(pid)
    }

    /// Request read cancellation after `timeout` (None: forever). A racing
    /// completed read can still return its bytes; uncertain cancellation
    /// poisons all clones and retains the operation until it completes.
    pub fn set_read_timeout(&self, timeout: Option<Duration>) -> std::io::Result<()> {
        self.read_timeout.set(timeout);
        Ok(())
    }

    /// Request write cancellation after `timeout`. A racing completion may
    /// return successfully; uncertain cancellation poisons all clones.
    pub fn set_write_timeout(&self, timeout: Option<Duration>) -> std::io::Result<()> {
        self.write_timeout.set(timeout);
        Ok(())
    }

    /// Counts include running watchers and retained failures. Fields are
    /// sampled independently; zeros alone do not prove external quiescence.
    pub fn io_status(&self) -> PipeIoStatus { self.io.status() }
    pub fn io_tracker(&self) -> PipeIoTracker { PipeIoTracker(self.io.clone()) }

    /// Operate only on memory owned until the kernel confirms completion.
    fn transfer(&self, timeout: Option<Duration>, bytes: Vec<u8>, writing: bool) -> std::io::Result<(Vec<u8>, usize)> {
        if self.io.poisoned.load(Ordering::Acquire) { return Err(std::io::Error::other("pipe has unconfirmed I/O")); }
        if bytes.is_empty() { return Ok((bytes, 0)); }
        let duplicate = self.try_clone()?;
        let event = Event::new()?;
        let operation = Box::new(OwnedIo { handle: duplicate.handle, event, at: UnsafeCell::new(unsafe { std::mem::zeroed() }), bytes: bytes.into_iter().map(UnsafeCell::new).collect(), state: self.io.clone() });
        // SAFETY: no I/O has started and this boxed OVERLAPPED is exclusively owned.
        unsafe { (*operation.at.get()).hEvent = (operation.event.0).0; }
        let length = operation.bytes.len() as u32;
        // Serialize the kernel launch against poisoning another operation on this pipe.
        let gate = self.io.gate.lock().unwrap_or_else(|e| e.into_inner());
        if self.io.poisoned.load(Ordering::Acquire) { return Err(std::io::Error::other("pipe has unconfirmed I/O")); }
        // SAFETY: operation and its owned buffer remain at stable addresses until completion.
        let started = unsafe {
            if writing { WriteFile(operation.handle.0, operation.bytes.as_ptr().cast(), length, std::ptr::null_mut(), operation.at.get()) }
            else { ReadFile(operation.handle.0, operation.bytes.as_ptr().cast::<u8>().cast_mut(), length, std::ptr::null_mut(), operation.at.get()) }
        };
        if started == 0 && last() != ERROR_IO_PENDING { return Err(std::io::Error::last_os_error()); }
        drop(gate);
        let ms = timeout.map_or(u32::MAX, |t| t.as_millis().min(u32::MAX as u128 - 1) as u32);
        // SAFETY: the event belongs exclusively to this operation.
        let waited = unsafe { WaitForSingleObject((operation.event.0).0, ms) };
        if waited != WAIT_OBJECT_0 {
            let wait_error = if waited == WAIT_TIMEOUT { std::io::ErrorKind::TimedOut.into() } else { std::io::Error::last_os_error() };
            // SAFETY: targets only this retained handle and OVERLAPPED.
            unsafe { CancelIoEx(operation.handle.0, operation.at.get()); }
            match operation.poll() {
                Ok(Some(done)) => return operation.complete(done),
                Err(error) if error.raw_os_error() == Some(ERROR_OPERATION_ABORTED as i32) => return Err(wait_error),
                Err(error) if terminal_io_error(&error) => return Err(error),
                Err(_) => { quarantine(operation); return Err(wait_error); },
                Ok(None) => { quarantine(operation); return Err(wait_error); }
            }
        }
        match operation.poll() {
            Ok(Some(done)) => operation.complete(done),
            Err(error) if terminal_io_error(&error) => Err(error),
            Err(_) => { quarantine(operation); Err(std::io::Error::other("pipe completion was not confirmed")) },
            Ok(None) => { quarantine(operation); Err(std::io::Error::other("pipe completion was not confirmed")) }
        }
    }
}

impl Read for Stream {
    fn read(&mut self, buf: &mut [u8]) -> std::io::Result<usize> {
        let length = buf.len().min(BUFFER as usize);
        match self.transfer(self.read_timeout.get(), vec![0; length], false) {
            Ok((data, done)) => { buf[..done].copy_from_slice(&data[..done]); Ok(done) },
            Err(e) if e.raw_os_error() == Some(ERROR_BROKEN_PIPE as i32) => Ok(0),
            Err(e) => Err(e),
        }
    }
}
impl Write for Stream {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        let length = buf.len().min(BUFFER as usize);
        self.transfer(self.write_timeout.get(), buf[..length].to_vec(), true).map(|(_, done)| done)
    }
    fn flush(&mut self) -> std::io::Result<()> { Ok(()) }
}

/// The user on the other end of a pipe the node serves.
pub fn peer(stream: &Stream) -> Result<Principal> {
    // SAFETY: the handle is a connected pipe.
    if unsafe { ImpersonateNamedPipeClient(stream.handle.0) } == 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    let mut token: HANDLE = std::ptr::null_mut();
    // SAFETY: opens the impersonation token of this thread, as the process, for a handle we own.
    let opened = unsafe { OpenThreadToken(GetCurrentThread(), TOKEN_QUERY, 1, &mut token) };
    let seen = if opened == 0 { Err(std::io::Error::last_os_error()) } else { Handle::checked(token).and_then(|t| token_sid(t.0)) };
    // SAFETY: ends the impersonation begun above, whatever came of it.
    unsafe { RevertToSelf() };
    Ok(Principal::new(seen?))
}

struct Pending {
    handle: Handle,
    at: Box<OVERLAPPED>,
    event: Event,
}

// SAFETY: the OVERLAPPED is touched by one thread at a time, under the listener's mutex.
unsafe impl Send for Pending {}

impl Pending {
    /// A new pipe instance, waiting for a client.
    fn new(name: &[u16], sd: &Descriptor, first: bool) -> Result<Pending> {
        let attributes = sd.attributes();
        let open = PIPE_ACCESS_DUPLEX | FILE_FLAG_OVERLAPPED | if first { FILE_FLAG_FIRST_PIPE_INSTANCE } else { 0 };
        let mode = PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS;
        // SAFETY: `name` is NUL-ended and `attributes` points into `sd`; both outlive the call.
        let raw = unsafe { CreateNamedPipeW(name.as_ptr(), open, mode, PIPE_UNLIMITED_INSTANCES, BUFFER, BUFFER, 0, &attributes) };
        let handle = Handle::checked(raw).map_err(|e| match e.raw_os_error().map(|c| c as u32) {
            Some(ERROR_ACCESS_DENIED | ERROR_PIPE_BUSY) if first => Error::Denied("a node already runs on this state directory".into()),
            _ => Error::Io(e),
        })?;
        let event = Event::new()?;
        // SAFETY: an all-zero OVERLAPPED is the documented starting state.
        let mut at: Box<OVERLAPPED> = Box::new(unsafe { std::mem::zeroed() });
        at.hEvent = (event.0).0;
        let pending = Pending { handle, at, event };
        pending.listen()?;
        Ok(pending)
    }

    fn listen(&self) -> std::io::Result<()> {
        let at: *const OVERLAPPED = &*self.at;
        // SAFETY: the event and `at` live as long as the instance, and `Drop` waits out the call.
        unsafe { ResetEvent((self.event.0).0) };
        // SAFETY: as above.
        if unsafe { ConnectNamedPipe(self.handle.0, at.cast_mut()) } != 0 {
            return Ok(());
        }
        match last() {
            ERROR_IO_PENDING => Ok(()),
            // SAFETY: a client got in before the call; the event says so the way a finished wait would.
            ERROR_PIPE_CONNECTED => {
                unsafe { SetEvent((self.event.0).0) };
                Ok(())
            }
            _ => Err(std::io::Error::last_os_error()),
        }
    }
}

impl Drop for Pending {
    fn drop(&mut self) {
        let mut done = 0u32;
        // SAFETY: cancels the connect still waiting on `at`, then waits until the system is done with it.
        unsafe {
            CancelIoEx(self.handle.0, &*self.at);
            GetOverlappedResult(self.handle.0, &*self.at, &mut done, 1);
        }
    }
}

/// The pipe the node of a state directory listens on.
pub struct Listener {
    name: Vec<u16>,
    sd: Descriptor,
    next: Mutex<Option<Pending>>,
}

impl Listener {
    /// Create the pipe of ``state``, exclusively: `Denied` when another node holds its name.
    pub fn bind(state: &Path) -> Result<Listener> {
        let name = wide(endpoint_of(state));
        let sd = only_me("GA", "")?;
        let first = Pending::new(&name, &sd, true)?;
        Ok(Listener { name, sd, next: Mutex::new(Some(first)) })
    }

    /// The next client; `WouldBlock` when none is waiting.
    pub fn accept(&self) -> std::io::Result<Stream> {
        let mut slot = self.next.lock().map_err(|_| std::io::Error::other("the pipe lock is poisoned"))?;
        let waiting = slot.as_ref().ok_or_else(|| std::io::Error::other("the pipe has no instance"))?;
        // SAFETY: the event belongs to the pending instance.
        if unsafe { WaitForSingleObject((waiting.event.0).0, ACCEPT_POLL_MS) } != WAIT_OBJECT_0 {
            return Err(std::io::ErrorKind::WouldBlock.into());
        }
        // The event is set: a client connected, either through the overlapped call or before it (then the
        // OVERLAPPED was never filled in, so its result is not asked for). A connect that failed shows as a
        // failed first read, which closes that one connection.
        let replacement = Pending::new(&self.name, &self.sd, false).map_err(|e| std::io::Error::other(e.to_string()))?;
        let mut connected = slot.replace(replacement).ok_or_else(|| std::io::Error::other("the pipe has no instance"))?;
        Ok(Stream::new(std::mem::replace(&mut connected.handle, Handle(std::ptr::null_mut()))))
    }
}

/// Connect to the node of ``state``, waiting briefly for a busy pipe, and only to a server that runs as this user.
pub fn connect(state: &Path) -> std::io::Result<Stream> {
    let name = wide(endpoint_of(state));
    let until = Instant::now() + CONNECT_WAIT;
    let handle = loop {
        // SAFETY: `name` is NUL-ended; the pipe is opened at identification level so its server can not act as us.
        let raw = unsafe {
            CreateFileW(name.as_ptr(), GENERIC_READ | GENERIC_WRITE, 0, std::ptr::null(), OPEN_EXISTING, FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, std::ptr::null_mut())
        };
        match Handle::checked(raw) {
            Ok(handle) => break handle,
            Err(e) if e.raw_os_error() == Some(ERROR_PIPE_BUSY as i32) && Instant::now() < until => {
                // SAFETY: waits for a free instance of the named pipe.
                unsafe { WaitNamedPipeW(name.as_ptr(), 200) };
            }
            Err(e) => return Err(e),
        }
    };
    let mut server = 0u32;
    // SAFETY: the handle is a connected pipe.
    if unsafe { GetNamedPipeServerProcessId(handle.0, &mut server) } == 0 {
        return Err(std::io::Error::last_os_error());
    }
    let mine = Principal::me().map_err(|e| std::io::Error::other(e.to_string()))?;
    if process_principal(server)? != mine.0 {
        return Err(std::io::Error::new(std::io::ErrorKind::PermissionDenied, "the pipe is served by another user"));
    }
    Ok(Stream::new(handle))
}

#[cfg(test)]
mod clone_tests {
    use super::*;
    #[test]
    fn watchdog_panic_clears_running_state_and_requests_restart() {
        static RESTARTS: AtomicUsize = AtomicUsize::new(0);
        fn restart() { RESTARTS.fetch_add(1, Ordering::AcqRel); }
        let registry = Box::leak(Box::new(Mutex::new(IoRegistry { pending: std::collections::VecDeque::from([Arc::new(Mutex::new(None))]), active: false, watchdog: true, restart_pending: false, last_error: None })));
        let result = std::panic::catch_unwind(|| {
            let _guard = WatchdogExit { registry, restart };
            panic!("injected watchdog failure");
        });
        assert!(result.is_err());
        let state = registry.lock().unwrap();
        assert!(!state.watchdog);
        assert!(state.restart_pending);
        assert_eq!(state.pending.len(), 1);
        assert!(state.last_error.is_some());
        assert_eq!(RESTARTS.load(Ordering::Acquire), 1);
    }
    #[test]
    fn retry_worker_creation_failure_is_visible_and_keeps_the_operation() {
        let mut registry = IoRegistry::default();
        registry.pending.push_back(Arc::new(Mutex::new(None)));
        let error = install_retry_worker(&mut registry, |_| Err(std::io::Error::other("injected worker failure"))).unwrap_err();
        assert_eq!(error.to_string(), "injected worker failure");
        assert!(!registry.active);
        assert_eq!(registry.pending.len(), 1);
        assert_eq!(registry.last_error.as_deref(), Some("injected worker failure"));
    }
    #[test]
    fn late_completion_memory_survives_watcher_spawn_failure() {
        let temp = tempfile::tempdir().unwrap();
        let listener = Listener::bind(temp.path()).unwrap();
        let mut client = connect(temp.path()).unwrap();
        let server = loop { match listener.accept() { Ok(stream) => break stream, Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => continue, Err(e) => panic!("{e}") } };
        let mut clone = server.try_clone().unwrap();
        let tracker = server.io_tracker();
        let handle = server.try_clone().unwrap().handle;
        let event = Event::new().unwrap();
        let operation = Box::new(OwnedIo { handle, event, at: UnsafeCell::new(unsafe { std::mem::zeroed() }), bytes: (0..32).map(|_| UnsafeCell::new(0)).collect(), state: server.io.clone() });
        unsafe { (*operation.at.get()).hEvent = (operation.event.0).0; }
        // Start a real overlapped read; the client has not sent data yet.
        let started = unsafe { ReadFile(operation.handle.0, operation.bytes.as_ptr().cast::<u8>().cast_mut(), 32, std::ptr::null_mut(), operation.at.get()) };
        let error = last();
        assert_eq!(started, 0); assert_eq!(error, ERROR_IO_PENDING);
        quarantine_with(operation, |_| Err(std::io::Error::other("injected worker failure")));
        assert_eq!(tracker.status(), PipeIoStatus { poisoned: true, pending: 1, retained: 1 });
        assert!(clone.read(&mut [0]).is_err());
        drop(clone); drop(server);
        // The kernel completes the actual read after the failed watcher launch.
        client.write_all(b"x").unwrap();
        retry_unconfirmed_pipe_io();
        let until = Instant::now() + Duration::from_secs(2);
        while tracker.status().pending != 0 && Instant::now() < until { std::thread::sleep(Duration::from_millis(10)); }
        assert_eq!(tracker.status(), PipeIoStatus { poisoned: true, pending: 0, retained: 0 });
    }
    #[test]
    fn signalled_event_without_completed_io_remains_retained() {
        let temp = tempfile::tempdir().unwrap();
        let listener = Listener::bind(temp.path()).unwrap();
        let mut client = connect(temp.path()).unwrap();
        let server = loop { match listener.accept() { Ok(stream) => break stream, Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => continue, Err(e) => panic!("{e}") } };
        let handle = server.try_clone().unwrap().handle;
        let event = Event::new().unwrap();
        let operation = Box::new(OwnedIo { handle, event, at: UnsafeCell::new(unsafe { std::mem::zeroed() }), bytes: (0..32).map(|_| UnsafeCell::new(0)).collect(), state: server.io.clone() });
        unsafe { (*operation.at.get()).hEvent = (operation.event.0).0; }
        let started = unsafe { ReadFile(operation.handle.0, operation.bytes.as_ptr().cast::<u8>().cast_mut(), 32, std::ptr::null_mut(), operation.at.get()) };
        let error = last(); assert_eq!(started, 0); assert_eq!(error, ERROR_IO_PENDING);
        // A signalled event alone is insufficient: the operation is still pending.
        assert_ne!(unsafe { SetEvent((operation.event.0).0) }, 0);
        enqueue_io(operation);
        process_io_batch();
        assert_eq!(server.io_status(), PipeIoStatus { poisoned: true, pending: 1, retained: 1 });
        client.write_all(b"x").unwrap();
        let until = Instant::now() + Duration::from_secs(2);
        while server.io_status().pending != 0 && Instant::now() < until {
            retry_unconfirmed_pipe_io();
            std::thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(server.io_status(), PipeIoStatus { poisoned: true, pending: 0, retained: 0 });
    }
    #[test]
    fn completed_read_timeout_does_not_consume_the_next_message() {
        let temp = tempfile::tempdir().unwrap();
        let listener = Listener::bind(temp.path()).unwrap();
        let mut client = connect(temp.path()).unwrap();
        let mut server = loop { match listener.accept() { Ok(stream) => break stream, Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => continue, Err(e) => panic!("{e}") } };
        server.set_read_timeout(Some(Duration::from_millis(25))).unwrap();
        let mut byte = [0];
        assert_eq!(server.read(&mut byte).unwrap_err().kind(), std::io::ErrorKind::TimedOut);
        if !server.io_status().poisoned { client.write_all(b"x").unwrap(); server.read_exact(&mut byte).unwrap(); assert_eq!(&byte, b"x"); }
        else { assert!(server.read(&mut byte).is_err()); }
    }
    #[test]
    fn stalled_pipe_write_has_a_deadline() {
        let temp = tempfile::tempdir().unwrap();
        let listener = Listener::bind(temp.path()).unwrap();
        let _client = connect(temp.path()).unwrap();
        let mut server = loop { match listener.accept() { Ok(stream) => break stream, Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => continue, Err(e) => panic!("{e}") } };
        server.set_write_timeout(Some(Duration::from_millis(100))).unwrap();
        let error = server.write_all(&vec![0u8; 1024 * 1024]).unwrap_err();
        assert_eq!(error.kind(), std::io::ErrorKind::TimedOut);
    }
    #[test]
    fn duplicated_pipe_can_write_while_original_read_is_pending() {
        let temp = tempfile::tempdir().unwrap();
        let listener = Listener::bind(temp.path()).unwrap();
        let mut client = connect(temp.path()).unwrap();
        let mut server = loop {
            match listener.accept() {
                Ok(stream) => break stream,
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => continue,
                Err(e) => panic!("{e}"),
            }
        };
        server
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        client
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let mut writer = server.try_clone().unwrap();
        let reader = std::thread::spawn(move || {
            let mut byte = [0];
            server.read_exact(&mut byte).unwrap();
            byte
        });
        writer.write_all(b"x").unwrap();
        let mut byte = [0];
        client.read_exact(&mut byte).unwrap();
        assert_eq!(&byte, b"x");
        client.write_all(b"y").unwrap();
        assert_eq!(reader.join().unwrap(), *b"y");
    }
}
