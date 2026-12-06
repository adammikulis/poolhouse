//! Retained executor, its cooperative cancellation channel and the group it owns.
//!
//! The executor is started as the leader of a process group of its own (a Job object on Windows), so that this node can end the executor and
//! what the executor left in that group without naming a process by number: the group is the one handle. A process of the run that left the group
//! on its own (POSIX `setsid`) is not in it; the executor ends the run's own group before it exits and says when something got away
//! (docs/test-farm.md, "What a run cannot do to the device").

use std::io::{self, Write};
use std::process::{Child, ChildStdin, Command, ExitStatus, Stdio};
use std::time::{Duration, Instant};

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
        Ok(Self { child, control: Some(control), #[cfg(windows)] job })
    }

    /// Request cancellation through the retained executor's pipe.
    pub fn cancel(&mut self) -> io::Result<()> {
        if let Some(mut control) = self.control.take() { control.write_all(b"cancel\n")?; }
        Ok(())
    }

    pub fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> { self.child.try_wait() }

    /// End the executor and everything in its group (its Job), and wait for the executor itself, which this handle alone reaps.
    pub fn kill_group(&mut self) -> io::Result<()> {
        #[cfg(unix)]
        {
            // The executor leads the group, so its process number is the group's, and the system does not give that number to another process while a
            // member of the group lives: signalling it after the executor ended reaches what it left and nothing else.
            signal_group(self.child.id() as i32, libc::SIGKILL)?;
        }
        #[cfg(windows)]
        self.job.terminate()?;
        self.child.wait().map(|_| ())
    }

    /// Whether nothing of the executor's group is left: no member on POSIX (a group of zombies counts as left until their parent reaps them), no
    /// active process in the Job on Windows. Waits up to ``within`` for what was just signalled to go.
    pub fn group_gone(&mut self, within: Duration) -> bool {
        let until = Instant::now() + within;
        loop {
            #[cfg(unix)]
            let gone = group_empty(self.child.id() as i32);
            #[cfg(windows)]
            let gone = self.job.active() == Some(0);
            if gone { return true; }
            if Instant::now() >= until { return false; }
            std::thread::sleep(Duration::from_millis(20));
        }
    }
}

#[cfg(unix)]
fn signal_group(group: i32, signal: i32) -> io::Result<()> {
    // SAFETY: `killpg` takes two integers and reads no memory of ours.
    if unsafe { libc::killpg(group, signal) } == 0 { return Ok(()); }
    let error = io::Error::last_os_error();
    if error.raw_os_error() == Some(libc::ESRCH) { Ok(()) } else { Err(error) }
}

#[cfg(unix)]
fn group_empty(group: i32) -> bool {
    // SAFETY: as above; signal 0 only asks whether a member exists.
    unsafe { libc::killpg(group, 0) != 0 && io::Error::last_os_error().raw_os_error() == Some(libc::ESRCH) }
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
        assert!(run.try_wait().unwrap().is_none(), "the executor is hung");
        assert!(!run.group_gone(Duration::from_millis(50)), "its group holds it and a child");
        run.kill_group().unwrap();
        assert!(run.group_gone(Duration::from_secs(5)), "nothing of the group is left");
        let alive = bystander.try_wait().unwrap().is_none();
        bystander.kill().unwrap();
        bystander.wait().unwrap();
        assert!(alive, "an unrelated process was signalled");
    }

    #[test]
    fn the_memory_cap_is_half_of_what_the_device_has() {
        assert_eq!(memory_cap(16 << 30), 8 << 30);
    }
}
