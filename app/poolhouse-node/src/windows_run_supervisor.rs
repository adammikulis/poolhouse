//! Provisional generic Windows run supervisor. This does not establish review,
//! workspace-scope, or complete descendant-termination authority.
use crate::owned_process::{self, Launch, OwnedProcess, PendingFileTransfer, TransferCustody};
use crate::sys::Stream;
use crate::windows_run_channels::{self, ChannelGate, ChildEndpoint};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::io::{self, Read, Write};
use std::path::Path;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    mpsc, Arc, Mutex,
};
use std::time::{Duration, Instant};

// Bound launch metadata and relay frames before allocating them.
const MAX_FRAME: usize = 1_048_576;
#[derive(Serialize, Deserialize)]
pub struct Request {
    pub program: String,
    pub args: Vec<String>,
    pub env: BTreeMap<String, String>,
    pub stdin: StdinMode,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StdinMode {
    Closed,
    Stream,
}
#[derive(Serialize, Deserialize)]
struct Bootstrap {
    request: Request,
    cwd_handle: usize,
    nonce: [u8; 32],
}
fn frame_write(w: &mut impl Write, bytes: &[u8]) -> io::Result<()> {
    if bytes.len() > MAX_FRAME {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "run frame too large",
        ));
    }
    w.write_all(&(bytes.len() as u32).to_be_bytes())?;
    w.write_all(bytes)
}
fn frame_read(r: &mut impl Read) -> io::Result<Vec<u8>> {
    let mut n = [0u8; 4];
    r.read_exact(&mut n)?;
    let n = u32::from_be_bytes(n) as usize;
    if n > MAX_FRAME {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "run frame too large",
        ));
    }
    let mut bytes = vec![0; n];
    r.read_exact(&mut bytes)?;
    Ok(bytes)
}
#[derive(Clone, Copy, Eq, PartialEq)]
enum Phase {
    Pending,
    Started,
    Cancelled,
    Completed,
}
struct Shared {
    phase: Phase,
    channels: Option<Channels>,
}
struct Channels {
    events: Option<Stream>,
    input: Option<Stream>,
    broker: Option<Stream>,
}
#[derive(Clone)]
pub struct CancelHandle {
    shared: Arc<Mutex<Shared>>,
    helper: Arc<Mutex<OwnedProcess>>,
    custody: TransferCustody,
    gates: Arc<Vec<ChannelGate>>,
    fence: Arc<Mutex<FenceStatus>>,
}
/// Channel fencing state does not claim process/job termination.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum FenceStatus {
    Idle,
    Running,
    Failed(String),
    Complete,
}
fn unresolved_fences() -> &'static Mutex<Vec<CancelHandle>> {
    static FENCES: std::sync::OnceLock<Mutex<Vec<CancelHandle>>> = std::sync::OnceLock::new();
    FENCES.get_or_init(|| Mutex::new(Vec::new()))
}
/// Retry previously failed fencing without holding the registry during OS calls.
pub fn retry_unresolved_fences() {
    let pending = std::mem::take(
        &mut *unresolved_fences()
            .lock()
            .unwrap_or_else(|e| e.into_inner()),
    );
    for cancel in pending {
        cancel.schedule_fence();
    }
}
impl CancelHandle {
    pub fn fence_status(&self) -> FenceStatus {
        self.fence.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }
    fn claim_fence(&self) -> io::Result<bool> {
        let mut status = self.fence.lock().unwrap_or_else(|e| e.into_inner());
        match *status {
            FenceStatus::Complete => Ok(false),
            FenceStatus::Running => Err(io::Error::new(
                io::ErrorKind::WouldBlock,
                "run fencing is still pending",
            )),
            _ => {
                *status = FenceStatus::Running;
                Ok(true)
            }
        }
    }
    fn settle_fence(&self, result: &io::Result<()>) {
        let mut status = self.fence.lock().unwrap_or_else(|e| e.into_inner());
        let mut pending = unresolved_fences()
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        *status = match result {
            Ok(()) => {
                pending.retain(|other| !Arc::ptr_eq(&other.shared, &self.shared));
                FenceStatus::Complete
            }
            Err(error) => {
                if !pending
                    .iter()
                    .any(|other| Arc::ptr_eq(&other.shared, &self.shared))
                {
                    pending.push(self.clone());
                }
                FenceStatus::Failed(error.to_string())
            }
        };
    }
    fn fence_claimed(&self, action: impl FnOnce() -> io::Result<()>) -> io::Result<()> {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(action))
            .unwrap_or_else(|_| Err(io::Error::other("run fencing panicked")));
        self.settle_fence(&result);
        result
    }
    fn disconnect_gates(&self) -> io::Result<()> {
        let mut failure = None;
        for gate in self.gates.iter() {
            if let Err(error) = gate.cancel() {
                if failure.is_none() {
                    failure = Some(error);
                }
            }
        }
        match failure {
            Some(error) => Err(error),
            None => Ok(()),
        }
    }
    fn schedule_fence(&self) {
        self.schedule_fence_with(|job| {
            std::thread::Builder::new()
                .name("windows-run-fence".into())
                .spawn(job)
                .map(|_| ())
        });
    }
    fn schedule_fence_with(&self, spawn: impl FnOnce(Box<dyn FnOnce() + Send>) -> io::Result<()>) {
        if !matches!(self.claim_fence(), Ok(true)) {
            return;
        }
        let worker = self.clone();
        if let Err(error) = spawn(Box::new(move || {
            let _ = worker.fence_claimed(|| worker.disconnect_gates());
        })) {
            self.settle_fence(&Err(error));
        }
    }
    /// Record cancellation and fence channels; success does not claim job teardown.
    pub fn cancel(&self) -> io::Result<()> {
        let state_error = match self.shared.lock() {
            Ok(state) if state.phase == Phase::Completed => {
                return Err(io::Error::new(
                    io::ErrorKind::AlreadyExists,
                    "run completed",
                ))
            }
            Ok(mut state) => {
                state.phase = Phase::Cancelled;
                None
            }
            Err(_) => Some(io::Error::other("run state poisoned")),
        };
        owned_process::schedule_owned_cleanup(self.helper.clone(), self.custody.clone());
        let fenced = if self.claim_fence()? {
            self.fence_claimed(|| self.disconnect_gates())
        } else {
            Ok(())
        };
        match state_error {
            Some(error) => Err(error),
            None => fenced,
        }
    }
}

pub struct Controller {
    cancel: CancelHandle,
    start: Mutex<Option<mpsc::SyncSender<()>>>,
    started: Option<mpsc::Receiver<io::Result<u32>>>,
    child_pid: Option<u32>,
    helper_pid: u32,
    stdin_mode: StdinMode,
    output: Arc<AtomicBool>,
}
impl Controller {
    /// The private root is node state; `cwd` is an already-open directory.
    /// The platform cannot make CreateProcessW consume a cwd handle; the helper
    /// resolves the pinned handle to a path and this is not scope authority.
    pub fn spawn(
        binary: &Path,
        request: &Request,
        cwd: &std::fs::File,
        root: &Path,
    ) -> io::Result<Self> {
        if binary != std::env::current_exe()?
            || !Path::new(&request.program).is_absolute()
            || !cwd.metadata()?.is_dir()
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid run launch",
            ));
        }
        if request.args.len() > 4096
            || request.env.len() > 4096
            || request.env.keys().any(|k| {
                k.is_empty()
                    || k.contains(['=', '\0'])
                    || matches!(
                        k.to_ascii_uppercase().as_str(),
                        "POOLHOUSE_BROKER_PIPE"
                            | "POOLHOUSE_BROKER_SERVER_PID"
                            | "POOLHOUSE_BROKER_SERVER_CREATED"
                    )
            })
            || request.env.values().any(|v| v.contains('\0'))
        {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid run launch metadata",
            ));
        }
        let mut estimate = 256usize.saturating_add(request.program.len().saturating_mul(6));
        if request.program.contains('\0') {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid program",
            ));
        }
        for arg in &request.args {
            if arg.contains('\0') {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidInput,
                    "invalid argument",
                ));
            }
            estimate = estimate
                .saturating_add(arg.len().saturating_mul(6))
                .saturating_add(3);
        }
        for (key, value) in &request.env {
            estimate = estimate
                .saturating_add(key.len().saturating_add(value.len()).saturating_mul(6))
                .saturating_add(8);
        }
        if estimate > MAX_FRAME {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "run launch too large",
            ));
        }
        let payload = serde_json::to_vec(request)?;
        if payload.len() > MAX_FRAME {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "run launch too large",
            ));
        }
        let request: Request = serde_json::from_slice(&payload)?;
        let cwd = cwd.try_clone()?;
        let endpoints: Vec<ChildEndpoint> = (0..4)
            .map(|_| ChildEndpoint::create(root))
            .collect::<io::Result<_>>()?;
        let (pid, created) = endpoints[0].server_identity()?;
        let mut arguments: Vec<std::ffi::OsString> = vec![
            "__owned_windows_run_helper".into(),
            pid.to_string().into(),
            created.to_string().into(),
            root.as_os_str().to_owned(),
        ];
        arguments.extend(
            endpoints
                .iter()
                .map(|e| e.state_path().as_os_str().to_owned()),
        );
        #[cfg(not(test))]
        let mut launch = Launch::new(binary).cwd(root).args(arguments);
        #[cfg(test)]
        let mut launch = {
            let serialized = serde_json::to_string(&arguments)?;
            let mut launch = Launch::new(binary).cwd(root).args([
                "--exact",
                "windows_run_supervisor::tests::helper",
                "--nocapture",
            ]);
            launch.env.push((
                "POOLHOUSE_TEST_WINDOWS_RUN_ARGS".into(),
                Some(serialized.into()),
            ));
            launch
        };
        launch.no_stdio = true;
        launch.windows_flags = windows_sys::Win32::System::Threading::DETACHED_PROCESS;
        let helper = Arc::new(Mutex::new(OwnedProcess::spawn(launch)?));
        let helper_pid = helper
            .lock()
            .map_err(|_| io::Error::other("run process poisoned"))?
            .id();
        let custody = helper
            .lock()
            .map_err(|_| io::Error::other("run process poisoned"))?
            .transfer_custody();
        // Establish cleanup ownership before any fallible thread creation.
        let pending = match PendingFileTransfer::begin(helper.clone(), &cwd, 0x0012_0080) {
            Ok(pending) => pending,
            Err(error) => {
                owned_process::schedule_owned_cleanup(helper.clone(), custody.clone());
                return Err(error);
            }
        };
        let shared = Arc::new(Mutex::new(Shared {
            phase: Phase::Pending,
            channels: None,
        }));
        let gates = Arc::new((0..4).map(|_| ChannelGate::default()).collect::<Vec<_>>());
        let cancel = CancelHandle {
            shared: shared.clone(),
            helper: helper.clone(),
            custody,
            gates: gates.clone(),
            fence: Arc::new(Mutex::new(FenceStatus::Idle)),
        };
        let (start_tx, start_rx) = mpsc::sync_channel(1);
        let (started_tx, started_rx) = mpsc::sync_channel(1);
        let bootstrap_cancel = cancel.clone();
        std::thread::Builder::new()
            .name("windows-run-bootstrap".into())
            .spawn(move || {
                let result = (|| -> io::Result<u32> {
                    let deadline = Instant::now() + Duration::from_secs(10);
                    let mut streams = Vec::new();
                    for (endpoint, gate) in endpoints.iter().zip(gates.iter()) {
                        streams.push(endpoint.accept(&helper, gate, deadline)?);
                    }
                    let mut control = streams.remove(0);
                    let events = streams.remove(0);
                    let broker = streams.remove(0);
                    let input = streams.remove(0);
                    control.set_read_timeout(Some(Duration::from_secs(10)))?;
                    control.set_write_timeout(Some(Duration::from_secs(10)))?;
                    let mut nonce = [0u8; 32];
                    getrandom::fill(&mut nonce).map_err(|e| io::Error::other(e.to_string()))?;
                    // Directory rights: READ_CONTROL | SYNCHRONIZE | FILE_READ_ATTRIBUTES.
                    let bootstrap = serde_json::to_vec(&Bootstrap {
                        request,
                        cwd_handle: pending.remote_handle(),
                        nonce,
                    })?;
                    frame_write(&mut control, &bootstrap)?;
                    if frame_read(&mut control)?.as_slice() != nonce {
                        return Err(io::Error::new(
                            io::ErrorKind::PermissionDenied,
                            "run helper transfer acknowledgement mismatch",
                        ));
                    }
                    // The pipe is process-checked, but cross-process handle duplication is unproven.
                    unsafe {
                        pending.acknowledge_unverified()?;
                    }
                    {
                        let mut state = shared
                            .lock()
                            .map_err(|_| io::Error::other("run state poisoned"))?;
                        if state.phase == Phase::Cancelled {
                            return Err(io::Error::new(
                                io::ErrorKind::Interrupted,
                                "run cancelled",
                            ));
                        }
                        state.channels = Some(Channels {
                            events: Some(events),
                            broker: Some(broker),
                            input: Some(input),
                        });
                    }
                    start_rx
                        .recv()
                        .map_err(|_| io::Error::other("run start abandoned"))?;
                    {
                        let state = shared
                            .lock()
                            .map_err(|_| io::Error::other("run state poisoned"))?;
                        if state.phase != Phase::Started {
                            return Err(io::Error::new(
                                io::ErrorKind::Interrupted,
                                "run cancelled",
                            ));
                        }
                    }
                    control.write_all(b"S")?;
                    let mut value = [0u8; 4];
                    control.read_exact(&mut value)?;
                    let pid = u32::from_be_bytes(value);
                    if pid == 0 {
                        return Err(io::Error::other("invalid run child receipt"));
                    }
                    Ok(pid)
                })();
                if result.is_err() {
                    let _ = bootstrap_cancel.cancel();
                }
                let _ = started_tx.send(result);
            })?;
        Ok(Self {
            cancel,
            start: Mutex::new(Some(start_tx)),
            started: Some(started_rx),
            child_pid: None,
            helper_pid,
            stdin_mode: request_stdin(&payload)?,
            output: Arc::new(AtomicBool::new(false)),
        })
    }
    pub fn start(&self) -> io::Result<()> {
        {
            let mut state = self
                .cancel
                .shared
                .lock()
                .map_err(|_| io::Error::other("run state poisoned"))?;
            if state.phase != Phase::Pending {
                return Err(io::Error::new(
                    io::ErrorKind::Interrupted,
                    "run is not pending",
                ));
            }
            state.phase = Phase::Started;
        }
        self.start
            .lock()
            .map_err(|_| io::Error::other("run startup lock poisoned"))?
            .take()
            .ok_or_else(|| io::Error::other("run already started"))?
            .send(())
            .map_err(|_| io::Error::other("run startup failed"))
    }
    pub fn wait_started(&mut self) -> io::Result<u32> {
        if self
            .cancel
            .shared
            .lock()
            .map_err(|_| io::Error::other("run state poisoned"))?
            .phase
            == Phase::Cancelled
        {
            return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled"));
        }
        if let Some(pid) = self.child_pid {
            return Ok(pid);
        }
        let pid = self
            .started
            .take()
            .ok_or_else(|| io::Error::other("run already waited"))?
            .recv_timeout(Duration::from_secs(10))
            .map_err(|error| match error {
                mpsc::RecvTimeoutError::Timeout => {
                    let cancel = self.cancel.clone();
                    std::thread::spawn(move || {
                        let _ = cancel.cancel();
                    });
                    io::Error::new(io::ErrorKind::TimedOut, "run startup unconfirmed")
                }
                mpsc::RecvTimeoutError::Disconnected => io::Error::other("run bootstrap ended"),
            })??;
        if self
            .cancel
            .shared
            .lock()
            .map_err(|_| io::Error::other("run state poisoned"))?
            .phase
            == Phase::Cancelled
        {
            return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled"));
        }
        self.child_pid = Some(pid);
        Ok(pid)
    }
    pub fn helper_pid(&self) -> u32 {
        self.helper_pid
    }
    pub fn cancel_handle(&self) -> io::Result<CancelHandle> {
        Ok(self.cancel.clone())
    }
    pub fn cancel(&self) -> io::Result<()> {
        self.cancel.cancel()
    }
    fn take(
        &self,
        select: impl FnOnce(&mut Channels) -> &mut Option<Stream>,
    ) -> io::Result<Stream> {
        let mut state = self
            .cancel
            .shared
            .lock()
            .map_err(|_| io::Error::other("run state poisoned"))?;
        if state.phase != Phase::Started || self.child_pid.is_none() {
            return Err(io::Error::other("run not active"));
        }
        select(
            state
                .channels
                .as_mut()
                .ok_or_else(|| io::Error::other("run channels not ready"))?,
        )
        .take()
        .ok_or_else(|| io::Error::other("run channel already taken"))
    }
    pub fn channel(&self) -> io::Result<Stream> {
        self.take(|c| &mut c.broker)
    }
    pub fn stdin(&self) -> io::Result<InputWriter> {
        if self.stdin_mode != StdinMode::Stream {
            return Err(io::Error::other("run stdin closed"));
        }
        Ok(InputWriter {
            stream: self.take(|c| &mut c.input)?,
            finished: false,
        })
    }
    pub fn events(&self) -> io::Result<OutputReader> {
        Ok(OutputReader {
            stream: self.take(|c| &mut c.events)?,
            receipt: self.output.clone(),
        })
    }
    pub fn wait(&mut self) -> io::Result<()> {
        if self
            .cancel
            .shared
            .lock()
            .map_err(|_| io::Error::other("run state poisoned"))?
            .phase
            == Phase::Completed
        {
            return Ok(());
        }
        let until = Instant::now() + Duration::from_secs(5);
        loop {
            if let Ok(mut helper) = self.cancel.helper.try_lock() {
                if let Some(status) = helper.try_wait()? {
                    let output_ok = status.success() && self.output.load(Ordering::Acquire);
                    drop(helper);
                    let owned = self.cancel.helper.clone();
                    let (tx, rx) = mpsc::sync_channel(1);
                    std::thread::spawn(move || {
                        let result = owned
                            .lock()
                            .map_err(|_| io::Error::other("run process poisoned"))
                            .and_then(|mut helper| helper.cancel());
                        let _ = tx.send(result);
                    });
                    let remaining = until.saturating_duration_since(Instant::now());
                    rx.recv_timeout(remaining).map_err(|_| {
                        io::Error::new(io::ErrorKind::TimedOut, "run cleanup unconfirmed")
                    })??;
                    if !output_ok {
                        return Err(io::Error::other("run output or cleanup unconfirmed"));
                    }
                    let mut state = self
                        .cancel
                        .shared
                        .lock()
                        .map_err(|_| io::Error::other("run state poisoned"))?;
                    return match state.phase {
                        Phase::Started => {
                            state.phase = Phase::Completed;
                            Ok(())
                        }
                        Phase::Completed => Ok(()),
                        _ => Err(io::Error::other("run cancelled or unconfirmed")),
                    };
                }
            }
            if Instant::now() >= until {
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "run helper completion unconfirmed",
                ));
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}
impl Drop for Controller {
    fn drop(&mut self) {
        let needs_cleanup = match self.cancel.shared.lock() {
            Ok(mut state) if state.phase != Phase::Completed => {
                state.phase = Phase::Cancelled;
                true
            }
            Ok(_) => false,
            Err(_) => true,
        };
        if !needs_cleanup {
            return;
        }
        owned_process::schedule_owned_cleanup(
            self.cancel.helper.clone(),
            self.cancel.custody.clone(),
        );
        self.cancel.schedule_fence();
    }
}
fn request_stdin(bytes: &[u8]) -> io::Result<StdinMode> {
    Ok(serde_json::from_slice::<Request>(bytes)?.stdin)
}
pub struct InputWriter {
    stream: Stream,
    finished: bool,
}
impl InputWriter {
    pub fn set_write_timeout(&self, timeout: Option<Duration>) -> io::Result<()> {
        self.stream.set_write_timeout(timeout)
    }
    pub fn finish(mut self) -> io::Result<()> {
        frame_write(&mut self.stream, &[])?;
        self.finished = true;
        Ok(())
    }
}
impl Write for InputWriter {
    fn write(&mut self, bytes: &[u8]) -> io::Result<usize> {
        if self.finished {
            return Err(io::Error::new(io::ErrorKind::BrokenPipe, "stdin finished"));
        }
        let n = bytes.len().min(MAX_FRAME);
        if n != 0 {
            frame_write(&mut self.stream, &bytes[..n])?;
        }
        Ok(n)
    }
    fn flush(&mut self) -> io::Result<()> {
        self.stream.flush()
    }
}
pub enum OutputEvent {
    Stdout(Vec<u8>),
    Stderr(Vec<u8>),
    DirectChildComplete {
        output_complete: bool,
        status: Option<i32>,
    },
}
pub struct OutputReader {
    stream: Stream,
    receipt: Arc<AtomicBool>,
}
impl OutputReader {
    pub fn set_read_timeout(&self, timeout: Option<Duration>) -> io::Result<()> {
        self.stream.set_read_timeout(timeout)
    }
    pub fn next(&mut self) -> io::Result<OutputEvent> {
        let mut kind = [0];
        self.stream.read_exact(&mut kind)?;
        let bytes = frame_read(&mut self.stream)?;
        match kind[0] {
            1 => Ok(OutputEvent::Stdout(bytes)),
            2 => Ok(OutputEvent::Stderr(bytes)),
            3 if bytes.len() == 5 => {
                let n = i32::from_be_bytes(bytes[1..].try_into().unwrap());
                self.receipt
                    .store(bytes[0] == 1 && n == 0, Ordering::Release);
                Ok(OutputEvent::DirectChildComplete {
                    output_complete: bytes[0] == 1,
                    status: Some(n),
                })
            }
            _ => Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "invalid run output",
            )),
        }
    }
}

fn relay(source: &mut Stream, sink: &mut Stream, alive: &AtomicBool) {
    let mut buffer = [0u8; 8192];
    while alive.load(Ordering::Acquire) {
        match source.read(&mut buffer) {
            Ok(0) => break,
            Ok(n) => {
                if sink.write_all(&buffer[..n]).is_err() {
                    break;
                }
            }
            Err(error) if error.kind() == io::ErrorKind::TimedOut => continue,
            Err(_) => break,
        }
    }
    alive.store(false, Ordering::Release);
}

/// Dedicated helper entry point. The process is disposable and owns no other runs.
pub fn helper_main(args: &[std::ffi::OsString]) -> io::Result<()> {
    use std::os::windows::io::{AsRawHandle, FromRawHandle};
    use windows_sys::Win32::Storage::FileSystem::GetFinalPathNameByHandleW;
    if args.len() != 7 {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "invalid helper arguments",
        ));
    }
    let number = |index: usize| {
        args[index]
            .to_string_lossy()
            .parse::<u64>()
            .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid helper identity"))
    };
    let parent_pid = u32::try_from(number(0)?)
        .map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "invalid helper parent"))?;
    let parent_created = number(1)?;
    let root = std::path::PathBuf::from(&args[2]);
    let mut streams = Vec::new();
    let mut parents = Vec::new();
    for state in &args[3..] {
        let (stream, parent) =
            windows_run_channels::connect_parent(Path::new(state), parent_pid, parent_created)?;
        streams.push(stream);
        parents.push(parent);
    }
    let mut control = streams.remove(0);
    let mut events = streams.remove(0);
    let broker = streams.remove(0);
    let input = streams.remove(0);
    control.set_read_timeout(Some(Duration::from_secs(10)))?;
    let bootstrap: Bootstrap = serde_json::from_slice(&frame_read(&mut control)?)?;
    // Do not take ownership of a numeric handle supplied by a peer: duplicate
    // it first so malformed input cannot close another handle in this helper.
    // The original transferred handle remains open until this helper exits;
    // closing its numeric value here could target a reused unrelated handle.
    use windows_sys::Win32::Foundation::{DuplicateHandle, DUPLICATE_SAME_ACCESS, HANDLE};
    use windows_sys::Win32::Storage::FileSystem::{GetFileType, FILE_TYPE_DISK};
    use windows_sys::Win32::System::Threading::GetCurrentProcess;
    let raw = bootstrap.cwd_handle as HANDLE;
    if raw.is_null() || unsafe { GetFileType(raw) } != FILE_TYPE_DISK {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid run cwd handle",
        ));
    }
    let mut copied = std::ptr::null_mut();
    // SAFETY: DuplicateHandle verifies the supplied source handle; output is a
    // distinct, non-inheritable handle owned by this helper.
    if unsafe {
        DuplicateHandle(
            GetCurrentProcess(),
            raw,
            GetCurrentProcess(),
            &mut copied,
            0,
            0,
            DUPLICATE_SAME_ACCESS,
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: copied is the new owned handle returned by DuplicateHandle.
    let cwd = unsafe { std::fs::File::from_raw_handle(copied) };
    if !cwd.metadata()?.is_dir() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "run cwd is not a directory",
        ));
    }
    frame_write(&mut control, &bootstrap.nonce)?;
    control.set_read_timeout(None)?;
    let mut start = [0];
    control.read_exact(&mut start)?;
    if start != *b"S" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid run authorization",
        ));
    }
    control.set_read_timeout(None)?;
    // Windows process creation takes a path, even though cwd custody is retained.
    // A same-account pathname substitution during CreateProcessW is not excluded.
    let mut wide = vec![0u16; 32768];
    // SAFETY: cwd and the output buffer are valid for this call.
    let n = unsafe {
        GetFinalPathNameByHandleW(cwd.as_raw_handle(), wide.as_mut_ptr(), wide.len() as u32, 0)
    } as usize;
    if n == 0 || n >= wide.len() {
        return Err(io::Error::last_os_error());
    }
    wide.truncate(n);
    use std::os::windows::ffi::OsStringExt;
    let path = std::path::PathBuf::from(std::ffi::OsString::from_wide(&wide));
    let child_endpoint = ChildEndpoint::create(&root)?;
    let (server_pid, server_created) = child_endpoint.server_identity()?;
    let mut launch = Launch::new(&bootstrap.request.program)
        .cwd(path)
        .args(&bootstrap.request.args);
    for (key, value) in &bootstrap.request.env {
        launch.env.push((key.into(), Some(value.into())));
    }
    launch.env.push((
        "POOLHOUSE_BROKER_PIPE".into(),
        Some(child_endpoint.pipe_name().into_os_string()),
    ));
    launch.env.push((
        "POOLHOUSE_BROKER_SERVER_PID".into(),
        Some(server_pid.to_string().into()),
    ));
    launch.env.push((
        "POOLHOUSE_BROKER_SERVER_CREATED".into(),
        Some(server_created.to_string().into()),
    ));
    let mut run = OwnedProcess::spawn(launch)?;
    let pid = run.id();
    let child_in = run
        .take_stdin()
        .ok_or_else(|| io::Error::other("run stdin unavailable"))?;
    let child_out = run
        .take_stdout()
        .ok_or_else(|| io::Error::other("run stdout unavailable"))?;
    let child_err = run
        .take_stderr()
        .ok_or_else(|| io::Error::other("run stderr unavailable"))?;
    let run = Arc::new(Mutex::new(run));
    control.write_all(&pid.to_be_bytes())?;
    let cancelled = Arc::new(AtomicBool::new(false));
    let flag = cancelled.clone();
    std::thread::spawn(move || {
        let mut byte = [0];
        let _ = control.read(&mut byte);
        flag.store(true, Ordering::Release);
    });
    let (input_tx, input_rx) = mpsc::sync_channel(1);
    if bootstrap.request.stdin == StdinMode::Closed {
        drop(child_in);
        let _ = input_tx.send(true);
    } else {
        std::thread::spawn(move || {
            let mut source = input;
            let mut sink = child_in;
            let outcome = loop {
                match frame_read(&mut source) {
                    Ok(bytes) if bytes.is_empty() => break true,
                    Ok(bytes) => {
                        if sink.write_all(&bytes).is_err() {
                            break false;
                        }
                    }
                    Err(_) => break false,
                }
            };
            drop(sink);
            let _ = input_tx.send(outcome);
        });
    }
    let (output_tx, output_rx) = mpsc::sync_channel::<(u8, Vec<u8>)>(32);
    let (flushed_tx, flushed_rx) = mpsc::sync_channel(1);
    std::thread::spawn(move || {
        let mut ended = [false; 2];
        let mut result: Option<Vec<u8>> = None;
        let mut clean = true;
        loop {
            let Ok((kind, bytes)) = output_rx.recv() else {
                break;
            };
            match kind {
                1 | 2 => {
                    if events
                        .write_all(&[kind])
                        .and_then(|_| frame_write(&mut events, &bytes))
                        .is_err()
                    {
                        break;
                    }
                }
                3 | 4 => ended[(kind - 3) as usize] = true,
                5 => result = Some(bytes),
                6 => clean = false,
                _ => break,
            }
            if ended.iter().all(|v| *v) && result.is_some() {
                let mut receipt = result.take().unwrap();
                if !clean {
                    receipt[0] = 0;
                }
                let ok = events
                    .write_all(&[3])
                    .and_then(|_| frame_write(&mut events, &receipt))
                    .is_ok();
                let _ = flushed_tx.send(ok);
                return;
            }
        }
        let _ = flushed_tx.send(false);
    });
    for (kind, mut source) in [(1u8, child_out), (2u8, child_err)] {
        let tx = output_tx.clone();
        std::thread::spawn(move || {
            let mut bytes = [0u8; 8192];
            loop {
                match source.read(&mut bytes) {
                    Ok(0) => break,
                    Ok(n) => {
                        if tx.send((kind, bytes[..n].to_vec())).is_err() {
                            return;
                        }
                    }
                    Err(_) => {
                        let _ = tx.send((6, vec![]));
                        break;
                    }
                }
            }
            let _ = tx.send((kind + 2, vec![]));
        });
    }
    let broker_gate = Arc::new(ChannelGate::default());
    let channel_gate = broker_gate.clone();
    let broker_run = run.clone();
    let broker_cancelled = cancelled.clone();
    std::thread::spawn(move || {
        let endpoint = child_endpoint;
        if let Ok(mut child) = endpoint.accept(
            &broker_run,
            &channel_gate,
            Instant::now() + Duration::from_secs(10),
        ) {
            let Ok(mut outbound) = child.try_clone() else {
                return;
            };
            let Ok(mut parent_in) = broker.try_clone() else {
                return;
            };
            let mut parent_out = broker;
            // A stalled receiver cannot retain the reverse relay indefinitely.
            let _ = parent_out.set_write_timeout(Some(Duration::from_secs(2)));
            let _ = outbound.set_write_timeout(Some(Duration::from_secs(2)));
            // Bounded polling lets either EOF stop both directions and release
            // every duplicate; otherwise the broker could retain a queued lease
            // after the child has disconnected.
            let _ = parent_in.set_read_timeout(Some(Duration::from_millis(100)));
            let _ = child.set_read_timeout(Some(Duration::from_millis(100)));
            let alive = Arc::new(AtomicBool::new(true));
            let reverse_alive = alive.clone();
            let reverse = std::thread::spawn(move || {
                relay(&mut parent_in, &mut outbound, &reverse_alive);
            });
            relay(&mut child, &mut parent_out, &alive);
            alive.store(false, Ordering::Release);
            let _ = reverse.join();
        }
        if broker_cancelled.load(Ordering::Acquire) {
            let _ = channel_gate.cancel();
        }
    });
    let status = loop {
        if cancelled.load(Ordering::Acquire) {
            break run
                .lock()
                .map_err(|_| io::Error::other("run process poisoned"))?
                .cancel();
        }
        if let Some(status) = run
            .lock()
            .map_err(|_| io::Error::other("run process poisoned"))?
            .try_wait()?
        {
            break Ok(status);
        }
        std::thread::sleep(Duration::from_millis(20));
    }?;
    // Stop all child job members even when the direct child already exited.
    run.lock()
        .map_err(|_| io::Error::other("run process poisoned"))?
        .cancel()?;
    let input_ok = input_rx
        .recv_timeout(Duration::from_secs(2))
        .unwrap_or(false);
    let _ = broker_gate.cancel();
    let status_code = status.code().unwrap_or(-1);
    let mut receipt = vec![u8::from(!cancelled.load(Ordering::Acquire) && input_ok)];
    receipt.extend_from_slice(&status_code.to_be_bytes());
    let output_deadline = Instant::now() + Duration::from_secs(2);
    let mut event = (5, receipt);
    loop {
        match output_tx.try_send(event) {
            Ok(()) => break,
            Err(mpsc::TrySendError::Disconnected(_)) => {
                return Err(io::Error::other("run output disconnected"))
            }
            Err(mpsc::TrySendError::Full(value)) => event = value,
        }
        if cancelled.load(Ordering::Acquire) || Instant::now() >= output_deadline {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "run output incomplete",
            ));
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    if !flushed_rx
        .recv_timeout(Duration::from_secs(2))
        .unwrap_or(false)
    {
        return Err(io::Error::other("run output incomplete"));
    }
    drop(parents);
    drop(cwd);
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::windows::fs::OpenOptionsExt;
    use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_BACKUP_SEMANTICS;
    fn root() -> (tempfile::TempDir, std::fs::File) {
        let temp = tempfile::tempdir().unwrap();
        crate::sys::private_dir(temp.path()).unwrap();
        let directory = std::fs::OpenOptions::new()
            .read(true)
            .custom_flags(FILE_FLAG_BACKUP_SEMANTICS)
            .open(temp.path())
            .unwrap();
        (temp, directory)
    }
    fn shell() -> String {
        std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap())
            .join("System32")
            .join("cmd.exe")
            .to_string_lossy()
            .into_owned()
    }
    #[test]
    fn helper() {
        let Some(args) = std::env::var_os("POOLHOUSE_TEST_WINDOWS_RUN_ARGS") else {
            return;
        };
        let args: Vec<std::ffi::OsString> = serde_json::from_str(&args.to_string_lossy()).unwrap();
        helper_main(&args[1..]).unwrap();
    }
    #[test]
    fn broker_child() {
        if std::env::var_os("POOLHOUSE_TEST_BROKER_CHILD").is_none() {
            return;
        }
        assert_eq!(
            std::env::var("POOLHOUSE_BROKER_GENERATION").unwrap(),
            "plumbing"
        );
        assert_eq!(
            std::env::var("POOLHOUSE_BROKER_REQUEST_LIMIT").unwrap(),
            "1"
        );
        let name = std::env::var_os("POOLHOUSE_BROKER_PIPE").unwrap();
        let mut pipe = std::fs::OpenOptions::new()
            .read(true)
            .write(true)
            .open(name)
            .unwrap();
        pipe.write_all(b"plumbing").unwrap();
        let mut ack = [0; 2];
        pipe.read_exact(&mut ack).unwrap();
        assert_eq!(&ack, b"ok");
    }
    #[test]
    fn routes_child_broker_bytes_over_the_separate_channel() {
        let (temp, cwd) = root();
        let request = Request {
            program: std::env::current_exe()
                .unwrap()
                .to_string_lossy()
                .into_owned(),
            args: vec![
                "--exact".into(),
                "windows_run_supervisor::tests::broker_child".into(),
                "--nocapture".into(),
            ],
            env: BTreeMap::from([
                ("POOLHOUSE_TEST_BROKER_CHILD".into(), "1".into()),
                ("POOLHOUSE_BROKER_GENERATION".into(), "plumbing".into()),
                ("POOLHOUSE_BROKER_REQUEST_LIMIT".into(), "1".into()),
            ]),
            stdin: StdinMode::Closed,
        };
        let mut controller = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .unwrap();
        controller.start().unwrap();
        controller.wait_started().unwrap();
        let mut channel = controller.channel().unwrap();
        channel
            .set_read_timeout(Some(Duration::from_secs(5)))
            .unwrap();
        let mut message = [0; 8];
        channel.read_exact(&mut message).unwrap();
        assert_eq!(&message, b"plumbing");
        channel.write_all(b"ok").unwrap();
        let mut output = controller.events().unwrap();
        loop {
            if let OutputEvent::DirectChildComplete {
                output_complete,
                status,
            } = output.next().unwrap()
            {
                assert!(output_complete);
                assert_eq!(status, Some(0));
                break;
            }
        }
        controller.wait().unwrap();
    }
    #[test]
    fn oversize_launch_is_rejected_before_creating_a_helper() {
        let (temp, cwd) = root();
        let request = Request {
            program: shell(),
            args: vec!["x".repeat(MAX_FRAME)],
            env: BTreeMap::new(),
            stdin: StdinMode::Closed,
        };
        let error = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .err()
        .unwrap();
        assert_eq!(error.kind(), io::ErrorKind::InvalidInput);
    }
    #[test]
    fn nonzero_child_exit_cannot_be_accepted_as_success() {
        let (temp, cwd) = root();
        let request = Request {
            program: shell(),
            args: vec!["/c".into(), "exit 7".into()],
            env: BTreeMap::new(),
            stdin: StdinMode::Closed,
        };
        let mut controller = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .unwrap();
        controller.start().unwrap();
        controller.wait_started().unwrap();
        let mut output = controller.events().unwrap();
        loop {
            if let OutputEvent::DirectChildComplete {
                output_complete,
                status,
            } = output.next().unwrap()
            {
                assert!(output_complete);
                assert_eq!(status, Some(7));
                break;
            }
        }
        assert!(controller.wait().is_err());
    }
    #[test]
    fn input_stream_is_framed_and_explicitly_finished() {
        let (temp, cwd) = root();
        let request = Request {
            program: shell(),
            args: vec![
                "/v:on".into(),
                "/c".into(),
                "set /p line= & echo !line!".into(),
            ],
            env: BTreeMap::new(),
            stdin: StdinMode::Stream,
        };
        let mut controller = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .unwrap();
        controller.start().unwrap();
        controller.wait_started().unwrap();
        let mut stdin = controller.stdin().unwrap();
        stdin.write_all(b"hello\r\n").unwrap();
        stdin.finish().unwrap();
        let mut output = controller.events().unwrap();
        let mut bytes = Vec::new();
        loop {
            match output.next().unwrap() {
                OutputEvent::Stdout(value) => bytes.extend(value),
                OutputEvent::Stderr(_) => (),
                OutputEvent::DirectChildComplete {
                    output_complete,
                    status,
                } => {
                    assert!(output_complete);
                    assert_eq!(status, Some(0));
                    break;
                }
            }
        }
        assert!(bytes.windows(b"hello".len()).any(|x| x == b"hello"));
        controller.wait().unwrap();
    }
    #[test]
    fn streams_output_and_observes_the_direct_child() {
        let (temp, cwd) = root();
        let request = Request {
            program: shell(),
            args: vec!["/c".into(), "echo node-owned".into()],
            env: BTreeMap::new(),
            stdin: StdinMode::Closed,
        };
        let mut controller = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .unwrap();
        controller.start().unwrap();
        controller.wait_started().unwrap();
        let mut output = controller.events().unwrap();
        let mut bytes = Vec::new();
        loop {
            match output.next().unwrap() {
                OutputEvent::Stdout(value) => bytes.extend(value),
                OutputEvent::Stderr(_) => (),
                OutputEvent::DirectChildComplete {
                    output_complete,
                    status,
                } => {
                    assert!(output_complete);
                    assert_eq!(status, Some(0));
                    break;
                }
            }
        }
        assert!(bytes
            .windows(b"node-owned".len())
            .any(|x| x == b"node-owned"));
        controller.wait().unwrap();
    }
    #[test]
    fn poisoned_run_state_still_fences_and_requests_job_cleanup() {
        let (temp, cwd) = root();
        let request = Request {
            program: shell(),
            args: vec!["/c".into(), "exit 0".into()],
            env: BTreeMap::new(),
            stdin: StdinMode::Closed,
        };
        let controller = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .unwrap();
        let cancel = controller.cancel_handle().unwrap();
        let state = cancel.shared.clone();
        let _ = std::thread::spawn(move || {
            let _guard = state.lock().unwrap();
            panic!("injected state failure");
        })
        .join();
        assert!(cancel.cancel().is_err());
        let until = Instant::now() + Duration::from_secs(2);
        while cancel.fence_status() == FenceStatus::Running && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(cancel.fence_status(), FenceStatus::Complete);
        assert_ne!(
            cancel.custody.status().cleanup,
            owned_process::TransferCleanup::Idle
        );
    }
    #[test]
    fn failed_fence_worker_remains_visible_and_retryable() {
        let (temp, cwd) = root();
        let request = Request {
            program: shell(),
            args: vec!["/c".into(), "exit 0".into()],
            env: BTreeMap::new(),
            stdin: StdinMode::Closed,
        };
        let controller = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .unwrap();
        let cancel = controller.cancel_handle().unwrap();
        cancel.schedule_fence_with(|_| Err(io::Error::other("injected worker failure")));
        assert_eq!(
            cancel.fence_status(),
            FenceStatus::Failed("injected worker failure".into())
        );
        assert!(unresolved_fences()
            .lock()
            .unwrap()
            .iter()
            .any(|other| Arc::ptr_eq(&other.shared, &cancel.shared)));
        retry_unresolved_fences();
        let until = Instant::now() + Duration::from_secs(2);
        while cancel.fence_status() == FenceStatus::Running && Instant::now() < until {
            std::thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(cancel.fence_status(), FenceStatus::Complete);
        assert!(!unresolved_fences()
            .lock()
            .unwrap()
            .iter()
            .any(|other| Arc::ptr_eq(&other.shared, &cancel.shared)));
    }
    #[test]
    fn cancellation_before_start_denies_the_child() {
        let (temp, cwd) = root();
        let marker = temp.path().join("side-effect");
        let request = Request {
            program: shell(),
            args: vec!["/c".into(), format!("echo x > \"{}\"", marker.display())],
            env: BTreeMap::new(),
            stdin: StdinMode::Closed,
        };
        let controller = Controller::spawn(
            &std::env::current_exe().unwrap(),
            &request,
            &cwd,
            temp.path(),
        )
        .unwrap();
        controller.cancel().unwrap();
        assert!(controller.start().is_err());
        assert!(!marker.exists());
    }
}
