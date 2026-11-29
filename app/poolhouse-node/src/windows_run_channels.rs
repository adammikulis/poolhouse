//! Private named-pipe rendezvous for one node-owned Windows run.
//! The peer PID is checked against the retained process, not a caller claim.
use crate::{
    owned_process::OwnedProcess,
    sys::{self, Listener, Stream},
};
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
    Foundation::FILETIME,
    System::Threading::{GetCurrentProcess, GetProcessTimes},
};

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
        cancelled: &AtomicBool,
        deadline: Instant,
    ) -> io::Result<Stream> {
        loop {
            if cancelled.load(Ordering::Acquire) {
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
                if cancelled.load(Ordering::Acquire) {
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::owned_process::Launch;
    use std::io::{Read, Write};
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
                &AtomicBool::new(false),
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
