//! Private named-pipe rendezvous for one node-owned Windows run.
//! The peer PID is checked against the retained process, not a caller claim.
use crate::{
    owned_process::OwnedProcess,
    sys::{self, Listener, Stream},
};
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::{
    io,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, Ordering},
        Mutex, TryLockError,
    },
    time::{Duration, Instant},
};
use windows_sys::Win32::{
    Foundation::{FILETIME, WAIT_TIMEOUT},
    System::Threading::{
        GetCurrentProcess, GetProcessTimes, OpenProcess, WaitForSingleObject,
        PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
    },
};

/// Orders channel acceptance against cancellation for one run.
#[derive(Default)]
pub struct ChannelGate {
    state: Mutex<GateState>,
    cancelled: AtomicBool,
}
#[derive(Default)]
struct GateState {
    stream: Option<Stream>,
    accepted: bool,
}
impl ChannelGate {
    /// Fence the accepted channel. If disconnection fails, retain the handle
    /// and report the error so another call can retry; concurrent calls serialize.
    pub fn cancel(&self) -> io::Result<bool> {
        self.cancel_with(Stream::disconnect)
    }
    fn cancel_with(&self, disconnect: impl FnOnce(&Stream) -> io::Result<()>) -> io::Result<bool> {
        let mut state = self
            .state
            .lock()
            .map_err(|_| io::Error::other("run channel state poisoned"))?;
        self.cancelled.store(true, Ordering::Release);
        if let Some(stream) = state.stream.as_ref() {
            disconnect(stream)?;
            state.stream.take();
        }
        Ok(state.accepted)
    }
    fn claim(&self, stream: &Stream) -> io::Result<()> {
        let duplicate = stream.try_clone()?;
        let mut state = self
            .state
            .lock()
            .map_err(|_| io::Error::other("run channel state poisoned"))?;
        if self.cancelled.load(Ordering::Acquire) {
            return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled"));
        }
        if state.stream.is_some() {
            return Err(io::Error::new(
                io::ErrorKind::AlreadyExists,
                "run channel already accepted",
            ));
        }
        state.stream = Some(duplicate);
        state.accepted = true;
        Ok(())
    }
}

pub struct ChildEndpoint {
    listener: Listener,
    state: PathBuf,
}
impl ChildEndpoint {
    /// Create an exclusive, owner-only, local-only endpoint beneath private state.
    /// The empty rendezvous directory is retained; deleting by name could target a replacement.
    pub fn create(root: &Path) -> io::Result<Self> {
        if !root.is_absolute() || !sys::owner_only(root) {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "run channel root is not private",
            ));
        }
        let mut random = [0u8; 16];
        getrandom::fill(&mut random).map_err(|e| io::Error::other(e.to_string()))?;
        let name: String = random.iter().map(|v| format!("{v:02x}")).collect();
        let state = root.join(format!("run-broker-{name}"));
        std::fs::create_dir(&state)?;
        let listener = Listener::bind(&state).map_err(|e| io::Error::other(e.to_string()))?;
        Ok(Self { listener, state })
    }
    /// Nonsecret state path used by a node-owned helper to derive the endpoint.
    pub fn state_path(&self) -> &Path {
        &self.state
    }
    /// Nonsecret OS pipe name for the child's explicit environment.
    pub fn pipe_name(&self) -> PathBuf {
        sys::endpoint(&self.state)
    }
    /// Identity of this server for child-side PID/creation-time validation.
    pub fn server_identity(&self) -> io::Result<(u32, u64)> {
        let (mut created, mut exited, mut kernel, mut user) = (
            FILETIME::default(),
            FILETIME::default(),
            FILETIME::default(),
            FILETIME::default(),
        );
        // SAFETY: the pseudo-handle and output storage are valid.
        if unsafe {
            GetProcessTimes(
                GetCurrentProcess(),
                &mut created,
                &mut exited,
                &mut kernel,
                &mut user,
            )
        } == 0
        {
            return Err(io::Error::last_os_error());
        }
        Ok((
            std::process::id(),
            (u64::from(created.dwHighDateTime) << 32) | u64::from(created.dwLowDateTime),
        ))
    }
    /// Accept only a live owned child. A cancellation flag and deadline do not
    /// wait behind another thread holding the process mutex during teardown.
    pub fn accept(
        &self,
        process: &Mutex<OwnedProcess>,
        gate: &ChannelGate,
        deadline: Instant,
    ) -> io::Result<Stream> {
        loop {
            if gate.cancelled.load(Ordering::Acquire) {
                return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled"));
            }
            if Instant::now() >= deadline {
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "run channel timed out",
                ));
            }
            let stream = match self.listener.accept() {
                Ok(stream) => stream,
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
                Err(e) => return Err(e),
            };
            let peer = sys::peer_pid(&stream);
            loop {
                if gate.cancelled.load(Ordering::Acquire) {
                    return Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled"));
                }
                if Instant::now() >= deadline {
                    return Err(io::Error::new(
                        io::ErrorKind::TimedOut,
                        "run channel timed out",
                    ));
                }
                match process.try_lock() {
                    Ok(mut child) => {
                        if child.try_wait()?.is_some() {
                            return Err(io::Error::new(
                                io::ErrorKind::BrokenPipe,
                                "run child exited",
                            ));
                        }
                        if peer == Some(child.id()) && child.try_wait()?.is_none() {
                            gate.claim(&stream)?;
                            return Ok(stream);
                        }
                        break;
                    }
                    Err(TryLockError::WouldBlock) => std::thread::sleep(Duration::from_millis(10)),
                    Err(TryLockError::Poisoned(_)) => {
                        return Err(io::Error::other("run process lock poisoned"))
                    }
                }
            }
        }
    }
}

/// Connect from the node-owned helper and retain the exact server process
/// object. The endpoint and PID are rendezvous metadata, not credentials.
pub fn connect_parent(
    state: &Path,
    server_pid: u32,
    created_at: u64,
) -> io::Result<(Stream, OwnedHandle)> {
    // SAFETY: requests only synchronization and limited query rights.
    let raw = unsafe {
        OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
            0,
            server_pid,
        )
    };
    if raw.is_null() {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: OpenProcess returned a new owned handle.
    let parent = unsafe { OwnedHandle::from_raw_handle(raw) };
    let (mut created, mut exited, mut kernel, mut user) = (
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
    );
    // SAFETY: process handle and outputs are valid.
    if unsafe {
        GetProcessTimes(
            parent.as_raw_handle(),
            &mut created,
            &mut exited,
            &mut kernel,
            &mut user,
        )
    } == 0
    {
        return Err(io::Error::last_os_error());
    }
    let found = (u64::from(created.dwHighDateTime) << 32) | u64::from(created.dwLowDateTime);
    if found != created_at {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "run server identity changed",
        ));
    }
    let stream = sys::connect(state)?;
    // SAFETY: retained parent handle is valid; WAIT_TIMEOUT means it is alive.
    if stream.server_pid() != Some(server_pid)
        || unsafe { WaitForSingleObject(parent.as_raw_handle(), 0) } != WAIT_TIMEOUT
    {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "unexpected run server",
        ));
    }
    Ok((stream, parent))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::owned_process::Launch;
    use std::io::{Read, Write};
    fn connected() -> (tempfile::TempDir, Stream, Stream) {
        let temp = tempfile::tempdir().unwrap();
        let listener = Listener::bind(temp.path()).unwrap();
        let client = sys::connect(temp.path()).unwrap();
        let server = loop {
            match listener.accept() {
                Ok(stream) => break stream,
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => continue,
                Err(error) => panic!("{error}"),
            }
        };
        (temp, server, client)
    }
    #[test]
    fn acceptance_and_cancellation_are_ordered() {
        let (_temp, server, _client) = connected();
        let gate = ChannelGate::default();
        assert!(!gate.cancel().unwrap());
        assert_eq!(
            gate.claim(&server).unwrap_err().kind(),
            io::ErrorKind::Interrupted
        );
        let gate = ChannelGate::default();
        gate.claim(&server).unwrap();
        assert!(gate.cancel().unwrap());
    }
    #[test]
    fn failed_disconnect_retains_custody_and_retries() {
        let (_temp, server, _client) = connected();
        let gate = ChannelGate::default();
        gate.claim(&server).unwrap();
        assert!(gate
            .cancel_with(|_| Err(io::Error::other("injected disconnect failure")))
            .is_err());
        assert!(gate.state.lock().unwrap().stream.is_some());
        assert!(gate.cancel().unwrap());
        assert!(gate.cancel().unwrap());
        assert!(gate.state.lock().unwrap().stream.is_none());
    }
    #[test]
    fn concurrent_cancel_waits_for_disconnect_outcome() {
        let (_temp, server, _client) = connected();
        let gate = std::sync::Arc::new(ChannelGate::default());
        gate.claim(&server).unwrap();
        let (entered, entered_rx) = std::sync::mpsc::sync_channel(1);
        let (resume, resume_rx) = std::sync::mpsc::sync_channel(1);
        let first_gate = gate.clone();
        let first = std::thread::spawn(move || {
            first_gate.cancel_with(|_| {
                entered.send(()).unwrap();
                resume_rx.recv().unwrap();
                Err(io::Error::other("injected"))
            })
        });
        entered_rx.recv().unwrap();
        let (done, done_rx) = std::sync::mpsc::sync_channel(1);
        let second_gate = gate.clone();
        let second = std::thread::spawn(move || {
            let _ = done.send(second_gate.cancel());
        });
        assert!(done_rx.recv_timeout(Duration::from_millis(50)).is_err());
        resume.send(()).unwrap();
        assert!(first.join().unwrap().is_err());
        assert!(done_rx
            .recv_timeout(Duration::from_secs(2))
            .unwrap()
            .unwrap());
        second.join().unwrap();
    }
    #[test]
    fn cancellation_disconnects_an_accepted_pipe_and_wakes_a_blocked_read() {
        let (_temp, mut server, mut client) = connected();
        server
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        client
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let gate = ChannelGate::default();
        gate.claim(&server).unwrap();
        let (tx, rx) = std::sync::mpsc::sync_channel(1);
        let reader = std::thread::spawn(move || {
            let mut byte = [0];
            let _ = tx.send(server.read(&mut byte));
        });
        assert!(rx.recv_timeout(Duration::from_millis(50)).is_err());
        assert!(gate.cancel().unwrap());
        assert!(!matches!(rx.recv_timeout(Duration::from_secs(2)).unwrap(), Ok(n) if n > 0));
        reader.join().unwrap();
        let mut byte = [0];
        assert!(!matches!(client.read(&mut byte), Ok(n) if n > 0));
    }
    #[test]
    fn missing_client_obeys_deadline_without_spinning() {
        let temp = tempfile::tempdir().unwrap();
        sys::private_dir(temp.path()).unwrap();
        let endpoint = ChildEndpoint::create(temp.path()).unwrap();
        // The listener itself performs the bounded overlapped wait.
        let started = Instant::now();
        assert!(
            matches!(endpoint.listener.accept(), Err(error) if error.kind() == io::ErrorKind::WouldBlock)
        );
        assert!(started.elapsed() >= Duration::from_millis(1));
    }
    #[test]
    fn helper() {
        let Some(state) = std::env::var_os("POOLHOUSE_TEST_RUN_CHANNEL") else {
            return;
        };
        let mut stream = sys::connect(Path::new(&state)).unwrap();
        stream.write_all(b"x").unwrap();
        let mut ack = [0];
        stream.read_exact(&mut ack).unwrap();
        assert_eq!(&ack, b"y");
    }
    #[test]
    fn rejects_an_impostor_before_accepting_the_owned_child() {
        let temp = tempfile::tempdir().unwrap();
        sys::private_dir(temp.path()).unwrap();
        let endpoint = ChildEndpoint::create(temp.path()).unwrap();
        let _impostor = sys::connect(&endpoint.state).unwrap();
        let mut launch = Launch::new(std::env::current_exe().unwrap())
            .cwd(temp.path())
            .args([
                "--exact",
                "windows_run_channels::tests::helper",
                "--nocapture",
            ]);
        launch.env.push((
            "POOLHOUSE_TEST_RUN_CHANNEL".into(),
            Some(endpoint.state.as_os_str().to_owned()),
        ));
        let child = Mutex::new(OwnedProcess::spawn(launch).unwrap());
        let mut channel = endpoint
            .accept(
                &child,
                &ChannelGate::default(),
                Instant::now() + Duration::from_secs(10),
            )
            .unwrap();
        channel
            .set_read_timeout(Some(Duration::from_secs(2)))
            .unwrap();
        let mut byte = [0];
        channel.read_exact(&mut byte).unwrap();
        assert_eq!(&byte, b"x");
        channel.write_all(b"y").unwrap();
        assert!(child.lock().unwrap().wait().unwrap().success());
    }
}
