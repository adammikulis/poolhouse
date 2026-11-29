//! A separate sole-waiter process for a node-owned review run.

use std::io::{self, Read, Write};
use std::os::fd::{FromRawFd, OwnedFd};
use std::os::unix::net::UnixStream;
use std::os::unix::ffi::OsStrExt;
use std::net::Shutdown;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex, atomic::{AtomicBool, Ordering}};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use crate::owned_process::{self, Launch, OwnedProcess};

const MAX_CONTENT: usize = 1_048_576;
// Two byte arrays may each take four JSON bytes per input byte; the remainder holds launch metadata.
const MAX_FRAME: usize = MAX_CONTENT * 8 + 65_536;

#[derive(Serialize, Deserialize)]
struct Request { launch: Launch, input: Vec<u8> }

/// The completed review process and its bounded output.
#[derive(Serialize, Deserialize)]
pub struct ReviewResult { pub success: bool, pub code: Option<i32>, pub stdout: Vec<u8>, pub stderr: Vec<u8> }

#[derive(Serialize, Deserialize)]
enum Response { Done(ReviewResult), Failed(String) }

fn write_frame(stream: &mut impl Write, bytes: &[u8]) -> io::Result<()> {
    if bytes.len() > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidInput, "review frame is too large")); }
    stream.write_all(&(bytes.len() as u32).to_be_bytes())?;
    stream.write_all(bytes)
}

fn read_frame(stream: &mut impl Read) -> io::Result<Vec<u8>> {
    let mut length = [0; 4]; stream.read_exact(&mut length)?;
    let length = u32::from_be_bytes(length) as usize;
    if length > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidData, "review frame is too large")); }
    let mut bytes = vec![0; length]; stream.read_exact(&mut bytes)?; Ok(bytes)
}

/// A cancellation sender that does not wait for output to be read.
struct Control { stream: UnixStream, cancelled: bool, completed: bool }
#[derive(Clone)]
pub struct ReviewCancel(Arc<Mutex<Control>>);
impl ReviewCancel {
    pub fn cancel(&self) -> io::Result<()> {
        let mut state = self.0.lock().map_err(|_| io::Error::other("review control lock poisoned"))?;
        if state.completed { return Err(io::Error::new(io::ErrorKind::AlreadyExists, "review already completed")); }
        state.cancelled = true;
        state.stream.shutdown(Shutdown::Write)
    }
}

/// The node's retained helper and its private control channel.
pub struct ReviewHelper { helper: Option<Child>, reader: UnixStream, control: ReviewCancel, start: Option<std::sync::mpsc::SyncSender<()>>, taken: bool, finished: bool }
impl ReviewHelper {
    pub fn spawn(node_binary: impl AsRef<Path>, launch: Launch, input: &[u8]) -> io::Result<Self> {
        if !node_binary.as_ref().is_absolute() || input.len() > MAX_CONTENT {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid review helper launch"));
        }
        // Bound metadata before serialization, including allocation overhead from many entries.
        let mut size = launch.program.as_os_str().as_bytes().len();
        size = size.saturating_add(launch.cwd.as_ref().map_or(0, |v| v.as_os_str().as_bytes().len()));
        if launch.args.len().saturating_add(launch.env.len()) > 4096 { return Err(io::Error::new(io::ErrorKind::InvalidInput, "review launch is too large")); }
        for arg in &launch.args { size = size.saturating_add(arg.as_os_str().as_bytes().len()); }
        for (key, value) in &launch.env { size = size.saturating_add(key.as_os_str().as_bytes().len()).saturating_add(value.as_ref().map_or(0, |v| v.as_os_str().as_bytes().len())); }
        if size > 32_768 { return Err(io::Error::new(io::ErrorKind::InvalidInput, "review launch is too large")); }
        let request = serde_json::to_vec(&Request { launch, input: input.to_vec() })?;
        let (parent, child) = UnixStream::pair()?;
        parent.set_write_timeout(Some(Duration::from_secs(10)))?;
        let reader = parent.try_clone()?;
        let child_fd: OwnedFd = child.into();
        let mut command = Command::new(node_binary.as_ref());
        command.arg("__owned_review_helper").env_clear().stdin(Stdio::from(child_fd)).stdout(Stdio::null()).stderr(Stdio::null());
        let mut writer = parent.try_clone()?;
        let control = ReviewCancel(Arc::new(Mutex::new(Control { stream: parent, cancelled: false, completed: false })));
        let writer_control = control.clone();
        let (start, start_receiver) = std::sync::mpsc::sync_channel(1);
        let writer_thread = std::thread::Builder::new().name("review-helper-request".into()).spawn(move || {
            if write_frame(&mut writer, &request).is_err() { return; }
            if start_receiver.recv_timeout(Duration::from_secs(10)).is_err() { return; }
            let allowed = writer_control.0.lock().map(|state| !state.cancelled).unwrap_or(false);
            if allowed { let _ = writer.write_all(b"S"); }
        })?;
        let helper = match owned_process::spawn_node(&mut command) {
            Ok(helper) => helper,
            Err(error) => { let _ = control.cancel(); drop(start); drop(reader); drop(command); let _ = writer_thread.join(); return Err(error); }
        };
        Ok(Self { helper: Some(helper), reader, control, start: Some(start), taken: false, finished: false })
    }

    /// Authorize launch. A cancel recorded before this operation prevents launch.
    /// Once this returns, cancellation stops an authorized run; it does not imply
    /// that the helper has already executed the program.
    pub fn start(&mut self) -> io::Result<()> {
        let state = self.control.0.lock().map_err(|_| io::Error::other("review control lock poisoned"))?;
        if state.cancelled { return Err(io::Error::new(io::ErrorKind::Interrupted, "review cancelled")); }
        let start = self.start.take().ok_or_else(|| io::Error::new(io::ErrorKind::AlreadyExists, "review already started"))?;
        start.send(()).map_err(|_| io::Error::other("review helper startup failed"))
    }

    pub fn cancel_handle(&self) -> ReviewCancel { self.control.clone() }

    pub fn id(&self) -> Option<u32> { self.helper.as_ref().map(Child::id) }

    pub fn result(&mut self) -> io::Result<ReviewResult> {
        if self.taken { return Err(io::Error::new(io::ErrorKind::InvalidInput, "review result already read")); }
        self.taken = true;
        let bytes = read_frame(&mut self.reader)?;
        let status = self.helper.as_mut().ok_or_else(|| io::Error::other("review helper unavailable"))?.wait()?;
        self.finished = true;
        if !status.success() { return Err(io::Error::other("review helper failed")); }
        let mut state = self.control.0.lock().map_err(|_| io::Error::other("review control lock poisoned"))?;
        if state.cancelled { return Err(io::Error::new(io::ErrorKind::Interrupted, "review cancelled")); }
        state.completed = true;
        match serde_json::from_slice(&bytes)? {
            Response::Done(result) => Ok(result),
            Response::Failed(message) => Err(io::Error::other(message)),
        }
    }
}
impl Drop for ReviewHelper {
    fn drop(&mut self) {
        if !self.finished {
            let _ = self.control.cancel();
            if let Some(mut helper) = self.helper.take() {
                let _ = std::thread::Builder::new().name("review-helper-reap".into()).spawn(move || { let _ = helper.wait(); });
            }
        }
    }
}

fn capture(mut reader: Box<dyn Read + Send>, cancelled: Arc<AtomicBool>) -> std::thread::JoinHandle<io::Result<Vec<u8>>> {
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        reader.by_ref().take((MAX_CONTENT + 1) as u64).read_to_end(&mut bytes)?;
        if bytes.len() > MAX_CONTENT { cancelled.store(true, Ordering::Release); }
        Ok(bytes)
    })
}

fn run(request: Request, cancelled: Arc<AtomicBool>) -> io::Result<ReviewResult> {
    if request.input.len() > MAX_CONTENT { return Err(io::Error::new(io::ErrorKind::InvalidInput, "review request is too large")); }
    if cancelled.load(Ordering::Acquire) { return Err(io::Error::new(io::ErrorKind::Interrupted, "review cancelled before launch")); }
    let mut process = OwnedProcess::spawn(request.launch)?;
    let mut stdin = process.take_stdin().ok_or_else(|| io::Error::other("review stdin unavailable"))?;
    let stdout = process.take_stdout().ok_or_else(|| io::Error::other("review stdout unavailable"))?;
    let stderr = process.take_stderr().ok_or_else(|| io::Error::other("review stderr unavailable"))?;
    let input = std::thread::spawn(move || stdin.write_all(&request.input));
    let output = capture(stdout, cancelled.clone());
    let error = capture(stderr, cancelled.clone());
    while process.try_wait()?.is_none() && !cancelled.load(Ordering::Acquire) { std::thread::sleep(Duration::from_millis(20)); }
    let status = process.cancel()?;
    let drain_deadline = Instant::now() + Duration::from_secs(2);
    while !input.is_finished() || !output.is_finished() || !error.is_finished() {
        if cancelled.load(Ordering::Acquire) || Instant::now() >= drain_deadline {
            return Ok(ReviewResult { success: false, code: status.code(), stdout: Vec::new(), stderr: Vec::new() });
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    let sent = input.join().map_err(|_| io::Error::other("review input thread failed"))?;
    let stdout = output.join().map_err(|_| io::Error::other("review output thread failed"))??;
    let stderr = error.join().map_err(|_| io::Error::other("review error thread failed"))??;
    if cancelled.load(Ordering::Acquire) { return Ok(ReviewResult { success: false, code: status.code(), stdout: Vec::new(), stderr: Vec::new() }); }
    sent?;
    Ok(ReviewResult { success: status.success(), code: status.code(), stdout, stderr })
}

/// Run the helper on the private socket installed as stdin by the node.
pub fn helper_main() -> io::Result<()> {
    // This process is the sole waiter; inherited SIGCHLD ignore or SA_NOCLDWAIT
    // would otherwise allow the kernel to reap its owned child automatically.
    unsafe {
        let mut action: libc::sigaction = std::mem::zeroed();
        action.sa_sigaction = libc::SIG_DFL;
        libc::sigemptyset(&mut action.sa_mask);
        if libc::sigaction(libc::SIGCHLD, &action, std::ptr::null_mut()) != 0 { return Err(io::Error::last_os_error()); }
    }
    // SAFETY: this dedicated helper owns stdin, which is the private connected socket.
    let mut control = unsafe { UnixStream::from_raw_fd(0) };
    let mut result = control.try_clone()?;
    control.set_read_timeout(Some(Duration::from_secs(10)))?;
    let request: Request = serde_json::from_slice(&read_frame(&mut control)?)?;
    let mut start = [0];
    control.read_exact(&mut start)?;
    if start != *b"S" { return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid review start")); }
    control.set_read_timeout(None)?;
    let cancelled = Arc::new(AtomicBool::new(false));
    let signal = cancelled.clone();
    std::thread::spawn(move || {
        let mut byte = [0];
        let _ = control.read(&mut byte);
        signal.store(true, Ordering::Release);
    });
    let response = match run(request, cancelled) { Ok(done) => Response::Done(done), Err(error) => Response::Failed(error.to_string()) };
    write_frame(&mut result, &serde_json::to_vec(&response)?)
}
