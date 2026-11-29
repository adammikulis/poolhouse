#[cfg(unix)]
mod unix {
    use poolhouse_node::owned_process::{Launch, OwnedProcess};
    use std::io::{BufRead, BufReader, Read, Write};
    use std::process::Command;
    use std::thread;
    use std::time::{Duration, Instant};

    #[test]
    fn cancel_stops_owned_children_and_leaves_a_bystander() {
        let scratch = tempfile::tempdir().unwrap();
        let mut unrelated = Command::new("sleep").arg("120").spawn().unwrap();
        let cmd = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "sleep 120 & echo $!; wait"]);
        let mut owned = OwnedProcess::spawn(cmd).unwrap();
        let mut line = String::new();
        BufReader::new(owned.take_stdout().unwrap()).read_line(&mut line).unwrap();
        let child: i32 = line.trim().parse().unwrap();
        owned.cancel().unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while unsafe { libc::kill(child, 0) } == 0 && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(10));
        }
        assert_ne!(unsafe { libc::kill(child, 0) }, 0);
        assert!(unrelated.try_wait().unwrap().is_none());
        unrelated.kill().unwrap();
        unrelated.wait().unwrap();
    }

    #[test]
    fn completion_is_observed_without_reaping_and_keeps_exit_status() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "exit 7"]);
        let mut owned = OwnedProcess::spawn(command).unwrap();
        let deadline = Instant::now() + Duration::from_secs(5);
        while owned.try_wait().unwrap().is_none() {
            assert!(Instant::now() < deadline);
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(owned.try_wait().unwrap().unwrap().code(), Some(7));
        assert_eq!(owned.wait().unwrap().code(), Some(7));
    }

    #[test]
    fn run_exposes_separate_standard_streams() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "read line; echo \"$line\"; echo error >&2"]);
        let mut owned = OwnedProcess::spawn(command).unwrap();
        writeln!(owned.take_stdin().unwrap(), "hello").unwrap();
        let mut stdout = String::new();
        let mut stderr = String::new();
        owned.take_stdout().unwrap().read_to_string(&mut stdout).unwrap();
        owned.take_stderr().unwrap().read_to_string(&mut stderr).unwrap();
        assert_eq!(owned.wait().unwrap().code(), Some(0));
        assert_eq!(stdout, "hello\n");
        assert_eq!(stderr, "error\n");
    }

    #[test]
    fn run_has_a_separate_session_from_unrelated_node_children() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "sleep 120"]);
        let mut owned = OwnedProcess::spawn(command).unwrap();
        // SAFETY: getsid only reads process session IDs.
        let (ours, run) = unsafe { (libc::getsid(0), libc::getsid(owned.id() as i32)) };
        owned.cancel().unwrap();
        assert!(ours > 0 && run > 0 && ours != run);
    }

    #[test]
    fn group_join_probe() {
        if let Some(target) = std::env::var_os("POOLHOUSE_TEST_JOIN_GROUP") {
            let target: i32 = target.to_string_lossy().parse().unwrap();
            // SAFETY: setpgid changes only this test child's group.
            assert_eq!(unsafe { libc::setpgid(0, target) }, -1);
        }
    }

    #[test]
    fn another_run_cannot_join_the_owned_group() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "sleep 120"]);
        let mut first = OwnedProcess::spawn(command).unwrap();
        let mut second_spec = Launch::new(std::env::current_exe().unwrap()).cwd(scratch.path())
            .args(["--exact", "unix::group_join_probe"]);
        second_spec.env.push(("POOLHOUSE_TEST_JOIN_GROUP".into(), Some(first.id().to_string().into())));
        let mut second = OwnedProcess::spawn(second_spec).unwrap();
        let result = second.wait().unwrap();
        first.cancel().unwrap();
        assert_eq!(result.code(), Some(0));
    }

    #[test]
    fn run_receives_only_explicit_environment() {
        let scratch = tempfile::tempdir().unwrap();
        std::env::set_var("POOLHOUSE_REVIEWER_FAKE_SECRET", "must-not-be-inherited");
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "printf %s \"${POOLHOUSE_REVIEWER_FAKE_SECRET-unset}\""]);
        let mut owned = OwnedProcess::spawn(command).unwrap();
        let mut stdout = String::new();
        owned.take_stdout().unwrap().read_to_string(&mut stdout).unwrap();
        owned.wait().unwrap();
        std::env::remove_var("POOLHOUSE_REVIEWER_FAKE_SECRET");
        assert_eq!(stdout, "unset");
    }
}

#[test]
fn launch_rejects_a_relative_executable() {
    use poolhouse_node::owned_process::{Launch, OwnedProcess};
    let scratch = tempfile::tempdir().unwrap();
    let result = OwnedProcess::spawn(Launch::new("relative-program").cwd(scratch.path()));
    assert!(matches!(result, Err(error) if error.kind() == std::io::ErrorKind::InvalidInput));
}

#[test]
fn node_child_creation_waits_for_other_launches_to_finish_inheriting_handles() {
    use poolhouse_node::owned_process::{spawn_node, with_spawn_lock};
    use std::sync::mpsc;
    use std::thread;
    use std::time::Duration;

    let (held_tx, held_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();
    let holder = thread::spawn(move || with_spawn_lock(|| {
        held_tx.send(()).unwrap();
        release_rx.recv().unwrap();
    }));
    held_rx.recv().unwrap();
    let (done_tx, done_rx) = mpsc::channel();
    let launcher = thread::spawn(move || {
        let mut command = std::process::Command::new(std::env::current_exe().unwrap());
        command.arg("--list").stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null());
        let mut child = spawn_node(&mut command).unwrap();
        done_tx.send(()).unwrap();
        child.wait().unwrap();
    });
    assert!(done_rx.recv_timeout(Duration::from_millis(100)).is_err());
    release_tx.send(()).unwrap();
    done_rx.recv_timeout(Duration::from_secs(5)).unwrap();
    holder.join().unwrap();
    launcher.join().unwrap();
}

#[cfg(windows)]
mod windows {
    use poolhouse_node::owned_process::{spawn_node, with_spawn_lock, Launch, OwnedProcess};
    use std::io::{BufRead, BufReader, Write};
    use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
    use std::process::Command;
    use std::sync::mpsc;
    use std::time::Duration;
    use windows_sys::Win32::Security::SECURITY_ATTRIBUTES;
    use windows_sys::Win32::System::Pipes::{CreatePipe, PeekNamedPipe};

    #[test]
    fn reviewer_does_not_inherit_node_environment() {
        let scratch = tempfile::tempdir().unwrap();
        std::env::set_var("POOLHOUSE_REVIEWER_FAKE_SECRET", "must-not-be-inherited");
        let powershell = std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join("System32/WindowsPowerShell/v1.0/powershell.exe");
        let mut command = Launch::new(powershell).cwd(scratch.path()).args(["-NoProfile", "-Command", "if ($env:POOLHOUSE_REVIEWER_FAKE_SECRET) { exit 9 }"]);
        command.env.push(("SystemRoot".into(), std::env::var_os("SystemRoot")));
        let mut owned = OwnedProcess::spawn(command).unwrap();
        let status = owned.wait().unwrap();
        std::env::remove_var("POOLHOUSE_REVIEWER_FAKE_SECRET");
        assert_eq!(status.code(), Some(0));
    }

    #[test]
    fn pipe_leak_probe() {
        if let Some(raw) = std::env::var_os("POOLHOUSE_TEST_PIPE_HANDLE") {
            let handle = raw.to_string_lossy().parse::<usize>().unwrap() as *mut std::ffi::c_void;
            let mut available = 0u32;
            // SAFETY: an invalid handle is rejected by PeekNamedPipe without dereferencing it.
            let ok = unsafe { PeekNamedPipe(handle, std::ptr::null_mut(), 0, std::ptr::null_mut(), &mut available, std::ptr::null_mut()) };
            assert!(ok == 0 || available < 16, "another run's pipe was inherited");
        }
    }

    #[test]
    fn concurrent_node_spawn_cannot_inherit_another_runs_pipe() {
        let (started_tx, started_rx) = mpsc::channel();
        let (done_tx, done_rx) = mpsc::channel();
        let launcher = with_spawn_lock(|| {
            let attributes = SECURITY_ATTRIBUTES { nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
                lpSecurityDescriptor: std::ptr::null_mut(), bInheritHandle: 1 };
            let (mut read, mut write) = (std::ptr::null_mut(), std::ptr::null_mut());
            // SAFETY: both out-pointers and attributes are valid.
            assert_ne!(unsafe { CreatePipe(&mut read, &mut write, &attributes, 0) }, 0);
            // SAFETY: CreatePipe returns distinct owned handles.
            let reader = unsafe { OwnedHandle::from_raw_handle(read) };
            let writer = unsafe { OwnedHandle::from_raw_handle(write) };
            let raw = reader.as_raw_handle() as usize;
            std::fs::File::from(writer).write_all(b"reviewer-private-channel").unwrap();
            let launcher = std::thread::spawn(move || {
                let mut command = Command::new(std::env::current_exe().unwrap());
                command.args(["--exact", "windows::pipe_leak_probe"]).env("POOLHOUSE_TEST_PIPE_HANDLE", raw.to_string());
                started_tx.send(()).unwrap();
                let status = spawn_node(&mut command).unwrap().wait().unwrap();
                done_tx.send(status.success()).unwrap();
            });
            started_rx.recv().unwrap();
            assert!(done_rx.recv_timeout(Duration::from_millis(100)).is_err());
            drop(reader);
            launcher
        });
        assert!(done_rx.recv_timeout(Duration::from_secs(20)).unwrap());
        launcher.join().unwrap();
    }

    #[test]
    fn owned_process_preserves_pipes_and_leaves_a_bystander_alive() {
        let scratch = tempfile::tempdir().unwrap();
        let mut unrelated = Command::new("powershell.exe").args(["-NoProfile", "-Command", "Start-Sleep -Seconds 120"]).spawn().unwrap();
        let powershell = std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap()).join("System32/WindowsPowerShell/v1.0/powershell.exe");
        let mut command = Launch::new(powershell).cwd(scratch.path()).args(["-NoProfile", "-Command", "$v = [Console]::ReadLine(); [Console]::WriteLine($v); Start-Sleep -Seconds 120"]);
        command.env.push(("SystemRoot".into(), std::env::var_os("SystemRoot")));
        let mut owned = OwnedProcess::spawn(command).unwrap();
        writeln!(owned.take_stdin().unwrap(), "hello").unwrap();
        let mut line = String::new();
        BufReader::new(owned.take_stdout().unwrap()).read_line(&mut line).unwrap();
        assert!(line.contains("hello"));
        owned.cancel().unwrap();
        assert!(unrelated.try_wait().unwrap().is_none());
        unrelated.kill().unwrap();
        unrelated.wait().unwrap();
    }
}
