//! Retained executor, its cooperative cancellation channel and the group it owns.
//!
//! The executor is started as the leader of a process group of its own (on Windows, the process tree the node owns), so that this node can end the executor and
//! what the executor left in that group without naming a process by number: the group is the one handle. A process of the run that left the group
//! on its own (POSIX `setsid`) is not in it; the executor ends the run's own group before it exits and says when something got away
//! (docs/test-farm.md, "What a run cannot do to the device").
//!
//! A process number is signalled or looked at only while a process of ours holds it: the executor's (a child of this node, kept as a zombie
//! until the end has been judged, never reaped first) and the run's (a child of the executor, which holds it while the executor lives). What
//! is left of a group is judged from the list of its members taken while that holds, never by asking about a number after it was let go.

use std::io::{self, Write};
use std::path::Path;
use std::process::{Child, ChildStdin, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

/// What the executor writes in the job folder once its run exists: the process group of the run, which the executor started in a session of its
/// own (`starting` first, then the group), and deletes when the run is reaped. The node reads it only to end that group when it has to end the
/// executor by force, and only after it has shown that the number is the executor's own child (`run_leader`).
pub const RUN_GROUP: &str = "run.group";

/// How many processes an executor and everything it starts may have at once. A run of this repository's runner with a worker for every core of a
/// large machine starts a few hundred; macOS refuses a user more than 2,666 (`kern.maxprocperuid`) and Windows has no per-user count, so a run
/// that starts more than this is a runaway (a fork loop), not a test.
pub const MOST_PROCESSES: u32 = 1024;

/// What the Job of a Windows executor may hold: the whole device memory is no one run's to take, half of it is.
#[cfg(any(windows, test))]
pub fn memory_cap(physical: u64) -> u64 { physical / 2 }

/// A shard executor, the control pipe connected to it and the group (Job) that holds it and what it starts.
pub struct OwnedExecutor {
    child: Child,
    control: Option<ChildStdin>,
    /// The executor was reaped: its number no longer names its group, so nothing is signalled or asked by it.
    reaped: bool,
    status: Option<ExitStatus>,
    /// The run's group was ended and seen to hold nothing alive: not asked again.
    run_gone: bool,
    /// The run's group, as the last look found it, is not known to this node, or what is said of it is no run of this executor's: nothing says the run
    /// is gone. Asked again every time, so a file that is gone a moment later (the executor deleting it) resolves.
    unproven: bool,
    /// Whether the executor was still going when it was first ended (so it is the node that ended it), once known.
    forced: Option<bool>,
    #[cfg(windows)]
    job: win::Job,
}

impl OwnedExecutor {
    pub fn spawn(command: &mut Command) -> io::Result<Self> {
        command.stdin(Stdio::piped());
        #[cfg(unix)]
        std::os::unix::process::CommandExt::process_group(command, 0);
        let mut child = command.spawn()?;
        #[cfg(windows)]
        let job = match win::Job::holding(&child) {
            Ok(job) => job,
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(e);
            }
        };
        let control = match child.stdin.take() {
            Some(control) => control,
            None => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(io::Error::other("executor control unavailable"));
            }
        };
        Ok(Self { child, control: Some(control), reaped: false, status: None, run_gone: false, unproven: false, forced: None, #[cfg(windows)] job })
    }

    /// Request cancellation through the retained executor's pipe.
    pub fn cancel(&mut self) -> io::Result<()> {
        if let Some(mut control) = self.control.take() { control.write_all(b"cancel\n")?; }
        Ok(())
    }

    /// Whether the executor has ended, WITHOUT reaping it on POSIX (`waitid` with `WNOWAIT`): an ended executor stays a zombie until `end_all` or
    /// `try_wait` reaps it, so its number, which is its group's, is not given to another process while the node still means to look at the group.
    pub fn exited(&mut self) -> io::Result<bool> {
        if self.reaped { return Ok(true); }
        #[cfg(unix)]
        {
            let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
            // SAFETY: `info` is a zeroed structure of the type `waitid` fills; the pid is this handle's own child.
            let rc = unsafe { libc::waitid(libc::P_PID, self.child.id() as libc::id_t, &mut info, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) };
            if rc != 0 { return Err(io::Error::last_os_error()); }
            #[cfg(any(target_os = "linux", target_os = "android"))]
            // SAFETY: the structure was filled by `waitid`.
            let seen = unsafe { info.si_pid() };
            #[cfg(not(any(target_os = "linux", target_os = "android")))]
            let seen = info.si_pid;
            Ok(seen != 0)
        }
        #[cfg(not(unix))]
        self.try_wait().map(|status| status.is_some())
    }

    /// Reaps the executor when it has ended.
    pub fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> {
        let status = self.child.try_wait()?;
        if status.is_some() {
            self.reaped = true;
            self.status = status;
        }
        Ok(status)
    }

    /// The executor's process number (it names the folders the executor makes in the temporary folders).
    pub fn pid(&self) -> u32 { self.child.id() }

    /// The exit code of the executor, once it was reaped.
    pub fn code(&self) -> Option<i32> { self.status.and_then(|status| status.code()) }

    /// End the run and the executor, and say whether everything is gone, within ``within``. The run's own session (a child of the executor, which holds
    /// its number while the executor lives) is signalled first, only if it passes `run_leader`, and waited for until it holds nothing alive; then the
    /// executor's group (its leader is this node's own child, an unreaped zombie or alive, so its number is held), the same way. Only then is the
    /// executor reaped. `true` is said only when what was signalled held nothing alive when its members were listed, and no group was left unknown:
    /// when it is `false` the executor is still not reaped (its number stays ours) and this may be called again. A reaped executor is not looked at.
    pub fn end_all(&mut self, dir: &Path, within: Duration) -> bool {
        if self.reaped { return !self.unproven; }
        if self.forced.is_none() {
            self.forced = Some(!self.exited().unwrap_or(false));
        }
        let until = Instant::now() + within;
        #[cfg(unix)]
        {
            if !self.run_gone {
                self.unproven = false;
                match self.run_leader(dir) {
                    RunEnd::None => self.run_gone = true,
                    RunEnd::Unproven => self.unproven = true,
                    RunEnd::Unknown => {}
                    RunEnd::Signalled(group) => self.run_gone = wait_for_none_alive(group, until),
                }
            }
            let executor = self.child.id() as i32;
            let _ = signal_group(executor, libc::SIGKILL);
            let gone = wait_for_none_alive(executor, until);
            if !(gone && self.run_gone && !self.unproven) { return false; }
        }
        #[cfg(windows)]
        {
            let _ = dir;
            let _ = self.job.terminate();
            while self.job.active() != Some(0) {
                if Instant::now() >= until { return false; }
                std::thread::sleep(Duration::from_millis(20));
            }
        }
        match self.child.wait() {
            Ok(status) => {
                self.reaped = true;
                self.status = Some(status);
                true
            }
            Err(_) => false,
        }
    }

    /// The run's group, if the job folder names one that is this executor's own child leading a session of its own: its parent is the executor, it
    /// belongs to this user, and it began after the executor did. A number that is none of that (another process's, one the executor reaped and the system
    /// gave away, whatever a file says) is never signalled, and a run whose group is not shown is not called gone.
    #[cfg(unix)]
    fn run_leader(&mut self, dir: &Path) -> RunEnd {
        let group = match read_run_group(dir) {
            RunGroup::None => return RunEnd::None,
            // `starting` with an executor that ended by itself: it ended its own run before it went (the file is deleted when the run is reaped, and
            // by the executor's `finally` when it never began one), so no run is left to end. With an executor this node had to end, a run whose group
            // is not said cannot be shown gone.
            RunGroup::Unknown if self.forced == Some(false) => return RunEnd::None,
            RunGroup::Unknown => return RunEnd::Unproven,
            RunGroup::Is(group) => group,
        };
        let executor = self.child.id() as i32;
        // SAFETY: plain system calls with integers.
        let (mine, ours) = unsafe { (libc::getpgrp(), libc::getuid()) };
        if group <= 1 || group == mine || group == executor {
            return RunEnd::Unproven; // 0, a negative number, init's, this node's own group or the executor's: no run's
        }
        let began = facts(executor).map_or(u64::MAX, |facts| facts.started);
        match facts(group) {
            Some(leader) => {
                // SAFETY: as above.
                let leads = unsafe { libc::getpgid(group) == group && libc::getsid(group) == group };
                if leader.ppid != executor || leader.uid != ours || leader.started < began || !leads {
                    return RunEnd::Unproven;
                }
            }
            None => {
                // No live process leads it: the run's leader ended (and was reaped), and what it started may still be in its session. List the group: nothing
                // alive in it is a run that is gone; a process of ours that began after the executor and is in that session is what the run left; a group of
                // anyone else's, or a number no group has, is not shown to be this executor's run.
                let Some(all) = members(group) else { return RunEnd::Unknown };
                let alive: Vec<i32> = all.iter().filter(|(_, zombie)| !*zombie).map(|(pid, _)| *pid).collect();
                if all.is_empty() {
                    return RunEnd::Unproven;
                }
                if alive.is_empty() {
                    return RunEnd::None;
                }
                // SAFETY: as above.
                let ours_only = alive.iter().all(|pid| unsafe { libc::getsid(*pid) } == group && facts(*pid).is_some_and(|f| f.uid == ours && f.started >= began));
                if !ours_only {
                    return RunEnd::Unproven;
                }
            }
        }
        match signal_group(group, libc::SIGKILL) {
            Ok(()) => RunEnd::Signalled(group),
            Err(_) => RunEnd::Unproven,
        }
    }
}

#[cfg(unix)]
enum RunEnd {
    /// No run, or one that ended and whose number is free.
    None,
    /// The run's group was signalled; wait for what it held.
    Signalled(i32),
    /// Something is said of a run that is not shown to be this executor's.
    Unproven,
    /// The system's process list could not be read just now: neither alive nor gone is known, and this is asked again.
    Unknown,
}

/// What the job folder says of the run's group.
#[cfg(unix)]
enum RunGroup {
    /// Nothing: the executor never began a run, or deleted the file when it reaped the run.
    None,
    /// A run began and its group is not said (the executor says `starting` first), or what is said is no group.
    Unknown,
    Is(i32),
}

#[cfg(unix)]
fn read_run_group(dir: &Path) -> RunGroup {
    use std::io::Read;
    let Ok(file) = std::fs::File::open(dir.join(RUN_GROUP)) else { return RunGroup::None };
    let mut text = String::new();
    if file.take(24).read_to_string(&mut text).is_err() { return RunGroup::Unknown; }
    text.trim().parse().map_or(RunGroup::Unknown, RunGroup::Is)
}

/// What the system says of a process: its parent, its user and when it began (microseconds since the epoch on macOS, clock ticks since boot on Linux:
/// only compared between processes of one machine).
#[cfg(unix)]
struct Facts {
    ppid: i32,
    uid: u32,
    started: u64,
}

#[cfg(target_os = "macos")]
fn facts(pid: i32) -> Option<Facts> {
    // SAFETY: `proc_pidinfo` fills the zeroed structure it is given, of the size it is told.
    let mut info: libc::proc_bsdinfo = unsafe { std::mem::zeroed() };
    let size = std::mem::size_of::<libc::proc_bsdinfo>() as libc::c_int;
    let got = unsafe { libc::proc_pidinfo(pid, libc::PROC_PIDTBSDINFO, 0, std::ptr::addr_of_mut!(info).cast(), size) };
    (got == size).then(|| Facts { ppid: info.pbi_ppid as i32, uid: info.pbi_uid, started: info.pbi_start_tvsec * 1_000_000 + info.pbi_start_tvusec })
}

#[cfg(any(target_os = "linux", target_os = "android"))]
fn facts(pid: i32) -> Option<Facts> {
    use std::os::unix::fs::MetadataExt;
    let stat = std::fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let rest = stat.get(stat.rfind(')')? + 2..)?; // after the command name, which may hold spaces and brackets
    let fields: Vec<&str> = rest.split(' ').collect();
    Some(Facts { ppid: fields.get(1)?.parse().ok()?, uid: std::fs::metadata(format!("/proc/{pid}")).ok()?.uid(), started: fields.get(19)?.parse().ok()? })
}

#[cfg(all(unix, not(any(target_os = "macos", target_os = "linux", target_os = "android"))))]
fn facts(_pid: i32) -> Option<Facts> { None }

/// The processes of group ``group`` and whether each is a zombie, from the system's process list; None when it cannot be read. macOS is asked
/// directly: its `ps` is setuid, and a node under a sandbox is refused every setuid program.
#[cfg(target_os = "macos")]
fn members(group: i32) -> Option<Vec<(i32, bool)>> {
    // SAFETY: the call writes no more than the size it is told into the slots it is given.
    members_with(|slots| unsafe { libc::proc_listpgrppids(group, slots.as_mut_ptr().cast(), std::mem::size_of_val(slots) as libc::c_int) })
}

/// `members` of the numbers ``list`` writes into the slots it is given, answering how many it wrote.
#[cfg(target_os = "macos")]
fn members_with(mut list: impl FnMut(&mut [i32]) -> libc::c_int) -> Option<Vec<(i32, bool)>> {
    let mut slots = vec![0i32; 64];
    let listed = loop {
        // SAFETY: this thread's own errno. A refused list answers 0, as an empty group does, and says why only there.
        unsafe { *libc::__error() = 0 };
        let got = list(&mut slots);
        if got <= 0 && io::Error::last_os_error().raw_os_error() != Some(0) { return None; }
        let got = usize::try_from(got).unwrap_or(0);
        if got < slots.len() { break got; }
        slots.resize(slots.len() * 2, 0); // full: there may be more
    };
    Some(slots[..listed].iter().filter_map(|&pid| {
        // SAFETY: as in `facts`; the 1 asks about a zombie too.
        let mut info: libc::proc_bsdinfo = unsafe { std::mem::zeroed() };
        let size = std::mem::size_of::<libc::proc_bsdinfo>() as libc::c_int;
        let got = unsafe { libc::proc_pidinfo(pid, libc::PROC_PIDTBSDINFO, 1, std::ptr::addr_of_mut!(info).cast(), size) };
        if got == size { return Some((pid, info.pbi_status == libc::SZOMB)); }
        // One that ended since it was listed is not there; one that may not be asked about (another user's) is not shown to be a zombie.
        (io::Error::last_os_error().raw_os_error() != Some(libc::ESRCH)).then_some((pid, false))
    }).collect())
}

#[cfg(all(unix, not(target_os = "macos")))]
fn members(group: i32) -> Option<Vec<(i32, bool)>> {
    members_with("ps", group)
}

#[cfg(all(unix, not(target_os = "macos")))]
fn members_with(program: &str, group: i32) -> Option<Vec<(i32, bool)>> {
    let out = Command::new(program).args(["-A", "-o", "pid=,pgid=,stat="]).stdin(Stdio::null()).stderr(Stdio::null()).output().ok()?;
    if !out.status.success() { return None; }
    Some(String::from_utf8_lossy(&out.stdout).lines().filter_map(|line| {
        let mut words = line.split_whitespace();
        let (pid, pgid, state) = (words.next()?.parse::<i32>().ok()?, words.next()?.parse::<i32>().ok()?, words.next()?);
        (pgid == group).then(|| (pid, state.starts_with('Z')))
    }).collect())
}

/// Waits until every member of ``group`` that is left is a zombie (nothing runs in it), looking while a process of ours holds its number.
#[cfg(unix)]
fn wait_for_none_alive(group: i32, until: Instant) -> bool {
    let mut pause = Duration::from_millis(50);
    loop {
        if members(group).is_some_and(|all| all.iter().all(|(_, zombie)| *zombie)) { return true; }
        if Instant::now() >= until { return false; }
        // Asked again a little later each time, so a list that cannot be read is not hammered.
        std::thread::sleep(pause.min(until.saturating_duration_since(Instant::now())));
        pause = (pause * 2).min(Duration::from_secs(1));
    }
}

#[cfg(unix)]
fn signal_group(group: i32, signal: i32) -> io::Result<()> {
    // SAFETY: `killpg` takes two integers and reads no memory of ours.
    if unsafe { libc::killpg(group, signal) } == 0 { return Ok(()); }
    let error = io::Error::last_os_error();
    // No such group: nothing to end. A group of this node's own children that answers `EPERM` is one that holds only zombies (macOS refuses a signal to
    // a zombie), which are ended already and gone once their parent reaps them: not a refusal of ours.
    if matches!(error.raw_os_error(), Some(libc::ESRCH | libc::EPERM)) { Ok(()) } else { Err(error) }
}

/// The memory of the device, for the cap of a Windows Job; what the device has is the source of the number.
#[cfg(windows)]
mod win {
    use std::io;
    use std::os::windows::io::AsRawHandle;
    use std::process::Child;

    use windows_sys::Win32::Foundation::{CloseHandle, HANDLE};
    use windows_sys::Win32::System::JobObjects::{AssignProcessToJobObject, CreateJobObjectW, JobObjectBasicAccountingInformation,
        JobObjectExtendedLimitInformation, QueryInformationJobObject, SetInformationJobObject, TerminateJobObject,
        JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
        JOB_OBJECT_LIMIT_JOB_MEMORY, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE};
    use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};

    /// A Job object that holds an executor, kills what it holds when this node lets go of it, and caps what a run may spend.
    pub struct Job(HANDLE);
    // SAFETY: a Job handle is a kernel object number; any thread may use it.
    unsafe impl Send for Job {}

    impl Job {
        /// The executor is assigned right after it starts: a process it starts in the moments before is outside the Job, which the executor's own
        /// start-up (a Python interpreter) does not do.
        pub fn holding(child: &Child) -> io::Result<Job> {
            // SAFETY: plain Win32 calls with handles this function made or the child's own, and a structure fully initialised before use.
            unsafe {
                let handle = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                if handle.is_null() { return Err(io::Error::last_os_error()); }
                let job = Job(handle);
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_JOB_MEMORY;
                info.BasicLimitInformation.ActiveProcessLimit = super::MOST_PROCESSES;
                info.JobMemoryLimit = super::memory_cap(physical()) as usize;
                if SetInformationJobObject(handle, JobObjectExtendedLimitInformation, std::ptr::addr_of!(info).cast(),
                    std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32) == 0 {
                    return Err(io::Error::last_os_error());
                }
                if AssignProcessToJobObject(handle, child.as_raw_handle()) == 0 { return Err(io::Error::last_os_error()); }
                Ok(job)
            }
        }

        pub fn terminate(&self) -> io::Result<()> {
            // SAFETY: the handle is this Job's own.
            if unsafe { TerminateJobObject(self.0, 1) } == 0 { Err(io::Error::last_os_error()) } else { Ok(()) }
        }

        /// How many processes the Job holds now.
        pub fn active(&self) -> Option<u32> {
            // SAFETY: the output structure is zeroed and sized as the call states.
            unsafe {
                let mut info: JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = std::mem::zeroed();
                let ok = QueryInformationJobObject(self.0, JobObjectBasicAccountingInformation, std::ptr::addr_of_mut!(info).cast(),
                    std::mem::size_of::<JOBOBJECT_BASIC_ACCOUNTING_INFORMATION>() as u32, std::ptr::null_mut());
                (ok != 0).then_some(info.ActiveProcesses)
            }
        }
    }

    impl Drop for Job {
        fn drop(&mut self) {
            // SAFETY: closing the handle this Job owns; KILL_ON_JOB_CLOSE ends what it still holds.
            unsafe { CloseHandle(self.0) };
        }
    }

    fn physical() -> u64 {
        // SAFETY: the structure is zeroed with its length set, as the call requires.
        unsafe {
            let mut status: MEMORYSTATUSEX = std::mem::zeroed();
            status.dwLength = std::mem::size_of::<MEMORYSTATUSEX>() as u32;
            if GlobalMemoryStatusEx(&mut status) == 0 { 0 } else { status.ullTotalPhys }
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;
    use std::process::Stdio;
    use std::time::{Duration, Instant};

    fn alive(pid: i32) -> bool {
        // SAFETY: signal 0 only asks whether the process exists.
        unsafe { libc::kill(pid, 0) == 0 }
    }

    #[test]
    fn cancellation_uses_the_owned_control_channel_and_leaves_a_bystander_alive() {
        let mut bystander = Command::new("/bin/sleep").arg("30").spawn().unwrap();
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "IFS= read -r line; test \"$line\" = cancel"]).stdin(Stdio::piped());
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        run.cancel().unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        let status = loop {
            if let Some(status) = run.try_wait().unwrap() { break status; }
            assert!(Instant::now() < deadline, "owned executor did not observe cancellation");
            std::thread::sleep(Duration::from_millis(10));
        };
        let alive = bystander.try_wait().unwrap().is_none();
        bystander.kill().unwrap();
        bystander.wait().unwrap();
        assert!(status.success());
        assert!(alive, "an unrelated process was signalled");
    }

    #[test]
    fn a_hung_executor_and_what_it_started_in_its_group_are_ended_and_a_bystander_is_not() {
        let mut bystander = Command::new("/bin/sleep").arg("30").spawn().unwrap();
        // Ignores the cancel byte (never reads its control pipe) and holds a child in its group.
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "sleep 300 & sleep 300"]);
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        run.cancel().unwrap();
        std::thread::sleep(Duration::from_millis(300));
        assert!(!run.exited().unwrap(), "the executor is hung");
        let nowhere = tempfile::tempdir().unwrap();
        assert!(run.end_all(nowhere.path(), Duration::from_secs(10)), "the executor and its child are ended and judged gone");
        assert!(run.code().is_some() || run.reaped, "and the executor is reaped after that");
        assert!(alive(bystander.id() as i32), "an unrelated process was signalled");
        bystander.kill().unwrap();
        bystander.wait().unwrap();
    }

    #[test]
    fn an_ended_executor_is_seen_without_being_reaped_and_its_group_is_judged_before_its_number_is_let_go() {
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "sleep 300 & exit 0"]);
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !run.exited().unwrap() {
            assert!(Instant::now() < deadline, "the executor did not end");
            std::thread::sleep(Duration::from_millis(10));
        }
        let number = run.child.id() as i32;
        assert!(alive(number), "the ended executor was reaped by looking at it: its number could be given away");
        let nowhere = tempfile::tempdir().unwrap();
        // The straggler it left is ended and the group judged while the executor is still unreaped; the reaping is the last thing that is done.
        assert!(run.end_all(nowhere.path(), Duration::from_secs(10)));
        assert!(run.code().is_some(), "and reaped by the same call, with its exit code");
        assert!(!alive(number) || members(number).is_none_or(|all| all.iter().all(|(_, zombie)| *zombie)), "nothing of the group is left alive");
    }

    /// A process of another group, in a session of its own, the way a run is: not a child of the executor.
    fn bystander_in_its_own_session() -> std::process::Child {
        let mut command = Command::new("/bin/sleep");
        command.arg("419");
        // SAFETY: `setsid` takes no argument and touches nothing of the parent's memory; it runs in the child between fork and exec.
        unsafe { std::os::unix::process::CommandExt::pre_exec(&mut command, || { libc::setsid(); Ok(()) }) };
        command.spawn().unwrap()
    }

    #[test]
    fn a_run_group_that_names_a_bystanders_session_is_never_signalled_and_the_shard_is_not_called_gone() {
        let mut bystander = bystander_in_its_own_session();
        let number = bystander.id() as i32;
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join(RUN_GROUP), number.to_string()).unwrap();
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "sleep 300"]);
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        let gone = run.end_all(dir.path(), Duration::from_millis(800));
        let spared = alive(number);
        bystander.kill().unwrap();
        bystander.wait().unwrap();
        assert!(spared, "a session leader that is not the executor's child was killed because a file named it");
        assert!(!gone, "a run group that is not shown to be the executor's is not called gone");
        assert!(run.end_all(tempfile::tempdir().unwrap().path(), Duration::from_secs(5)) || !run.reaped);
    }

    #[test]
    fn the_run_of_the_executor_itself_is_signalled_and_a_stale_file_that_names_a_freed_number_is_not() {
        // A real run: a session leader that is the executor's own child, said in the job folder as the executor does.
        let dir = tempfile::tempdir().unwrap();
        let script = "import os, subprocess, sys, time\nrun = subprocess.Popen(['sleep', '421'], start_new_session=True)\nopen(os.path.join(sys.argv[1], 'run.group'), 'w').write(str(run.pid))\ntime.sleep(300)\n";
        let mut command = Command::new("python3");
        command.args(["-c", script]).arg(dir.path());
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        let until = Instant::now() + Duration::from_secs(20);
        let group = loop {
            if let Some(group) = std::fs::read_to_string(dir.path().join(RUN_GROUP)).ok().and_then(|t| t.trim().parse::<i32>().ok()) { break group; }
            assert!(Instant::now() < until, "the run never started");
            std::thread::sleep(Duration::from_millis(20));
        };
        assert!(alive(group));
        assert!(run.end_all(dir.path(), Duration::from_secs(10)), "the run and the executor are ended and judged gone");
        let until = Instant::now() + Duration::from_secs(10);
        while alive(group) && Instant::now() < until { std::thread::sleep(Duration::from_millis(20)); }
        assert!(!alive(group), "the run's own session is gone");
    }

    #[test]
    fn an_executor_that_ended_by_itself_after_saying_starting_leaves_no_run_to_end() {
        // It said that a run was starting and then failed before it began one (a tree git refuses): nothing is left to end, and the end is reported at once.
        let dir = tempfile::tempdir().unwrap();
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "printf starting > \"$1/run.group\"; exit 70", "sh"]).arg(dir.path());
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        let until = Instant::now() + Duration::from_secs(5);
        while !run.exited().unwrap() {
            assert!(Instant::now() < until, "the executor did not end");
            std::thread::sleep(Duration::from_millis(10));
        }
        let began = Instant::now();
        assert!(run.end_all(dir.path(), Duration::from_secs(10)), "an executor that ended by itself with `starting` left behind was not resolved");
        assert!(began.elapsed() < Duration::from_secs(3), "and not at once: {:?}", began.elapsed());
        assert_eq!(run.code(), Some(70));
    }

    #[test]
    fn a_run_whose_leader_ended_but_whose_session_still_holds_a_process_is_ended_before_the_shard_is_called_gone() {
        // The run's leader exited and was reaped; what it started stays in its session. The executor says the group and hangs.
        let dir = tempfile::tempdir().unwrap();
        let script = "import os, subprocess, sys, time\nrun = subprocess.Popen(['sh', '-c', 'sleep 318 & sleep 0.3'], start_new_session=True)\nrun.wait()\nopen(os.path.join(sys.argv[1], 'run.group'), 'w').write(str(run.pid))\ntime.sleep(300)\n";
        let mut command = Command::new("python3");
        command.args(["-c", script]).arg(dir.path());
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        let until = Instant::now() + Duration::from_secs(20);
        let group = loop {
            if let Some(group) = std::fs::read_to_string(dir.path().join(RUN_GROUP)).ok().and_then(|t| t.trim().parse::<i32>().ok()) { break group; }
            assert!(Instant::now() < until, "the run never started");
            std::thread::sleep(Duration::from_millis(20));
        };
        let alive = |group: i32| members(group).is_some_and(|all| all.iter().any(|(_, zombie)| !*zombie));
        assert!(alive(group), "the sleeper is in the run's session");
        assert!(run.end_all(dir.path(), Duration::from_secs(10)), "the shard was not called gone");
        assert!(!alive(group), "the shard was called gone with a process of the run still alive in its session");
    }

    #[test]
    fn a_run_group_that_is_no_group_of_ours_is_never_called_gone() {
        let dir = tempfile::tempdir().unwrap();
        let mut command = Command::new("/bin/sh");
        command.args(["-c", "sleep 300"]);
        let mut run = OwnedExecutor::spawn(&mut command).unwrap();
        // SAFETY: a plain system call with no argument.
        let own = unsafe { libc::getpgrp() };
        for forged in [0, -5, 1, own, 2_000_000_000] {
            std::fs::write(dir.path().join(RUN_GROUP), forged.to_string()).unwrap();
            assert!(!run.end_all(dir.path(), Duration::from_millis(600)), "group {forged} was called gone: it is no run of this executor's");
        }
        std::fs::remove_file(dir.path().join(RUN_GROUP)).unwrap();
        assert!(run.end_all(dir.path(), Duration::from_secs(10)), "with the file gone, nothing is in the way");
    }

    #[test]
    fn a_process_list_that_cannot_be_read_is_not_taken_for_a_group_with_nothing_alive() {
        // SAFETY: a plain system call with no argument.
        let own = unsafe { libc::getpgrp() };
        #[cfg(target_os = "macos")]
        {
            // SAFETY: this thread's own errno, set as a refused call sets it.
            let refused = |_: &mut [i32]| { unsafe { *libc::__error() = libc::EPERM }; 0 };
            assert!(members_with(refused).is_none(), "a list that was not read is None, not empty");
            let me = std::process::id() as i32;
            let long = members_with(|slots| { let got = slots.len().min(100); slots[..got].fill(me); got as libc::c_int });
            assert_eq!(long.map(|all| all.len()), Some(100), "a list longer than the room first given is asked for again with more");
        }
        #[cfg(not(target_os = "macos"))]
        assert!(members_with("/nonexistent/ps", own).is_none(), "a list that was not read is None, not empty");
        assert!(members(own).is_some_and(|all| all.iter().any(|(pid, _)| *pid == std::process::id() as i32)), "and a list that was read has this process in its own group");
    }

    #[test]
    fn the_memory_cap_is_half_of_what_the_device_has() {
        assert_eq!(memory_cap(16 << 30), 8 << 30);
    }
}
