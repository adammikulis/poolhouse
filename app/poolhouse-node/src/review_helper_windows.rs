//! Windows review helper. Process authority stays in the retained node job.
use crate::owned_process::{Launch, OwnedProcess};
use crate::windows_supervisor;
use serde::{Deserialize, Serialize};
use std::io::{self, Read, Write};
use std::path::Path;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    mpsc, Arc, Mutex,
};
use std::time::{Duration, Instant};

const MAX_CONTENT: usize = 1_048_576;
// JSON byte arrays use at most four bytes per element; remainder is launch metadata.
const MAX_FRAME: usize = MAX_CONTENT * 8 + 65_536;
#[derive(Serialize, Deserialize)]
struct Request {
    launch: Launch,
    input: Vec<u8>,
}
#[derive(Serialize, Deserialize)]
pub struct ReviewResult {
    pub success: bool,
    pub code: Option<i32>,
    pub stdout: Vec<u8>,
    pub stderr: Vec<u8>,
}
#[derive(Serialize, Deserialize)]
enum Response {
    Done(ReviewResult),
    Failed(String),
}
fn write_frame(w: &mut impl Write, data: &[u8]) -> io::Result<()> {
    if data.len() > MAX_FRAME {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "review frame too large",
        ));
    }
    w.write_all(&(data.len() as u32).to_be_bytes())?;
    w.write_all(data)
}
fn read_frame(r: &mut impl Read) -> io::Result<Vec<u8>> {
    let mut len = [0; 4];
    r.read_exact(&mut len)?;
    let len = u32::from_be_bytes(len) as usize;
    if len > MAX_FRAME {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "review frame too large",
        ));
    }
    let mut bytes = vec![0; len];
    r.read_exact(&mut bytes)?;
    Ok(bytes)
}
struct Control {
    process: Option<OwnedProcess>,
    cancelled: bool,
    completed: bool,
}
#[derive(Clone)]
pub struct ReviewCancel(Arc<Mutex<Control>>);
impl ReviewCancel {
    pub fn cancel(&self) -> io::Result<()> {
        let process = {
            let mut state = self
                .0
                .lock()
                .map_err(|_| io::Error::other("review state poisoned"))?;
            if state.completed {
                return Err(io::Error::new(
                    io::ErrorKind::AlreadyExists,
                    "review already completed",
                ));
            }
            state.cancelled = true;
            state.process.take()
        };
        if let Some(mut process) = process {
            // The job remains owned by this worker, whose wait cannot block callers.
            std::thread::spawn(move || {
                let _ = process.cancel();
            });
        }
        Ok(())
    }
}
pub struct ReviewHelper {
    control: ReviewCancel,
    reader: mpsc::Receiver<io::Result<(crate::sys::Stream, windows_supervisor::Rendezvous)>>,
    start: Option<mpsc::SyncSender<()>>,
    taken: bool,
}
impl ReviewHelper {
    pub fn spawn(
        node_binary: impl AsRef<Path>,
        launch: Launch,
        input: &[u8],
        root: &Path,
    ) -> io::Result<Self> {
        if node_binary.as_ref() != std::env::current_exe()? || input.len() > MAX_CONTENT {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid review helper launch",
            ));
        }
        if launch.args.len().saturating_add(launch.env.len()) > 4096 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "review launch too large",
            ));
        }
        let mut size =
            launch.program.len() + launch.cwd.as_ref().map_or(0, |v| v.as_os_str().len());
        for arg in &launch.args {
            size = size.saturating_add(arg.len());
        }
        for (key, value) in &launch.env {
            size = size
                .saturating_add(key.len())
                .saturating_add(value.as_ref().map_or(0, |v| v.len()));
        }
        if size > 32_768 {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "review launch too large",
            ));
        }
        let request = serde_json::to_vec(&Request {
            launch,
            input: input.to_vec(),
        })?;
        let root = root.to_path_buf();
        let binary = node_binary.as_ref().to_path_buf();
        let control = ReviewCancel(Arc::new(Mutex::new(Control {
            process: None,
            cancelled: false,
            completed: false,
        })));
        let worker_control = control.clone();
        let (start, start_rx) = mpsc::sync_channel(1);
        let (reader_tx, reader) = mpsc::sync_channel(1);
        std::thread::Builder::new()
            .name("review-helper-bootstrap".into())
            .spawn(move || {
                let supervisor = windows_supervisor::start(
                    &root,
                    |endpoint, pid, created| {
                        Launch::new(binary.as_os_str()).cwd(&root).args([
                            "__owned_review_helper".into(),
                            endpoint.as_os_str().to_owned(),
                            pid.to_string().into(),
                            created.to_string().into(),
                        ])
                    },
                    Duration::from_secs(10),
                );
                let supervisor = match supervisor {
                    Ok(supervisor) => supervisor,
                    Err(error) => {
                        let _ = reader_tx.send(Err(error));
                        return;
                    }
                };
                let (process, mut writer, reader, directory) = supervisor.into_parts();
                {
                    let Ok(mut state) = worker_control.0.lock() else {
                        return;
                    };
                    if state.cancelled {
                        drop(state);
                        drop(process);
                        return;
                    }
                    state.process = Some(process);
                }
                if reader_tx.send(Ok((reader, directory))).is_err() {
                    let _ = worker_control.cancel();
                    return;
                }
                if write_frame(&mut writer, &request).is_err() {
                    return;
                }
                if start_rx.recv_timeout(Duration::from_secs(10)).is_ok() {
                    let _ = writer.write_all(b"S");
                }
            })?;
        Ok(Self {
            control,
            reader,
            start: Some(start),
            taken: false,
        })
    }
    pub fn start(&mut self) -> io::Result<()> {
        let state = self
            .control
            .0
            .lock()
            .map_err(|_| io::Error::other("review state poisoned"))?;
        if state.cancelled {
            return Err(io::Error::new(
                io::ErrorKind::Interrupted,
                "review cancelled",
            ));
        }
        self.start
            .take()
            .ok_or_else(|| io::Error::new(io::ErrorKind::AlreadyExists, "review already started"))?
            .send(())
            .map_err(|_| io::Error::other("review startup failed"))
    }
    pub fn cancel_handle(&self) -> ReviewCancel {
        self.control.clone()
    }
    pub fn id(&self) -> Option<u32> {
        self.control
            .0
            .lock()
            .ok()
            .and_then(|s| s.process.as_ref().map(OwnedProcess::id))
    }
    pub fn result(&mut self) -> io::Result<ReviewResult> {
        if self.taken {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "review result already read",
            ));
        }
        self.taken = true;
        let (mut reader, _directory) = loop {
            match self.reader.recv_timeout(Duration::from_millis(20)) {
                Ok(value) => break value?,
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err(io::Error::other("review bootstrap stopped"))
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    if self
                        .control
                        .0
                        .lock()
                        .map_err(|_| io::Error::other("review state poisoned"))?
                        .cancelled
                    {
                        return Err(io::Error::new(
                            io::ErrorKind::Interrupted,
                            "review cancelled",
                        ));
                    }
                }
            }
        };
        let (frame_tx, frame_rx) = mpsc::sync_channel(1);
        std::thread::spawn(move || {
            let _keep_directory = _directory;
            let _ = frame_tx.send(read_frame(&mut reader));
        });
        let bytes = loop {
            match frame_rx.recv_timeout(Duration::from_millis(20)) {
                Ok(bytes) => break bytes,
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err(io::Error::other("review result reader stopped"))
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    if self
                        .control
                        .0
                        .lock()
                        .map_err(|_| io::Error::other("review state poisoned"))?
                        .cancelled
                    {
                        return Err(io::Error::new(
                            io::ErrorKind::Interrupted,
                            "review cancelled",
                        ));
                    }
                }
            }
        };
        loop {
            let mut state = self
                .control
                .0
                .lock()
                .map_err(|_| io::Error::other("review state poisoned"))?;
            if state.cancelled {
                return Err(io::Error::new(
                    io::ErrorKind::Interrupted,
                    "review cancelled",
                ));
            }
            if let Some(status) = state
                .process
                .as_mut()
                .ok_or_else(|| io::Error::other("review helper unavailable"))?
                .try_wait()?
            {
                if !status.success() {
                    return Err(io::Error::other("review helper failed"));
                }
                let response = serde_json::from_slice::<Response>(&bytes?)?;
                let mut process = state.process.take().unwrap();
                drop(state);
                let (tx, rx) = mpsc::sync_channel(1);
                std::thread::spawn(move || {
                    let _ = tx.send(process.cancel());
                });
                // Cancellation can win while the job closes and its child is collected.
                loop {
                    match rx.recv_timeout(Duration::from_millis(20)) {
                        Ok(status) => {
                            status?;
                            break;
                        }
                        Err(mpsc::RecvTimeoutError::Disconnected) => {
                            return Err(io::Error::other("review cleanup stopped"))
                        }
                        Err(mpsc::RecvTimeoutError::Timeout) => {
                            if self
                                .control
                                .0
                                .lock()
                                .map_err(|_| io::Error::other("review state poisoned"))?
                                .cancelled
                            {
                                return Err(io::Error::new(
                                    io::ErrorKind::Interrupted,
                                    "review cancelled",
                                ));
                            }
                        }
                    }
                }
                let mut state = self
                    .control
                    .0
                    .lock()
                    .map_err(|_| io::Error::other("review state poisoned"))?;
                if state.cancelled {
                    return Err(io::Error::new(
                        io::ErrorKind::Interrupted,
                        "review cancelled",
                    ));
                }
                state.completed = true;
                return match response {
                    Response::Done(result) => Ok(result),
                    Response::Failed(error) => Err(io::Error::other(error)),
                };
            }
            drop(state);
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}
impl Drop for ReviewHelper {
    fn drop(&mut self) {
        let _ = self.control.cancel();
    }
}

fn capture(
    mut reader: Box<dyn Read + Send>,
    cancelled: Arc<AtomicBool>,
) -> std::thread::JoinHandle<io::Result<Vec<u8>>> {
    std::thread::spawn(move || {
        let mut bytes = Vec::new();
        reader
            .by_ref()
            .take((MAX_CONTENT + 1) as u64)
            .read_to_end(&mut bytes)?;
        if bytes.len() > MAX_CONTENT {
            cancelled.store(true, Ordering::Release);
        }
        Ok(bytes)
    })
}

fn run(request: Request, cancelled: Arc<AtomicBool>) -> io::Result<ReviewResult> {
    if request.input.len() > MAX_CONTENT {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "review request is too large",
        ));
    }
    if cancelled.load(Ordering::Acquire) {
        return Err(io::Error::new(
            io::ErrorKind::Interrupted,
            "review cancelled before launch",
        ));
    }
    let mut process = OwnedProcess::spawn(request.launch)?;
    let mut stdin = process
        .take_stdin()
        .ok_or_else(|| io::Error::other("review stdin unavailable"))?;
    let stdout = process
        .take_stdout()
        .ok_or_else(|| io::Error::other("review stdout unavailable"))?;
    let stderr = process
        .take_stderr()
        .ok_or_else(|| io::Error::other("review stderr unavailable"))?;
    let input = std::thread::spawn(move || stdin.write_all(&request.input));
    let output = capture(stdout, cancelled.clone());
    let error = capture(stderr, cancelled.clone());
    while process.try_wait()?.is_none() && !cancelled.load(Ordering::Acquire) {
        std::thread::sleep(Duration::from_millis(20));
    }
    let status = process.cancel()?;
    let drain_deadline = Instant::now() + Duration::from_secs(2);
    while !input.is_finished() || !output.is_finished() || !error.is_finished() {
        if cancelled.load(Ordering::Acquire) || Instant::now() >= drain_deadline {
            return Ok(ReviewResult {
                success: false,
                code: status.code(),
                stdout: Vec::new(),
                stderr: Vec::new(),
            });
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    let sent = input
        .join()
        .map_err(|_| io::Error::other("review input thread failed"))?;
    let stdout = output
        .join()
        .map_err(|_| io::Error::other("review output thread failed"))??;
    let stderr = error
        .join()
        .map_err(|_| io::Error::other("review error thread failed"))??;
    if cancelled.load(Ordering::Acquire) {
        return Ok(ReviewResult {
            success: false,
            code: status.code(),
            stdout: Vec::new(),
            stderr: Vec::new(),
        });
    }
    sent?;
    Ok(ReviewResult {
        success: status.success(),
        code: status.code(),
        stdout,
        stderr,
    })
}

/// Entry point used only by the node-owned copy of this executable.
pub fn helper_main(endpoint: &Path, pid: u32, created: u64) -> io::Result<()> {
    let (mut control, mut result) = windows_supervisor::connect(endpoint, pid, created)?;
    control.set_read_timeout(Some(Duration::from_secs(10)))?;
    let request: Request = serde_json::from_slice(&read_frame(&mut control)?)?;
    let mut start = [0];
    control.read_exact(&mut start)?;
    if start != *b"S" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid review start",
        ));
    }
    let response = match run(request, Arc::new(AtomicBool::new(false))) {
        Ok(done) => Response::Done(done),
        Err(error) => Response::Failed(error.to_string()),
    };
    write_frame(&mut result, &serde_json::to_vec(&response)?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cancellation_during_bootstrap_rejects_start_and_result() {
        let control = ReviewCancel(Arc::new(Mutex::new(Control {
            process: None,
            cancelled: false,
            completed: false,
        })));
        let (start, _start_rx) = mpsc::sync_channel(1);
        let (_reader_tx, reader) = mpsc::sync_channel(1);
        let mut helper = ReviewHelper {
            control: control.clone(),
            reader,
            start: Some(start),
            taken: false,
        };
        control.cancel().unwrap();
        assert_eq!(
            helper.start().unwrap_err().kind(),
            io::ErrorKind::Interrupted
        );
        assert_eq!(
            helper.result().err().unwrap().kind(),
            io::ErrorKind::Interrupted
        );
    }
}
