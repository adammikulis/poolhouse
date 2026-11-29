//! Process-authenticated private channels for a node-owned Windows helper.
use crate::owned_process::{Launch, OwnedProcess};
use crate::sys::{self, Listener, Stream};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::{CloseHandle, FILETIME, HANDLE, WAIT_TIMEOUT};
use windows_sys::Win32::System::Threading::{
    GetCurrentProcess, GetProcessTimes, OpenProcess, WaitForSingleObject, DETACHED_PROCESS,
    PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
};

pub struct Supervisor {
    /// Retain for the operation: dropping this terminates the helper's job.
    pub helper: OwnedProcess,
    pub control: Stream,
    pub result: Stream,
    _directory: Rendezvous,
}

pub struct Rendezvous(PathBuf);
impl Rendezvous {
    /// The directory is retained: deleting by name could target a replacement.
    pub fn path(&self) -> &Path {
        &self.0
    }
}

fn creation_time(handle: HANDLE) -> io::Result<u64> {
    let (mut created, mut exited, mut kernel, mut user) = (
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
        FILETIME::default(),
    );
    // SAFETY: handle is live and each output points to writable FILETIME storage.
    if unsafe { GetProcessTimes(handle, &mut created, &mut exited, &mut kernel, &mut user) } == 0 {
        return Err(io::Error::last_os_error());
    }
    Ok((u64::from(created.dwHighDateTime) << 32) | u64::from(created.dwLowDateTime))
}

impl Supervisor {
    pub fn into_parts(self) -> (OwnedProcess, Stream, Stream, Rendezvous) {
        (self.helper, self.control, self.result, self._directory)
    }
}

/// Start the current executable as a helper. Builder inputs are rendezvous
/// information, not credentials; the executable and no-inheritance policy are fixed.
pub fn start(
    root: &Path,
    build: impl FnOnce(&Path, u32, u64) -> Launch,
    timeout: Duration,
) -> io::Result<Supervisor> {
    if !root.is_absolute() {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "an absolute private directory is required",
        ));
    }
    if !sys::owner_only(root) {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "supervisor root must be private",
        ));
    }
    let mut random = [0u8; 16];
    getrandom::fill(&mut random).map_err(|e| io::Error::other(e.to_string()))?;
    let name: String = random.iter().map(|b| format!("{b:02x}")).collect();
    let endpoint: PathBuf = root.join(format!("supervisor-{name}"));
    // Exclusive creation under an owner-only parent preserves inherited privacy.
    std::fs::create_dir(&endpoint)?;
    let directory = Rendezvous(endpoint.clone());
    let listener = Listener::bind(&endpoint).map_err(|e| io::Error::other(e.to_string()))?;
    // SAFETY: the pseudo-handle refers to this process.
    let node_created = creation_time(unsafe { GetCurrentProcess() })?;
    let mut launch = build(&endpoint, std::process::id(), node_created);
    launch.program = std::env::current_exe()?.into_os_string();
    launch.no_stdio = true;
    // No console attachment means no implicit standard handles either.
    launch.windows_flags = DETACHED_PROCESS;
    let mut helper = OwnedProcess::spawn(launch)?;
    let deadline = Instant::now()
        .checked_add(timeout)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "timeout too large"))?;
    let (mut control, mut result) = (None, None);
    while control.is_none() || result.is_none() {
        if helper.try_wait()?.is_some() {
            return Err(io::Error::new(
                io::ErrorKind::BrokenPipe,
                "supervisor exited before connecting",
            ));
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Err(io::Error::new(
                io::ErrorKind::TimedOut,
                "supervisor connection timed out",
            ));
        }
        let mut stream = match listener.accept() {
            Ok(stream) => stream,
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
            Err(e) => return Err(e),
        };
        // The retained process handle prevents its PID being recycled.
        if helper.try_wait()?.is_some()
            || sys::peer_pid(&stream) != Some(helper.id())
            || helper.try_wait()?.is_some()
        {
            continue;
        }
        stream.set_read_timeout(Some(remaining))?;
        let mut role = [0u8; 1];
        stream.read_exact(&mut role)?;
        stream.set_read_timeout(None)?;
        match role[0] {
            b'C' if control.is_none() => control = Some(stream),
            b'R' if result.is_none() => result = Some(stream),
            _ => {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "invalid supervisor channel role",
                ))
            }
        }
    }
    if helper.try_wait()?.is_some() {
        return Err(io::Error::new(
            io::ErrorKind::BrokenPipe,
            "supervisor exited while connecting",
        ));
    }
    Ok(Supervisor {
        helper,
        control: control.unwrap(),
        result: result.unwrap(),
        _directory: directory,
    })
}

/// Called inside the helper. Bind the server PID to a retained process handle
/// and the creation time supplied by the spawning node before sending anything.
pub fn connect(endpoint: &Path, node_pid: u32, node_created: u64) -> io::Result<(Stream, Stream)> {
    struct Handle(HANDLE);
    impl Drop for Handle {
        fn drop(&mut self) {
            unsafe {
                CloseHandle(self.0);
            }
        }
    }
    // SAFETY: requests only query and wait rights on the named process.
    let parent = Handle(unsafe {
        OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
            0,
            node_pid,
        )
    });
    if parent.0.is_null() {
        return Err(io::Error::last_os_error());
    }
    if creation_time(parent.0)? != node_created {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "supervisor node identity changed",
        ));
    }
    fn channel(endpoint: &Path, node_pid: u32, parent: HANDLE, role: u8) -> io::Result<Stream> {
        let mut stream = sys::connect(endpoint)?;
        // SAFETY: retained parent process handle is valid.
        if stream.server_pid() != Some(node_pid)
            || unsafe { WaitForSingleObject(parent, 0) } != WAIT_TIMEOUT
        {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "unexpected supervisor pipe server",
            ));
        }
        stream.write_all(&[role])?;
        Ok(stream)
    }
    Ok((
        channel(endpoint, node_pid, parent.0, b'C')?,
        channel(endpoint, node_pid, parent.0, b'R')?,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::OsString;
    #[test]
    fn dropping_rendezvous_does_not_delete_a_substituted_directory() {
        let temp = tempfile::tempdir().unwrap();
        let original = temp.path().join("original");
        let moved = temp.path().join("moved");
        std::fs::create_dir(&original).unwrap();
        let directory = Rendezvous(original.clone());
        std::fs::rename(&original, &moved).unwrap();
        std::fs::create_dir(&original).unwrap();
        drop(directory);
        assert!(original.is_dir());
        assert!(moved.is_dir());
    }

    #[test]
    fn helper() {
        let Some(endpoint) = std::env::var_os("POOLHOUSE_TEST_SUPERVISOR_PIPE") else {
            return;
        };
        let pid = std::env::var("POOLHOUSE_TEST_SUPERVISOR_PID")
            .unwrap()
            .parse()
            .unwrap();
        let created = std::env::var("POOLHOUSE_TEST_SUPERVISOR_CREATED")
            .unwrap()
            .parse()
            .unwrap();
        let (mut control, mut result) = connect(Path::new(&endpoint), pid, created).unwrap();
        result.write_all(b"ready").unwrap();
        if std::env::var_os("POOLHOUSE_TEST_STALL").is_some() {
            std::thread::sleep(Duration::from_secs(30));
            return;
        }
        let mut command = [0u8; 1];
        control.read_exact(&mut command).unwrap();
        assert_eq!(command, [b'x']);
        result.write_all(b"done").unwrap();
    }
    #[test]
    fn owned_job_cancellation_unblocks_a_stalled_request_writer() {
        let temp = tempfile::tempdir().unwrap();
        sys::private_dir(temp.path()).unwrap();
        let supervisor = start(
            temp.path(),
            |endpoint, pid, created| {
                let mut spec = Launch::new(OsString::new()).cwd(temp.path()).args([
                    "--exact",
                    "windows_supervisor::tests::helper",
                    "--nocapture",
                ]);
                for (key, value) in [
                    (
                        "POOLHOUSE_TEST_SUPERVISOR_PIPE",
                        endpoint.as_os_str().to_owned(),
                    ),
                    ("POOLHOUSE_TEST_SUPERVISOR_PID", pid.to_string().into()),
                    (
                        "POOLHOUSE_TEST_SUPERVISOR_CREATED",
                        created.to_string().into(),
                    ),
                    ("POOLHOUSE_TEST_STALL", "1".into()),
                ] {
                    spec.env.push((key.into(), Some(value)));
                }
                spec
            },
            Duration::from_secs(10),
        )
        .unwrap();
        let (mut process, mut control, mut result, _directory) = supervisor.into_parts();
        let mut ready = [0; 5];
        result.read_exact(&mut ready).unwrap();
        let (tx, rx) = std::sync::mpsc::channel();
        let writer = std::thread::spawn(move || {
            let _ = tx.send(control.write_all(&vec![0; 1024 * 1024]));
        });
        assert!(rx.recv_timeout(Duration::from_millis(100)).is_err());
        process.cancel().unwrap();
        assert!(rx.recv_timeout(Duration::from_secs(5)).unwrap().is_err());
        writer.join().unwrap();
    }

    #[test]
    fn rejects_reused_server_identity_before_connecting() {
        let time = creation_time(unsafe { GetCurrentProcess() }).unwrap();
        let err = connect(
            Path::new("C:\\nonexistent-supervisor"),
            std::process::id(),
            time.wrapping_add(1),
        )
        .err()
        .unwrap();
        assert_eq!(err.kind(), io::ErrorKind::PermissionDenied);
    }
    #[test]
    fn helper_is_owned_and_control_is_independent_of_result() {
        let temp = tempfile::tempdir().unwrap();
        sys::private_dir(temp.path()).unwrap();
        let mut rogue = None;
        let mut supervisor = start(
            temp.path(),
            |endpoint, pid, created| {
                // Same-user client arrives first and presents the expected role.
                let mut stream = sys::connect(endpoint).unwrap();
                stream.write_all(b"C").unwrap();
                rogue = Some(stream);
                let mut spec = Launch::new(OsString::new()).cwd(temp.path()).args([
                    "--exact",
                    "windows_supervisor::tests::helper",
                    "--nocapture",
                ]);
                spec.env.push((
                    "POOLHOUSE_TEST_SUPERVISOR_PIPE".into(),
                    Some(endpoint.into()),
                ));
                spec.env.push((
                    "POOLHOUSE_TEST_SUPERVISOR_PID".into(),
                    Some(pid.to_string().into()),
                ));
                spec.env.push((
                    "POOLHOUSE_TEST_SUPERVISOR_CREATED".into(),
                    Some(created.to_string().into()),
                ));
                spec
            },
            Duration::from_secs(10),
        )
        .unwrap();
        drop(rogue);
        assert!(supervisor.helper.take_stdin().is_none());
        assert!(supervisor.helper.take_stdout().is_none());
        assert!(supervisor.helper.take_stderr().is_none());
        let mut ready = [0; 5];
        supervisor.result.read_exact(&mut ready).unwrap();
        assert_eq!(&ready, b"ready");
        supervisor.control.write_all(b"x").unwrap();
        let mut done = [0; 4];
        supervisor.result.read_exact(&mut done).unwrap();
        assert_eq!(&done, b"done");
        assert!(supervisor.helper.wait().unwrap().success());
    }
}
