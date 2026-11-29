#[cfg(unix)]
mod unix {
    use poolhouse_node::owned_process::Launch;
    use poolhouse_node::review_helper::ReviewHelper;

    #[test]
    fn helper_returns_its_owned_run_result() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "read line; printf '%s' \"$line\""]);
        let mut helper = ReviewHelper::spawn(env!("CARGO_BIN_EXE_poolhouse-node"), command, b"review request\n").unwrap();
        helper.start().unwrap();
        let result = helper.result().unwrap();
        assert!(result.success);
        assert_eq!(result.stdout, b"review request");
    }

    #[test]
    fn cancellation_stops_its_owned_run_without_signalling_a_bystander() {
        let scratch = tempfile::tempdir().unwrap();
        let mut unrelated = std::process::Command::new("/bin/sleep").arg("120").spawn().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "sleep 120"]);
        let mut helper = ReviewHelper::spawn(env!("CARGO_BIN_EXE_poolhouse-node"), command, b"").unwrap();
        helper.cancel_handle().cancel().unwrap();
        assert!(helper.result().map_or(true, |result| !result.success));
        assert!(unrelated.try_wait().unwrap().is_none());
        unrelated.kill().unwrap(); unrelated.wait().unwrap();
    }

    #[test]
    fn a_helper_reaped_by_another_waiter_cannot_confirm_a_result() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "exit 0"]);
        let mut helper = ReviewHelper::spawn(env!("CARGO_BIN_EXE_poolhouse-node"), command, b"").unwrap();
        helper.start().unwrap();
        let pid = helper.id().unwrap() as i32;
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        loop {
            let mut status = 0;
            // SAFETY: pid is this test's own helper child.
            let found = unsafe { libc::waitpid(pid, &mut status, libc::WNOHANG) };
            if found == pid { break; }
            assert_eq!(found, 0);
            assert!(std::time::Instant::now() < deadline);
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        assert!(helper.result().is_err());
    }
    #[test]
    fn cancellation_before_result_commit_rejects_a_completed_helper() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c", "exit 0"]);
        let mut helper = ReviewHelper::spawn(env!("CARGO_BIN_EXE_poolhouse-node"), command, b"").unwrap();
        helper.start().unwrap();
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(10);
        loop {
            let mut info: libc::siginfo_t = unsafe { std::mem::zeroed() };
            let rc = unsafe { libc::waitid(libc::P_PID, helper.id().unwrap(), &mut info, libc::WEXITED | libc::WNOHANG | libc::WNOWAIT) };
            assert_eq!(rc, 0);
            if unsafe { info.si_pid() } != 0 { break; }
            assert!(std::time::Instant::now() < deadline);
            std::thread::sleep(std::time::Duration::from_millis(10));
        }
        let _ = helper.cancel_handle().cancel();
        assert_eq!(helper.result().err().unwrap().kind(), std::io::ErrorKind::Interrupted);
    }

    #[test]
    fn oversized_launch_metadata_is_rejected_before_spawn() {
        let scratch = tempfile::tempdir().unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["x".repeat(32_769)]);
        assert!(ReviewHelper::spawn(env!("CARGO_BIN_EXE_poolhouse-node"), command, b"").is_err());
    }

    #[test]
    fn stalled_helper_does_not_block_returning_cancel_handle() {
        use std::os::unix::fs::PermissionsExt;
        let scratch = tempfile::tempdir().unwrap();
        let script = scratch.path().join("helper");
        let release = scratch.path().join("release");
        std::fs::write(&script, format!("#!/bin/sh\nwhile [ ! -e '{}' ]; do /bin/sleep 0.02; done\n", release.display())).unwrap();
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700)).unwrap();
        let command = Launch::new("/bin/sh").cwd(scratch.path());
        let (tx, rx) = std::sync::mpsc::channel();
        let launcher = std::thread::spawn(move || { let _ = tx.send(ReviewHelper::spawn(script, command, &vec![0; 1_048_576])); });
        let early = rx.recv_timeout(std::time::Duration::from_secs(2));
        std::fs::write(release, b"").unwrap();
        if let Ok(Ok(helper)) = early { helper.cancel_handle().cancel().unwrap(); drop(helper); }
        else { let _ = rx.recv_timeout(std::time::Duration::from_secs(5)); launcher.join().unwrap(); panic!("startup blocked on helper request"); }
        launcher.join().unwrap();
    }

    #[test]
    fn cancelling_before_start_prevents_child_side_effect() {
        let scratch = tempfile::tempdir().unwrap();
        let marker = scratch.path().join("launched");
        let command = Launch::new("/bin/sh").cwd(scratch.path()).args(["-c".to_string(), format!("touch '{}'", marker.display())]);
        let mut helper = ReviewHelper::spawn(env!("CARGO_BIN_EXE_poolhouse-node"), command, b"").unwrap();
        helper.cancel_handle().cancel().unwrap();
        assert_eq!(helper.start().unwrap_err().kind(), std::io::ErrorKind::Interrupted);
        assert!(helper.result().is_err());
        assert!(!marker.exists());
    }

}
