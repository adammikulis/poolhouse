//! Process ownership for a node-launched run.

use std::ffi::OsString;
use std::io::{self, Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, ExitStatus, Output, Stdio};
use std::sync::{Mutex, OnceLock};

/// Complete inputs for one run; its three standard streams are private pipes.
#[derive(Default, serde::Serialize, serde::Deserialize)]
pub struct Launch {
    pub program: OsString,
    pub args: Vec<OsString>,
    pub cwd: Option<PathBuf>,
    pub env: Vec<(OsString, Option<OsString>)>,
    pub windows_flags: u32,
    /// Start without inherited standard handles (for a private IPC helper).
    pub no_stdio: bool,
}

impl Launch {
    pub fn new(program: impl Into<OsString>) -> Self { Self { program: program.into(), ..Self::default() } }
    pub fn args<I, S>(mut self, args: I) -> Self where I: IntoIterator<Item=S>, S: Into<OsString> {
        self.args.extend(args.into_iter().map(Into::into)); self
    }
    pub fn cwd(mut self, cwd: impl Into<PathBuf>) -> Self { self.cwd = Some(cwd.into()); self }
}

/// Serialize child creation while Windows pipe handles are inheritable.
pub fn with_spawn_lock<T>(f: impl FnOnce() -> T) -> T {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    let _guard = LOCK.get_or_init(|| Mutex::new(())).lock().unwrap_or_else(|poison| poison.into_inner());
    f()
}

/// Start a node child without inheriting another run's temporary pipe handles.
pub fn spawn_node(command: &mut Command) -> io::Result<Child> { with_spawn_lock(|| command.spawn()) }

/// Collect a node command without holding the spawn lock during execution.
pub fn output_node(command: &mut Command) -> io::Result<Output> {
    command.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
    spawn_node(command)?.wait_with_output()
}

/// A child held until its owned process group or job has been stopped.
pub struct OwnedProcess { inner: platform::Platform, finished: Option<ExitStatus>,
    #[cfg(windows)] transfer_custody: TransferCustody }

impl OwnedProcess {
    pub fn spawn(spec: Launch) -> io::Result<Self> {
        if !std::path::Path::new(&spec.program).is_absolute() || !spec.cwd.as_ref().is_some_and(|path| path.is_absolute()) {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "an absolute executable and working directory are required"));
        }
        Ok(Self { inner: with_spawn_lock(|| platform::spawn(spec))?, finished: None,
            #[cfg(windows)] transfer_custody: TransferCustody::default() })
    }
    pub fn id(&self) -> u32 { platform::id(&self.inner) }
    #[cfg(windows)]
    pub fn transfer_custody(&self) -> TransferCustody { self.transfer_custody.clone() }
    pub fn take_stdin(&mut self) -> Option<Box<dyn Write + Send>> { platform::stdin(&mut self.inner) }
    pub fn take_stdout(&mut self) -> Option<Box<dyn Read + Send>> { platform::stdout(&mut self.inner) }
    pub fn take_stderr(&mut self) -> Option<Box<dyn Read + Send>> { platform::stderr(&mut self.inner) }
    pub fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> {
        if let Some(status) = self.finished { return Ok(Some(status)); }
        platform::observe(&mut self.inner)
    }
    pub fn cancel(&mut self) -> io::Result<ExitStatus> {
        if let Some(status) = self.finished { return Ok(status); }
        platform::stop(&mut self.inner)?;
        let status = platform::collect(&mut self.inner)?;
        self.finished = Some(status); Ok(status)
    }
    pub fn wait(&mut self) -> io::Result<ExitStatus> {
        while self.try_wait()?.is_none() { std::thread::sleep(std::time::Duration::from_millis(20)); }
        self.cancel()
    }
}
impl Drop for OwnedProcess { fn drop(&mut self) { let _ = self.cancel(); } }

/// Run-level status includes active transfers and cleanup workers.
#[cfg(windows)]
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum TransferCleanup { Idle, Running, Failed(String), Complete }
#[cfg(windows)]
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct TransferStatus { pub outstanding: usize, pub cleanup: TransferCleanup }
#[cfg(windows)]
#[derive(Clone)]
pub struct TransferCustody(std::sync::Arc<Mutex<TransferStatus>>);
#[cfg(windows)]
impl Default for TransferCustody { fn default() -> Self { Self(std::sync::Arc::new(Mutex::new(TransferStatus { outstanding: 0, cleanup: TransferCleanup::Idle }))) } }
#[cfg(windows)]
impl TransferCustody {
    pub fn status(&self) -> TransferStatus { self.0.lock().unwrap_or_else(|e| e.into_inner()).clone() }
    fn claim_cleanup(&self) -> bool {
        let mut state = self.0.lock().unwrap_or_else(|e| e.into_inner());
        match state.cleanup { TransferCleanup::Idle | TransferCleanup::Failed(_) => { state.cleanup = TransferCleanup::Running; true }, _ => false }
    }
    fn abandon(&self) -> bool {
        let mut state = self.0.lock().unwrap_or_else(|e| e.into_inner());
        state.outstanding -= 1;
        match state.cleanup { TransferCleanup::Idle | TransferCleanup::Failed(_) => { state.cleanup = TransferCleanup::Running; true }, _ => false }
    }
}
/// Prototype transfer: acknowledgement is not authority without an authenticated channel.
#[cfg(windows)]
pub struct PendingFileTransfer { owner: std::sync::Arc<Mutex<OwnedProcess>>, custody: TransferCustody, remote: usize, resolved: bool }
#[cfg(windows)]
fn unresolved_transfers() -> &'static Mutex<Vec<(std::sync::Arc<Mutex<OwnedProcess>>, TransferCustody)>> {
    static UNRESOLVED: OnceLock<Mutex<Vec<(std::sync::Arc<Mutex<OwnedProcess>>, TransferCustody)>>> = OnceLock::new();
    UNRESOLVED.get_or_init(|| Mutex::new(Vec::new()))
}
#[cfg(windows)]
fn settle_transfer(owner: &std::sync::Arc<Mutex<OwnedProcess>>, custody: &TransferCustody, result: &io::Result<()>) {
    let mut state = custody.0.lock().unwrap_or_else(|e| e.into_inner());
    let mut pending = unresolved_transfers().lock().unwrap_or_else(|e| e.into_inner());
    state.cleanup = match result {
        Ok(()) => { pending.retain(|(existing, _)| !std::sync::Arc::ptr_eq(existing, owner)); TransferCleanup::Complete },
        Err(error) => {
            if !pending.iter().any(|(existing, _)| std::sync::Arc::ptr_eq(existing, owner)) { pending.push((owner.clone(), custody.clone())); }
            TransferCleanup::Failed(error.to_string())
        }
    };
}
/// Retry failed cleanup; in-flight and completed state remains visible per job.
#[cfg(windows)]
pub fn retry_unresolved_file_transfers() {
    let pending = std::mem::take(&mut *unresolved_transfers().lock().unwrap_or_else(|e| e.into_inner()));
    for (owner, custody) in pending { schedule_transfer_cleanup(owner, custody); }
}
/// Schedule run-owned job cleanup and retain failures for later retry.
#[cfg(windows)]
pub(crate) fn schedule_owned_cleanup(owner: std::sync::Arc<Mutex<OwnedProcess>>, custody: TransferCustody) {
    schedule_transfer_cleanup(owner, custody);
}
#[cfg(windows)]
fn schedule_transfer_cleanup(owner: std::sync::Arc<Mutex<OwnedProcess>>, custody: TransferCustody) {
    if !custody.claim_cleanup() { return; }
    schedule_claimed_cleanup(owner, custody);
}
#[cfg(windows)]
fn schedule_claimed_cleanup(owner: std::sync::Arc<Mutex<OwnedProcess>>, custody: TransferCustody) {
    let worker = owner.clone();
    let worker_custody = custody.clone();
    if std::thread::Builder::new().name("file-transfer-cleanup".into()).spawn(move || {
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            worker.lock().map_err(|_| io::Error::other("helper process lock poisoned"))?.cancel().map(|_| ())
        })).unwrap_or_else(|_| Err(io::Error::other("file-transfer cleanup panicked")));
        settle_transfer(&worker, &worker_custody, &result);
    }).is_err() {
        settle_transfer(&owner, &custody, &Err(io::Error::other("could not start file-transfer cleanup")));
    }
}
#[cfg(windows)]
impl PendingFileTransfer {
    pub fn begin(owner: std::sync::Arc<Mutex<OwnedProcess>>, file: &std::fs::File, access: u32) -> io::Result<Self> {
        let (remote, custody) = {
            let mut process = owner.lock().map_err(|_| io::Error::other("helper process lock poisoned"))?;
            if process.try_wait()?.is_some() { return Err(io::Error::new(io::ErrorKind::BrokenPipe, "owned helper exited")); }
            let custody = process.transfer_custody();
            let mut state = custody.0.lock().unwrap_or_else(|e| e.into_inner());
            if state.cleanup != TransferCleanup::Idle { return Err(io::Error::other("helper transfer cleanup has begun")); }
            let remote = platform::duplicate_file_to_child(&process.inner, file, access)?;
            state.outstanding += 1;
            drop(state);
            (remote, custody)
        };
        Ok(Self { owner, custody, remote, resolved: false })
    }
    pub fn remote_handle(&self) -> usize { self.remote }
    pub fn custody(&self) -> TransferCustody { self.custody.clone() }
    /// # Safety
    /// Prototype only: the caller must establish an authenticated, transfer-
    /// specific acknowledgement. No current call site can establish authority.
    pub unsafe fn acknowledge_unverified(mut self) -> io::Result<()> {
        let mut state = self.custody.0.lock().unwrap_or_else(|e| e.into_inner());
        if state.cleanup != TransferCleanup::Idle { return Err(io::Error::other("helper transfer cleanup has begun")); }
        state.outstanding -= 1; self.resolved = true; Ok(())
    }
    fn abort_with(&mut self, stop: impl FnOnce(&mut OwnedProcess) -> io::Result<()>) -> io::Result<()> {
        if !self.custody.claim_cleanup() { return Err(io::Error::new(io::ErrorKind::WouldBlock, "helper cleanup already running or complete")); }
        let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let mut owner = self.owner.lock().map_err(|_| io::Error::other("helper process lock poisoned"))?;
            stop(&mut owner)
        })).unwrap_or_else(|_| Err(io::Error::other("file-transfer cleanup panicked")));
        settle_transfer(&self.owner, &self.custody, &result);
        if result.is_ok() {
            self.custody.0.lock().unwrap_or_else(|e| e.into_inner()).outstanding -= 1; self.resolved = true;
        }
        result
    }
    pub fn abort(&mut self) -> io::Result<()> { self.abort_with(|owner| owner.cancel().map(|_| ())) }
}
#[cfg(windows)]
impl Drop for PendingFileTransfer {
    fn drop(&mut self) {
        if self.resolved { return; }
        if self.custody.abandon() { schedule_claimed_cleanup(self.owner.clone(), self.custody.clone()); }
    }
}

#[cfg(unix)]
mod platform {
    use super::*;
    use std::os::unix::process::{CommandExt, ExitStatusExt};
    use std::process::{Child, Command, Stdio};

    pub(super) struct Platform { pub(super) child: Child }

    pub(super) fn spawn(spec: Launch) -> io::Result<Platform> {
        let mut command = Command::new(spec.program);
        command.args(spec.args).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
        if let Some(cwd) = spec.cwd { command.current_dir(cwd); }
        command.env_clear();
        for (key, value) in spec.env { if let Some(value) = value { command.env(key, value); } else { command.env_remove(key); } }
        // SAFETY: setsid is async-signal-safe and runs in the child before exec.
        unsafe { command.pre_exec(|| if libc::setsid() < 0 { Err(io::Error::last_os_error()) } else { Ok(()) }); }
        Ok(Platform { child: command.spawn()? })
    }
    pub(super) fn id(p: &Platform) -> u32 { p.child.id() }
    pub(super) fn stdin(p: &mut Platform) -> Option<Box<dyn Write + Send>> { p.child.stdin.take().map(|v| Box::new(v) as _) }
    pub(super) fn stdout(p: &mut Platform) -> Option<Box<dyn Read + Send>> { p.child.stdout.take().map(|v| Box::new(v) as _) }
    pub(super) fn stderr(p: &mut Platform) -> Option<Box<dyn Read + Send>> { p.child.stderr.take().map(|v| Box::new(v) as _) }

    fn observe_child(child: &mut Child) -> io::Result<Option<ExitStatus>> {
        // SAFETY: info is valid for waitid, which leaves this owned child unreaped.
        let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
        let rc = unsafe { libc::waitid(libc::P_PID, child.id(), &mut info, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) };
        if rc != 0 { return Err(io::Error::last_os_error()); }
        // SAFETY: waitid initialized info; a zero PID denotes no exited child.
        let pid = unsafe { info.si_pid() };
        if pid == 0 { return Ok(None); }
        if pid != child.id() as i32 { return Err(io::Error::other("owned process identity changed")); }
        let status = unsafe { info.si_status() };
        let raw = if info.si_code == libc::CLD_EXITED { status << 8 }
                  else if info.si_code == libc::CLD_DUMPED { status | 0x80 }
                  else { status };
        Ok(Some(ExitStatus::from_raw(raw)))
    }

    pub(super) fn observe(p: &mut Platform) -> io::Result<Option<ExitStatus>> { observe_child(&mut p.child) }
    pub(super) fn collect(p: &mut Platform) -> io::Result<ExitStatus> { p.child.wait() }
    pub(super) fn stop(p: &mut Platform) -> io::Result<()> {
        observe_child(&mut p.child)?;
        // SAFETY: the unreaped direct child is the leader of the group started above.
        let result = unsafe { libc::kill(-(p.child.id() as i32), libc::SIGKILL) };
        if result == 0 { return Ok(()); }
        let error = io::Error::last_os_error();
        if error.raw_os_error() == Some(libc::ESRCH) {
            return Ok(());
        }
        #[cfg(target_os = "macos")]
        if error.raw_os_error() == Some(libc::EPERM) && quiescent(p.child.id())? { return Ok(()); }
        Err(error)
    }

    #[cfg(target_os = "macos")]
    fn quiescent(leader: u32) -> io::Result<bool> {
        fn snapshot(leader: u32) -> io::Result<Vec<(u32, u32, u32, u64, u64)>> {
            let mut capacity = 16usize;
            let pids = loop {
                let mut pids = vec![0i32; capacity];
                // SAFETY: buffer has capacity entries and the query names the held group.
                let size = unsafe { libc::proc_listpids(2, leader, pids.as_mut_ptr().cast(), (capacity * 4) as i32) };
                if size <= 0 || size as usize > capacity * 4 || size % 4 != 0 {
                    return Err(io::Error::other("owned group inventory incomplete"));
                }
                if (size as usize) < capacity * 4 {
                    pids.truncate(size as usize / 4);
                    break pids;
                }
                if capacity >= 262_144 { return Err(io::Error::other("owned group inventory incomplete")); }
                capacity *= 2;
            };
            if !pids.contains(&(leader as i32)) { return Err(io::Error::other("owned group leader missing")); }
            let mut rows = Vec::new();
            for pid in pids {
                // SAFETY: info is plain data and proc_pidinfo receives its exact size.
                let mut info: libc::proc_bsdinfo = unsafe { std::mem::zeroed() };
                let size = std::mem::size_of_val(&info);
                let got = unsafe { libc::proc_pidinfo(pid, libc::PROC_PIDTBSDINFO, 1, (&mut info as *mut libc::proc_bsdinfo).cast(), size as i32) };
                if got != size as i32 || info.pbi_pid != pid as u32 || info.pbi_pgid != leader || info.pbi_uid != unsafe { libc::getuid() }
                    || (info.pbi_pid == leader && info.pbi_ppid != std::process::id()) || info.pbi_start_tvsec == 0 {
                    return Err(io::Error::other("owned group member could not be verified"));
                }
                rows.push((info.pbi_pid, info.pbi_status, info.pbi_uid, info.pbi_start_tvsec, info.pbi_start_tvusec));
            }
            rows.sort_unstable();
            Ok(rows)
        }
        let first = snapshot(leader)?;
        let second = snapshot(leader)?;
        if first != second { return Err(io::Error::other("owned group changed during verification")); }
        Ok(first.iter().all(|row| row.1 == libc::SZOMB))
    }
}


#[cfg(windows)]
mod platform {
    use super::*;
    use std::ffi::{c_void, OsStr};
    use std::fs::File;
    use std::os::windows::ffi::OsStrExt;
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::os::windows::process::ExitStatusExt;
    use std::ptr;
    use windows_sys::Win32::Foundation::{DuplicateHandle, HANDLE, HANDLE_FLAG_INHERIT, SetHandleInformation, WAIT_OBJECT_0, WAIT_TIMEOUT};
    use windows_sys::Win32::Security::SECURITY_ATTRIBUTES;
    use windows_sys::Win32::System::JobObjects::{CreateJobObjectW, SetInformationJobObject, TerminateJobObject,
        JobObjectExtendedLimitInformation, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE};
    use windows_sys::Win32::System::Pipes::CreatePipe;
    use windows_sys::Win32::System::Threading::{CreateProcessW, DeleteProcThreadAttributeList, GetExitCodeProcess,
        GetCurrentProcess, InitializeProcThreadAttributeList, UpdateProcThreadAttribute, WaitForSingleObject, CREATE_UNICODE_ENVIRONMENT,
        EXTENDED_STARTUPINFO_PRESENT, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, PROC_THREAD_ATTRIBUTE_JOB_LIST,
        PROCESS_INFORMATION, STARTF_USESTDHANDLES, STARTUPINFOEXW};

    pub(super) struct Platform {
        process: OwnedHandle, job: OwnedHandle, pid: u32,
        stdin: Option<File>, stdout: Option<File>, stderr: Option<File>,
    }

    fn wide(value: &OsStr) -> io::Result<Vec<u16>> {
        let result: Vec<_> = value.encode_wide().collect();
        if result.contains(&0) { return Err(io::Error::new(io::ErrorKind::InvalidInput, "NUL in process input")); }
        Ok(result)
    }

    fn quote(value: &OsStr, out: &mut Vec<u16>) -> io::Result<()> {
        out.push(b'"' as u16);
        let mut slashes = 0;
        for c in wide(value)? {
            if c == b'\\' as u16 { slashes += 1; continue; }
            if c == b'"' as u16 {
                out.extend(std::iter::repeat(b'\\' as u16).take(slashes * 2 + 1));
            } else {
                out.extend(std::iter::repeat(b'\\' as u16).take(slashes));
            }
            slashes = 0;
            out.push(c);
        }
        out.extend(std::iter::repeat(b'\\' as u16).take(slashes * 2));
        out.push(b'"' as u16);
        Ok(())
    }

    fn environment(spec: &Launch) -> io::Result<Vec<u16>> {
        let mut entries = std::collections::BTreeMap::<String, (OsString, OsString)>::new();
        for (key, value) in &spec.env {
            let key_wide = wide(key)?;
            if key_wide.is_empty() || key_wide.iter().skip(1).any(|c| *c == b'=' as u16) {
                return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid environment name"));
            }
            let normalized = key.to_string_lossy().to_uppercase();
            if let Some(value) = value { entries.insert(normalized, (key.clone(), value.clone())); }
            else { entries.remove(&normalized); }
        }
        let mut result = Vec::new();
        for (_, (key, value)) in entries {
            result.extend(wide(&key)?); result.push(b'=' as u16); result.extend(wide(&value)?); result.push(0);
        }
        if result.is_empty() { result.push(0); }
        result.push(0);
        Ok(result)
    }

    fn make_pipe(parent_reads: bool) -> io::Result<(OwnedHandle, OwnedHandle)> {
        let attributes = SECURITY_ATTRIBUTES { nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: ptr::null_mut(), bInheritHandle: 1 };
        let (mut read, mut write): (HANDLE, HANDLE) = (ptr::null_mut(), ptr::null_mut());
        // SAFETY: both output pointers and security attributes are valid.
        if unsafe { CreatePipe(&mut read, &mut write, &attributes, 0) } == 0 { return Err(io::Error::last_os_error()); }
        // SAFETY: CreatePipe returned two distinct owned handles.
        let (read, write) = unsafe { (OwnedHandle::from_raw_handle(read), OwnedHandle::from_raw_handle(write)) };
        let (parent, child) = if parent_reads { (read, write) } else { (write, read) };
        // SAFETY: parent is a valid pipe handle.
        if unsafe { SetHandleInformation(parent.as_raw_handle(), HANDLE_FLAG_INHERIT, 0) } == 0 { return Err(io::Error::last_os_error()); }
        Ok((parent, child))
    }

    struct Attributes(*mut c_void);
    impl Drop for Attributes {
        fn drop(&mut self) { unsafe { DeleteProcThreadAttributeList(self.0); } }
    }

    pub(super) fn spawn(spec: Launch) -> io::Result<Platform> {
        let mut program = wide(&spec.program)?; program.push(0);
        let mut command = Vec::new(); quote(&spec.program, &mut command)?;
        for arg in &spec.args { command.push(b' ' as u16); quote(arg, &mut command)?; }
        command.push(0);
        let cwd = spec.cwd.as_ref().map(|p| wide(p.as_os_str()).map(|mut s| { s.push(0); s })).transpose()?;
        let environment = environment(&spec)?;
        // SAFETY: null attributes and name create an unnamed, non-inheritable job.
        let raw_job = unsafe { CreateJobObjectW(ptr::null(), ptr::null()) };
        if raw_job.is_null() { return Err(io::Error::last_os_error()); }
        // SAFETY: CreateJobObjectW returned an owned handle.
        let job = unsafe { OwnedHandle::from_raw_handle(raw_job) };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        if unsafe { SetInformationJobObject(raw_job, JobObjectExtendedLimitInformation, (&limits as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(), std::mem::size_of_val(&limits) as u32) } == 0 {
            return Err(io::Error::last_os_error());
        }
        let pipes = if spec.no_stdio { None } else {
            Some((make_pipe(false)?, make_pipe(true)?, make_pipe(true)?))
        };
        let handles = pipes.as_ref().map(|(stdin, stdout, stderr)|
            [stdin.1.as_raw_handle(), stdout.1.as_raw_handle(), stderr.1.as_raw_handle()]);
        let jobs = [job.as_raw_handle()];
        let mut size = 0usize;
        // SAFETY: the first call obtains required storage size.
        unsafe { InitializeProcThreadAttributeList(ptr::null_mut(), if handles.is_some() { 2 } else { 1 }, 0, &mut size); }
        if size == 0 { return Err(io::Error::last_os_error()); }
        let mut buffer = vec![0usize; (size + std::mem::size_of::<usize>() - 1) / std::mem::size_of::<usize>()];
        let raw = buffer.as_mut_ptr().cast();
        // SAFETY: the buffer is pointer-aligned and has at least size bytes.
        if unsafe { InitializeProcThreadAttributeList(raw, if handles.is_some() { 2 } else { 1 }, 0, &mut size) } == 0 { return Err(io::Error::last_os_error()); }
        let attributes = Attributes(raw);
        // SAFETY: arrays and list remain alive through CreateProcessW.
        if unsafe { UpdateProcThreadAttribute(raw, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST as usize, jobs.as_ptr().cast(), std::mem::size_of_val(&jobs), ptr::null_mut(), ptr::null()) } == 0 {
            return Err(io::Error::last_os_error());
        }
        if let Some(ref handles) = handles {
            if unsafe { UpdateProcThreadAttribute(raw, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST as usize, handles.as_ptr().cast(), std::mem::size_of_val(handles), ptr::null_mut(), ptr::null()) } == 0 {
                return Err(io::Error::last_os_error());
            }
        }
        let mut startup = STARTUPINFOEXW::default();
        startup.StartupInfo.cb = std::mem::size_of::<STARTUPINFOEXW>() as u32;
        if let Some(handles) = handles {
            startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
            startup.StartupInfo.hStdInput = handles[0]; startup.StartupInfo.hStdOutput = handles[1]; startup.StartupInfo.hStdError = handles[2];
        }
        startup.lpAttributeList = raw;
        let mut info = PROCESS_INFORMATION::default();
        // SAFETY: buffers and initialized attribute list remain valid for the call.
        let ok = unsafe { CreateProcessW(program.as_ptr(), command.as_mut_ptr(), ptr::null(), ptr::null(), if pipes.is_some() { 1 } else { 0 },
            spec.windows_flags | EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT, environment.as_ptr().cast(),
            cwd.as_ref().map_or(ptr::null(), |s| s.as_ptr()), &startup.StartupInfo, &mut info) };
        let failure = if ok == 0 { Some(io::Error::last_os_error()) } else { None };
        drop(attributes);
        if let Some(error) = failure { return Err(error); }
        // SAFETY: successful CreateProcessW returned two owned handles.
        let process = unsafe { OwnedHandle::from_raw_handle(info.hProcess) };
        let thread = unsafe { OwnedHandle::from_raw_handle(info.hThread) };
        drop(thread);
        let (stdin, stdout, stderr) = match pipes {
            Some((stdin, stdout, stderr)) => (Some(File::from(stdin.0)), Some(File::from(stdout.0)), Some(File::from(stderr.0))),
            None => (None, None, None),
        };
        Ok(Platform { process, job, pid: info.dwProcessId, stdin, stdout, stderr })
    }

    pub(super) fn duplicate_file_to_child(p: &Platform, file: &File, access: u32) -> io::Result<usize> {
        let mut target = ptr::null_mut();
        // SAFETY: both process handles and the input file are retained; output
        // is installed in this exact child and explicitly made non-inheritable.
        if unsafe { DuplicateHandle(GetCurrentProcess(), file.as_raw_handle(), p.process.as_raw_handle(), &mut target, access, 0, 0) } == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(target as usize)
    }
    pub(super) fn id(p: &Platform) -> u32 { p.pid }
    pub(super) fn stdin(p: &mut Platform) -> Option<Box<dyn Write + Send>> { p.stdin.take().map(|v| Box::new(v) as _) }
    pub(super) fn stdout(p: &mut Platform) -> Option<Box<dyn Read + Send>> { p.stdout.take().map(|v| Box::new(v) as _) }
    pub(super) fn stderr(p: &mut Platform) -> Option<Box<dyn Read + Send>> { p.stderr.take().map(|v| Box::new(v) as _) }
    pub(super) fn observe(p: &mut Platform) -> io::Result<Option<ExitStatus>> {
        match unsafe { WaitForSingleObject(p.process.as_raw_handle(), 0) } {
            WAIT_TIMEOUT => Ok(None),
            WAIT_OBJECT_0 => { let mut code = 0; if unsafe { GetExitCodeProcess(p.process.as_raw_handle(), &mut code) } == 0 { Err(io::Error::last_os_error()) } else { Ok(Some(ExitStatus::from_raw(code))) } },
            _ => Err(io::Error::last_os_error()),
        }
    }
    pub(super) fn stop(p: &mut Platform) -> io::Result<()> {
        if unsafe { TerminateJobObject(p.job.as_raw_handle(), 1) } == 0 { return Err(io::Error::last_os_error()); }
        Ok(())
    }
    pub(super) fn collect(p: &mut Platform) -> io::Result<ExitStatus> {
        if unsafe { WaitForSingleObject(p.process.as_raw_handle(), u32::MAX) } != WAIT_OBJECT_0 { return Err(io::Error::last_os_error()); }
        observe(p)?.ok_or_else(|| io::Error::other("owned process did not exit"))
    }
}

#[cfg(all(test, windows))]
mod capability_tests {
    use super::*;
    use std::os::windows::io::FromRawHandle;
    #[test]
    fn receive_file_handle() {
        if std::env::var_os("POOLHOUSE_TEST_FILE_HANDLE").is_none() { return; }
        let mut input = String::new(); std::io::stdin().read_to_string(&mut input).unwrap();
        let raw = input.parse::<usize>().unwrap();
        // SAFETY: the parent duplicated this handle into this test child.
        let mut file = unsafe { std::fs::File::from_raw_handle(raw as _) };
        let mut bytes = Vec::new(); file.read_to_end(&mut bytes).unwrap();
        std::io::stdout().write_all(&bytes).unwrap();
    }
    #[test]
    fn abandoning_the_last_transfer_marks_cleanup_running_atomically() {
        let custody = TransferCustody::default();
        custody.0.lock().unwrap().outstanding = 1;
        assert!(custody.abandon());
        assert_eq!(custody.status(), TransferStatus { outstanding: 0, cleanup: TransferCleanup::Running });
    }
    #[test]
    fn failed_capability_delivery_stops_only_the_owned_helper() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("input");
        std::fs::write(&path, b"capability").unwrap();
        let file = std::fs::File::open(&path).unwrap();
        let make = || {
            let mut launch = Launch::new(std::env::current_exe().unwrap()).cwd(temp.path()).args(["--exact", "owned_process::capability_tests::receive_file_handle", "--nocapture"]);
            launch.env.push(("POOLHOUSE_TEST_FILE_HANDLE".into(), Some("1".into())));
            OwnedProcess::spawn(launch).unwrap()
        };
        let mut bystander = make();
        let helper = std::sync::Arc::new(Mutex::new(make()));
        let mut transfer = PendingFileTransfer::begin(helper, &file, 0x8000_0000 | 0x0010_0000).unwrap();
        let custody = transfer.custody();
        assert_eq!(custody.status().outstanding, 1);
        assert!(transfer.abort_with(|_| Err(io::Error::other("injected"))).is_err());
        assert_eq!(custody.status().cleanup, TransferCleanup::Failed("injected".into()));
        assert!(!transfer.resolved);
        transfer.abort().unwrap();
        assert_eq!(custody.status(), TransferStatus { outstanding: 0, cleanup: TransferCleanup::Complete });
        assert!(!unresolved_transfers().lock().unwrap().iter().any(|(_, saved)| std::sync::Arc::ptr_eq(&saved.0, &custody.0)));
        assert!(bystander.try_wait().unwrap().is_none());
        bystander.cancel().unwrap();
    }
    #[test]
    fn transfers_only_the_open_file_into_the_owned_child() {
        let temp = tempfile::tempdir().unwrap();
        let path = temp.path().join("input");
        std::fs::write(&path, b"capability").unwrap();
        let file = std::fs::File::open(&path).unwrap();
        let mut launch = Launch::new(std::env::current_exe().unwrap()).cwd(temp.path()).args(["--exact", "owned_process::capability_tests::receive_file_handle", "--nocapture"]);
        launch.env.push(("POOLHOUSE_TEST_FILE_HANDLE".into(), Some("1".into())));
        let child = std::sync::Arc::new(Mutex::new(OwnedProcess::spawn(launch).unwrap()));
        let mut stdin = child.lock().unwrap().take_stdin().unwrap();
        let mut stdout = child.lock().unwrap().take_stdout().unwrap();
        let pending = PendingFileTransfer::begin(child.clone(), &file, 0x8000_0000 | 0x0010_0000).unwrap();
        stdin.write_all(pending.remote_handle().to_string().as_bytes()).unwrap(); drop(stdin);
        let mut output = Vec::new(); stdout.read_to_end(&mut output).unwrap();
        unsafe { pending.acknowledge_unverified().unwrap(); }
        assert!(child.lock().unwrap().wait().unwrap().success());
        assert!(output.windows(b"capability".len()).any(|part| part == b"capability"));
    }
}
