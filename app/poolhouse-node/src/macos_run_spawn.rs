//! Provisional sole-waiter child launcher. Descendants can escape a session.
use std::ffi::{CString, OsStr};
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::net::UnixStream;
use std::path::Path;

extern "C" { fn posix_spawn_file_actions_addfchdir_np(actions: *mut libc::posix_spawn_file_actions_t, fd: libc::c_int) -> libc::c_int; }
fn cstr(v: &OsStr) -> io::Result<CString> { CString::new(v.as_bytes()).map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "NUL in launch input")) }
fn checked(rc: i32) -> io::Result<()> { if rc == 0 { Ok(()) } else { Err(io::Error::from_raw_os_error(rc)) } }
struct Actions(libc::posix_spawn_file_actions_t);
impl Drop for Actions { fn drop(&mut self) { unsafe { libc::posix_spawn_file_actions_destroy(&mut self.0); } } }
struct Attr(libc::posix_spawnattr_t);
impl Drop for Attr { fn drop(&mut self) { unsafe { libc::posix_spawnattr_destroy(&mut self.0); } } }
/// Reset inherited SIGCHLD auto-reaping before the dedicated helper launches children.
///
/// # Safety
/// Only call at startup in a dedicated process that owns and waits for all its
/// children; this changes process-wide signal disposition.
pub unsafe fn initialize_sole_waiter() -> io::Result<()> {
    let mut action: libc::sigaction = std::mem::zeroed();
    action.sa_sigaction = libc::SIG_DFL;
    libc::sigemptyset(&mut action.sa_mask);
    if libc::sigaction(libc::SIGCHLD, &action, std::ptr::null_mut()) != 0 { return Err(io::Error::last_os_error()); }
    Ok(())
}
pub struct Run { pid: libc::pid_t, collected: bool, pub channel: UnixStream, pub stdin: UnixStream, pub stdout: UnixStream, pub stderr: UnixStream }
impl Run {
    /// Call only from a dedicated helper which is the sole waiter for this child.
    pub fn spawn(program: &Path, args: &[&str], cwd: &std::fs::File, env: &std::collections::BTreeMap<String, String>) -> io::Result<Self> {
        if !program.is_absolute() { return Err(io::Error::new(io::ErrorKind::InvalidInput, "absolute executable required")); }
        if !cwd.metadata()?.is_dir() { return Err(io::Error::new(io::ErrorKind::InvalidInput, "working directory handle required")); }
        let executable = cstr(program.as_os_str())?;
        // Hold a close-on-exec duplicate above fd 3 throughout the spawn actions.
        let cwd_fd = unsafe { libc::fcntl(cwd.as_raw_fd(), libc::F_DUPFD_CLOEXEC, 10) };
        if cwd_fd < 0 { return Err(io::Error::last_os_error()); }
        let cwd_fd = unsafe { OwnedFd::from_raw_fd(cwd_fd) };
        let mut argv = vec![executable.clone()];
        for arg in args { argv.push(cstr(OsStr::new(arg))?); }
        let mut pointers: Vec<_> = argv.iter().map(|a| a.as_ptr() as *mut libc::c_char).collect(); pointers.push(std::ptr::null_mut());
        let mut environment = Vec::with_capacity(env.len());
        for (key, value) in env {
            if key.is_empty() || key.contains('=') { return Err(io::Error::new(io::ErrorKind::InvalidInput, "invalid environment name")); }
            environment.push(CString::new(format!("{key}={value}")).map_err(|_| io::Error::new(io::ErrorKind::InvalidInput, "NUL in environment"))?);
        }
        let mut env: Vec<_> = environment.iter().map(|v| v.as_ptr() as *mut libc::c_char).collect();
        env.push(std::ptr::null_mut());
        let (stdin, child_in) = UnixStream::pair()?;
        let (stdout, child_out) = UnixStream::pair()?;
        let (stderr, child_err) = UnixStream::pair()?;
        let (channel, child_channel) = UnixStream::pair()?;
        // Duplicate above all destinations so actions cannot overwrite another source.
        let mut sources = Vec::new();
        for source in [&child_in, &child_out, &child_err, &child_channel] {
            let fd = unsafe { libc::fcntl(source.as_raw_fd(), libc::F_DUPFD_CLOEXEC, 10) };
            if fd < 0 { return Err(io::Error::last_os_error()); }
            sources.push(unsafe { OwnedFd::from_raw_fd(fd) });
        }
        unsafe {
            let mut raw_actions = std::mem::zeroed(); checked(libc::posix_spawn_file_actions_init(&mut raw_actions))?; let mut actions = Actions(raw_actions);
            for (target, source) in sources.iter().enumerate() { checked(libc::posix_spawn_file_actions_adddup2(&mut actions.0, source.as_raw_fd(), target as i32))?; }
            checked(posix_spawn_file_actions_addfchdir_np(&mut actions.0, cwd_fd.as_raw_fd()))?;
            let mut raw_attr = std::mem::zeroed(); checked(libc::posix_spawnattr_init(&mut raw_attr))?; let mut attr = Attr(raw_attr);
            const SETSID: libc::c_short = 0x0400;
            checked(libc::posix_spawnattr_setflags(&mut attr.0, SETSID | libc::POSIX_SPAWN_CLOEXEC_DEFAULT as i16))?;
            let mut pid = 0; checked(libc::posix_spawn(&mut pid, executable.as_ptr(), &actions.0, &attr.0, pointers.as_ptr(), env.as_ptr()))?;
            Ok(Self { pid, collected: false, channel, stdin, stdout, stderr })
        }
    }
    pub fn id(&self) -> u32 { self.pid as u32 }
    pub fn wait(&mut self) -> io::Result<i32> {
        if self.collected { return Err(io::Error::new(io::ErrorKind::InvalidInput, "already collected")); }
        let mut status = 0;
        loop { let rc = unsafe { libc::waitpid(self.pid, &mut status, 0) }; if rc == self.pid { self.collected = true; return Ok(status); } let e = io::Error::last_os_error(); if e.kind() != io::ErrorKind::Interrupted { return Err(e); } }
    }
    /// Observe and reap only this direct child; it says nothing about descendants.
    pub fn try_wait(&mut self) -> io::Result<Option<i32>> {
        if self.collected { return Err(io::Error::other("already collected")); }
        let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
        let rc = unsafe { libc::waitid(libc::P_PID, self.pid as u32, &mut info, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) };
        if rc != 0 { return Err(io::Error::last_os_error()); }
        if unsafe { info.si_pid() } == 0 { Ok(None) } else { self.wait().map(Some) }
    }
    /// Caller must retain or explicitly mark custody uncertain on timeout.
    pub fn cancel_bounded(&mut self, deadline: std::time::Instant) -> io::Result<i32> {
        if self.collected { return Err(io::Error::other("already collected")); }
        if unsafe { libc::kill(-self.pid, libc::SIGKILL) } < 0 { let e = io::Error::last_os_error(); if e.raw_os_error() != Some(libc::ESRCH) { return Err(e); } }
        loop {
            if let Some(status) = self.try_wait()? { return Ok(status); }
            if std::time::Instant::now() >= deadline { return Err(io::Error::new(io::ErrorKind::TimedOut, "direct child cleanup uncertain")); }
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
    }
    pub fn cancel(&mut self) -> io::Result<i32> {
        if self.collected { return Err(io::Error::new(io::ErrorKind::InvalidInput, "already collected")); }
        if unsafe { libc::kill(-self.pid, libc::SIGKILL) } < 0 { let e = io::Error::last_os_error(); if e.raw_os_error() != Some(libc::ESRCH) { return Err(e); } }
        self.wait()
    }
}
impl Drop for Run { fn drop(&mut self) { if !self.collected { let _ = self.cancel(); } } }
#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    #[test]
    fn channel_and_stdio_are_separate() {
        let mut run = Run::spawn(Path::new("/bin/sh"), &["-c", "read x <&3; printf 'reply:%s' \"$x\" >&3; echo stdout; echo stderr >&2"], &std::fs::File::open("/tmp").unwrap(), &Default::default()).unwrap();
        run.channel.write_all(b"hello\n").unwrap();
        let mut reply = String::new(); run.channel.read_to_string(&mut reply).unwrap();
        let mut stdout = String::new(); run.stdout.read_to_string(&mut stdout).unwrap();
        let mut stderr = String::new(); run.stderr.read_to_string(&mut stderr).unwrap();
        assert_eq!(reply, "reply:hello"); assert_eq!(stdout, "stdout\n"); assert_eq!(stderr, "stderr\n"); assert_eq!(run.wait().unwrap(), 0);
    }
    #[test]
    fn spawn_failure_is_reported() { assert!(Run::spawn(Path::new("/no/such/executable"), &[], &std::fs::File::open("/tmp").unwrap(), &Default::default()).is_err()); }
    #[test]
    fn unrelated_descriptor_is_not_inherited() {
        use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
        let file = std::fs::File::open("/dev/null").unwrap();
        let fd = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_DUPFD, 100) };
        assert!(fd >= 100);
        let _guard = unsafe { OwnedFd::from_raw_fd(fd) };
        let script = format!("if test -e /dev/fd/{fd}; then exit 9; fi");
        let mut run = Run::spawn(Path::new("/bin/sh"), &["-c", &script], &std::fs::File::open("/tmp").unwrap(), &Default::default()).unwrap();
        assert_eq!(run.wait().unwrap(), 0);
    }
    #[test]
    fn cancellation_leaves_a_real_bystander_alive() {
        use std::process::{Command, Stdio};
        let mut bystander = Command::new("/bin/sleep").arg("30").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
        let mut run = Run::spawn(Path::new("/bin/sleep"), &["30"], &std::fs::File::open("/tmp").unwrap(), &Default::default()).unwrap();
        let status = run.cancel().unwrap();
        let alive = bystander.try_wait().unwrap().is_none();
        bystander.kill().unwrap(); bystander.wait().unwrap();
        assert!(libc::WIFSIGNALED(status)); assert!(alive);
    }

    #[test]
    fn inherited_sigchld_ignore_is_reset_in_isolated_helper() {
        const MARKER: &str = "POOLHOUSE_SIGCHLD_FIXTURE";
        if std::env::var_os(MARKER).is_some() {
            let mut before: libc::sigaction = unsafe { std::mem::zeroed() };
            assert_eq!(unsafe { libc::sigaction(libc::SIGCHLD, std::ptr::null(), &mut before) }, 0);
            assert_eq!(before.sa_sigaction, libc::SIG_IGN);
            unsafe { super::initialize_sole_waiter().unwrap(); }
            let mut after: libc::sigaction = unsafe { std::mem::zeroed() };
            assert_eq!(unsafe { libc::sigaction(libc::SIGCHLD, std::ptr::null(), &mut after) }, 0);
            assert_eq!(after.sa_sigaction, libc::SIG_DFL);
            assert_eq!(after.sa_flags & libc::SA_NOCLDWAIT, 0);
            let mut run = Run::spawn(Path::new("/bin/sleep"), &["30"], &std::fs::File::open("/tmp").unwrap(), &Default::default()).unwrap();
            assert!(libc::WIFSIGNALED(run.cancel().unwrap()));
            return;
        }
        use std::os::unix::process::CommandExt;
        let mut command = std::process::Command::new(std::env::current_exe().unwrap());
        command.args(["--exact", "macos_run_spawn::tests::inherited_sigchld_ignore_is_reset_in_isolated_helper", "--nocapture"])
            .env(MARKER, "1");
        unsafe { command.pre_exec(|| {
            let mut action: libc::sigaction = std::mem::zeroed();
            action.sa_sigaction = libc::SIG_IGN;
            libc::sigemptyset(&mut action.sa_mask);
            if libc::sigaction(libc::SIGCHLD, &action, std::ptr::null_mut()) != 0 { return Err(io::Error::last_os_error()); }
            Ok(())
        }); }
        assert!(command.status().unwrap().success());
    }

    #[test]
    fn retained_directory_survives_path_replacement() {
        let root = tempfile::tempdir().unwrap();
        let original = root.path().join("work"); let renamed = root.path().join("saved");
        std::fs::create_dir(&original).unwrap();
        std::fs::write(original.join("token"), b"original").unwrap();
        let pinned = std::fs::File::open(&original).unwrap();
        std::fs::rename(&original, &renamed).unwrap();
        std::fs::create_dir(&original).unwrap();
        std::fs::write(original.join("token"), b"replacement").unwrap();
        let mut run = Run::spawn(Path::new("/bin/cat"), &["token"], &pinned, &Default::default()).unwrap();
        let mut actual = String::new(); run.stdout.read_to_string(&mut actual).unwrap();
        assert_eq!(run.wait().unwrap(), 0); assert_eq!(actual, "original");
    }

    #[test]
    fn non_directory_handle_is_rejected() {
        let file = std::fs::File::open("/dev/null").unwrap();
        assert!(matches!(Run::spawn(Path::new("/bin/sh"), &[], &file, &Default::default()), Err(e) if e.kind() == io::ErrorKind::InvalidInput));
    }

}
