#![cfg(target_os = "macos")]
use poolhouse_node::macos_run_supervisor::{Controller, Request, StdinMode};
use std::io::{Read, Write};
use std::path::Path;
use std::process::Command;
use std::time::{Duration, Instant};

#[test]
fn controller_helper_child_exchange_cancel_and_bystander() {
    let mut bystander = Command::new("/bin/sleep").arg("30").spawn().unwrap();
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "dd bs=1 count=7 <&3 >/dev/null 2>/dev/null; printf '\\000\\000\\000\\002ok' >&3; exec /bin/sleep 30".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap();
    let child_pid = controller.wait_started().unwrap();
    assert!(child_pid > 0); assert_ne!(child_pid, controller.helper_pid());
    let mut channel = controller.channel().unwrap();
    channel.write_all(b"\0\0\0\x03hey").unwrap();
    let mut frame = [0; 6]; channel.read_exact(&mut frame).unwrap();
    assert_eq!(&frame, b"\0\0\0\x02ok");
    controller.cancel().unwrap();
    let start = Instant::now(); assert!(controller.wait().is_err());
    let alive = bystander.try_wait().unwrap().is_none(); bystander.kill().unwrap(); bystander.wait().unwrap();
    assert!(start.elapsed() < Duration::from_secs(5)); assert!(alive);
}

#[test]
fn cancellation_interrupts_a_saturated_frame_writer() {
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap();
    controller.wait_started().unwrap();
    let mut channel = controller.channel().unwrap();
    let (done, result) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let payload = vec![b'x'; 1_048_576];
        let outcome = (|| -> std::io::Result<()> { for _ in 0..8 { channel.write_all(&(payload.len() as u32).to_be_bytes())?; channel.write_all(&payload)?; } Ok(()) })();
        let _ = done.send(outcome);
    });
    std::thread::sleep(Duration::from_millis(100));
    controller.cancel().unwrap();
    let outcome = result.recv_timeout(Duration::from_secs(5)).expect("writer remained blocked");
    assert!(outcome.is_err());
    assert!(controller.wait().is_err());
}

#[test]
fn cancellation_unblocks_a_waiting_receiver() {
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap();
    controller.wait_started().unwrap();
    let mut channel = controller.channel().unwrap();
    let (done, result) = std::sync::mpsc::channel();
    std::thread::spawn(move || { let mut byte = [0]; let _ = done.send(channel.read(&mut byte)); });
    controller.cancel().unwrap();
    assert!(matches!(result.recv_timeout(Duration::from_secs(5)).unwrap(), Ok(0) | Err(_)));
    assert!(controller.wait().is_err());
}

#[test]
fn stalled_handshake_returns_a_cancellable_controller() {
    use std::os::unix::fs::PermissionsExt;
    let dir = tempfile::tempdir().unwrap();
    let helper = dir.path().join("stalled");
    std::fs::write(&helper, "#!/bin/sh\n/bin/dd bs=1 count=1 <&2 >/dev/null 2>&1\n").unwrap();
    std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o700)).unwrap();
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], env: Default::default(), stdin: StdinMode::Closed };
    let start = Instant::now();
    let mut controller = Controller::spawn(&helper, &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    assert!(start.elapsed() < Duration::from_secs(2));
    assert!(controller.channel().is_err());
    let cancel = controller.cancel_handle().unwrap();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || { let result = controller.wait_started(); let _ = controller.wait(); let _ = tx.send(result); });
    cancel.cancel().unwrap();
    assert!(rx.recv_timeout(Duration::from_secs(5)).unwrap().is_err());
}

#[test]
fn cancel_winning_before_start_prevents_child_side_effect() {
    let dir = tempfile::tempdir().unwrap();
    let marker = dir.path().join("launched");
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), format!(": > '{}'", marker.display())], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.cancel_handle().unwrap().cancel().unwrap();
    assert!(controller.start().is_err());
    assert!(controller.wait_started().is_err());
    assert!(controller.wait().is_err());
    assert!(!marker.exists());
}

#[test]
fn stdout_and_stderr_are_streamed_separately() {
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "printf out; printf err >&2; exec /bin/sleep 30".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut events = controller.events().unwrap();
    let mut stdout = Vec::new(); let mut stderr = Vec::new();
    while stdout.is_empty() || stderr.is_empty() {
        match events.next().unwrap() {
            poolhouse_node::macos_run_supervisor::OutputEvent::Stdout(bytes) => stdout.extend(bytes),
            poolhouse_node::macos_run_supervisor::OutputEvent::Stderr(bytes) => stderr.extend(bytes),
            poolhouse_node::macos_run_supervisor::OutputEvent::DirectChildComplete { .. } => panic!("premature completion"),
        }
    }
    assert_eq!(stdout, b"out"); assert_eq!(stderr, b"err");
    controller.cancel().unwrap(); assert!(controller.wait().is_err());
}

#[test]
fn streaming_more_than_one_megabyte_does_not_end_run() {
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "/usr/bin/head -c 1200000 /dev/zero; exec /bin/sleep 30".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut output = controller.events().unwrap(); let mut count = 0;
    while count < 1_200_000 {
        if let poolhouse_node::macos_run_supervisor::OutputEvent::Stdout(bytes) = output.next().unwrap() { count += bytes.len(); }
    }
    assert_eq!(count, 1_200_000); controller.cancel().unwrap(); assert!(controller.wait().is_err());
}

#[test]
fn cancellation_works_when_output_consumer_is_stalled() {
    let request = Request { program: "/usr/bin/yes".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let _output = controller.events().unwrap();
    std::thread::sleep(Duration::from_millis(200));
    let start = Instant::now(); controller.cancel().unwrap(); assert!(controller.wait().is_err());
    assert!(start.elapsed() < Duration::from_secs(5));
}

#[test]
fn unresponsive_helper_completion_times_out_as_uncertain() {
    use std::os::unix::fs::PermissionsExt;
    let dir = tempfile::tempdir().unwrap(); let helper = dir.path().join("slow");
    std::fs::write(&helper, "#!/bin/sh\nexec /bin/sleep 7\n").unwrap();
    std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o700)).unwrap();
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(&helper, &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.cancel().unwrap();
    let error = controller.wait().unwrap_err();
    assert_eq!(error.kind(), std::io::ErrorKind::TimedOut);
}

#[test]
fn immediate_exit_delivers_all_output_before_terminal_receipt() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "/usr/bin/head -c 1200000 /dev/zero; printf tail-out; printf tail-err >&2".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut reader = controller.events().unwrap();
    let mut stdout = Vec::new(); let mut stderr = Vec::new();
    loop { match reader.next().unwrap() {
        OutputEvent::Stdout(data) => stdout.extend(data),
        OutputEvent::Stderr(data) => stderr.extend(data),
        OutputEvent::DirectChildComplete { .. } => break,
    } }
    assert_eq!(stdout.len(), 1_200_008); assert!(stdout[..1_200_000].iter().all(|&v| v == 0));
    assert_eq!(&stdout[1_200_000..], b"tail-out"); assert_eq!(stderr, b"tail-err");
    let _ = controller.wait();
}

#[test]
fn child_can_close_control_before_later_output_and_exit_successfully() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "exec 3>&-; /bin/sleep 0.2; printf after-close".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut reader = controller.events().unwrap(); let mut stdout = Vec::new();
    loop { match reader.next().unwrap() {
        OutputEvent::Stdout(bytes) => stdout.extend(bytes), OutputEvent::Stderr(_) => (),
        OutputEvent::DirectChildComplete { output_complete: confirmed, status } => { assert!(confirmed); assert_eq!(status, Some(0)); break; }
    }}
    assert_eq!(stdout, b"after-close"); assert!(controller.wait().is_ok());
}

#[test]
fn output_backpressure_drains_before_successful_receipt() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "exec 3>&-; /usr/bin/head -c 1200000 /dev/zero; printf done".into()], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut reader = controller.events().unwrap();
    std::thread::sleep(Duration::from_millis(250));
    let mut stdout = Vec::new();
    loop { match reader.next().unwrap() {
        OutputEvent::Stdout(bytes) => stdout.extend(bytes), OutputEvent::Stderr(_) => (),
        OutputEvent::DirectChildComplete { output_complete: confirmed, status } => { assert!(confirmed); assert_eq!(status, Some(0)); break; }
    }}
    assert_eq!(stdout.len(), 1_200_004); assert_eq!(&stdout[1_200_000..], b"done");
    assert!(controller.wait().is_ok());
}

#[test]
fn node_pinned_directory_survives_replacement_before_start() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let root = tempfile::tempdir().unwrap(); let work = root.path().join("work");
    std::fs::create_dir(&work).unwrap(); std::fs::write(work.join("token"), b"original").unwrap();
    let pinned = std::fs::File::open(&work).unwrap();
    let request = Request { program: "/bin/cat".into(), args: vec!["token".into()], env: Default::default(), stdin: StdinMode::Closed };
    std::fs::rename(&work, root.path().join("saved")).unwrap(); std::fs::create_dir(&work).unwrap();
    std::fs::write(work.join("token"), b"replacement").unwrap();
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &pinned).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap(); let mut events = controller.events().unwrap();
    let mut stdout = Vec::new(); loop { match events.next().unwrap() {
        OutputEvent::Stdout(data) => stdout.extend(data), OutputEvent::Stderr(_) => (),
        OutputEvent::DirectChildComplete { output_complete: confirmed, status } => { assert!(confirmed); assert_eq!(status, Some(0)); break; }
    } }
    assert_eq!(stdout, b"original"); assert!(controller.wait().is_ok());
}

#[test]
fn concurrent_unrelated_launches_do_not_inherit_node_directory_handle() {
    use std::os::fd::AsRawFd;
    let root = tempfile::tempdir().unwrap(); std::fs::write(root.path().join("secret-marker"), b"marker").unwrap();
    let cwd = std::fs::File::open(root.path()).unwrap();
    let fd = cwd.as_raw_fd();
    let checker = std::thread::spawn(move || {
        let script = format!("if test -e /dev/fd/{fd}/secret-marker; then exit 19; fi");
        for _ in 0..20 { assert!(Command::new("/bin/sh").args(["-c", &script]).status().unwrap().success()); }
    });
    for _ in 0..4 {
        let request = Request { program: "/bin/cat".into(), args: vec!["secret-marker".into()], env: Default::default(), stdin: StdinMode::Closed };
        let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &cwd).unwrap();
        controller.start().unwrap(); controller.wait_started().unwrap(); let mut events = controller.events().unwrap();
        loop { if let poolhouse_node::macos_run_supervisor::OutputEvent::DirectChildComplete { output_complete: confirmed, .. } = events.next().unwrap() { assert!(confirmed); break; } }
        assert!(controller.wait().is_ok());
    }
    checker.join().unwrap();
}

#[test]
fn truncated_rights_terminate_real_helper_and_leave_bystander_alive() {
    use std::os::fd::{AsRawFd, OwnedFd};
    use std::os::unix::net::UnixStream;
    use std::process::Stdio;
    let mut bystander = Command::new("/bin/sleep").arg("30").spawn().unwrap();
    let (sender, receiver) = UnixStream::pair().unwrap(); let input: OwnedFd = receiver.into();
    let mut helper = Command::new(env!("CARGO_BIN_EXE_poolhouse-node")).arg("__owned_run_helper")
        .stdin(Stdio::from(input)).stdout(Stdio::null()).stderr(Stdio::null()).spawn().unwrap();
    let dir = std::fs::File::open("/tmp").unwrap();
    unsafe {
        let descriptors = vec![dir.as_raw_fd(); 96];
        let space = libc::CMSG_SPACE((descriptors.len() * std::mem::size_of::<libc::c_int>()) as u32) as usize;
        let mut buffer = vec![0usize; (space + std::mem::size_of::<usize>() - 1) / std::mem::size_of::<usize>()];
        let mut byte = b'D'; let mut iov = libc::iovec { iov_base: (&mut byte as *mut u8).cast(), iov_len: 1 };
        let mut msg: libc::msghdr = std::mem::zeroed(); msg.msg_iov = &mut iov; msg.msg_iovlen = 1;
        msg.msg_control = buffer.as_mut_ptr().cast(); msg.msg_controllen = space as _;
        let header = libc::CMSG_FIRSTHDR(&msg); (*header).cmsg_level = libc::SOL_SOCKET; (*header).cmsg_type = libc::SCM_RIGHTS;
        (*header).cmsg_len = libc::CMSG_LEN((descriptors.len() * std::mem::size_of::<libc::c_int>()) as u32) as _;
        std::ptr::copy_nonoverlapping(descriptors.as_ptr(), libc::CMSG_DATA(header).cast(), descriptors.len());
        assert_eq!(libc::sendmsg(sender.as_raw_fd(), &msg, 0), 1);
    }
    let deadline = Instant::now() + Duration::from_secs(5);
    let status = loop { if let Some(status) = helper.try_wait().unwrap() { break status; } assert!(Instant::now() < deadline); std::thread::sleep(Duration::from_millis(10)); };
    let alive = bystander.try_wait().unwrap().is_none(); bystander.kill().unwrap(); bystander.wait().unwrap();
    assert_eq!(status.code(), Some(86)); assert!(alive);
}

#[test]
fn explicit_environment_and_streaming_stdin_reach_the_owned_child() {
    use poolhouse_node::macos_run_supervisor::{OutputEvent, StdinMode};
    let request = Request { program: "/bin/sh".into(),
        args: vec!["-c".into(), "printf '%s:' \"$RUN_FIXTURE\"; /bin/cat".into()],
        env: [("RUN_FIXTURE".into(), "given".into())].into_iter().collect(),
        stdin: StdinMode::Stream };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut input = controller.stdin().unwrap();
    input.write_all(b"first\0second\n").unwrap();
    input.shutdown(std::net::Shutdown::Write).unwrap();
    let mut output = Vec::new(); let mut events = controller.events().unwrap();
    loop { match events.next().unwrap() {
        OutputEvent::Stdout(data) => output.extend(data), OutputEvent::Stderr(_) => (),
        OutputEvent::DirectChildComplete { output_complete: confirmed, status } => { assert!(confirmed); assert_eq!(status, Some(0)); break; }
    }}
    assert_eq!(output, b"given:first\0second\n"); assert!(controller.wait().is_ok());
}

#[test]
fn cancellation_interrupts_stalled_stdin_without_signalling_bystander() {
    use poolhouse_node::macos_run_supervisor::StdinMode;
    let mut bystander = Command::new("/bin/sleep").arg("30").spawn().unwrap();
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], env: Default::default(), stdin: StdinMode::Stream };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut input = controller.stdin().unwrap(); let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || { let payload = vec![b'x'; 1_048_576]; let result = (|| -> std::io::Result<()> { for _ in 0..64 { input.write_all(&payload)?; } Ok(()) })(); let _ = tx.send(result); });
    std::thread::sleep(Duration::from_millis(100)); controller.cancel().unwrap();
    assert!(rx.recv_timeout(Duration::from_secs(5)).expect("input writer remained blocked").is_err());
    assert!(controller.wait().is_err()); let alive = bystander.try_wait().unwrap().is_none();
    bystander.kill().unwrap(); bystander.wait().unwrap(); assert!(alive);
}

#[test]
fn child_environment_contains_only_explicit_entries() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let request = Request { program: "/usr/bin/env".into(), args: vec![],
        env: [("RUN_FIXTURE".into(), "only".into())].into_iter().collect(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut output = Vec::new(); let mut events = controller.events().unwrap();
    loop { match events.next().unwrap() {
        OutputEvent::Stdout(data) => output.extend(data), OutputEvent::Stderr(_) => (),
        OutputEvent::DirectChildComplete { output_complete: confirmed, status } => { assert!(confirmed); assert_eq!(status, Some(0)); break; }
    }}
    assert_eq!(output, b"RUN_FIXTURE=only\n"); assert!(controller.wait().is_ok());
}

#[test]
fn child_closing_stdin_before_input_delivery_cannot_report_success() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "exec 0<&-; /bin/sleep 0.2; exit 0".into()],
        env: Default::default(), stdin: StdinMode::Stream };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let mut input = controller.stdin().unwrap();
    let _ = input.write_all(&vec![b'x'; 1_048_576]);
    let _ = input.shutdown(std::net::Shutdown::Write);
    let mut events = controller.events().unwrap();
    let successful = loop { match events.next() {
        Ok(OutputEvent::Stdout(_) | OutputEvent::Stderr(_)) => (),
        Ok(OutputEvent::DirectChildComplete { output_complete: confirmed, status }) => break confirmed && status == Some(0),
        Err(_) => break false,
    }};
    assert!(!successful, "an incomplete stdin transfer reported success");
    assert!(controller.wait().is_err());
}

#[test]
fn open_stdin_at_child_exit_never_yields_a_success_receipt() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let request = Request { program: "/usr/bin/true".into(), args: vec![], env: Default::default(), stdin: StdinMode::Stream };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap(); controller.wait_started().unwrap();
    let _input = controller.stdin().unwrap();
    let mut events = controller.events().unwrap();
    let successful = loop { match events.next() {
        Ok(OutputEvent::Stdout(_) | OutputEvent::Stderr(_)) => (),
        Ok(OutputEvent::DirectChildComplete { output_complete: confirmed, status }) => break confirmed && status == Some(0),
        Err(_) => break false,
    }};
    assert!(!successful, "an unfinished stdin stream reported success");
    assert!(controller.wait().is_err());
}

#[test]
fn cancellation_and_terminal_acceptance_have_one_parent_side_order() {
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    fn finished_output(controller: &mut Controller) {
        controller.start().unwrap(); controller.wait_started().unwrap();
        let mut events = controller.events().unwrap();
        loop { match events.next().unwrap() {
            OutputEvent::Stdout(_) | OutputEvent::Stderr(_) => (),
            OutputEvent::DirectChildComplete { output_complete: confirmed, status } => { assert!(confirmed); assert_eq!(status, Some(0)); break; }
        }}
    }
    let request = Request { program: "/usr/bin/true".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
    let binary = Path::new(env!("CARGO_BIN_EXE_poolhouse-node")); let cwd = std::fs::File::open("/tmp").unwrap();
    let mut cancelled = Controller::spawn(binary, &request, &cwd).unwrap();
    finished_output(&mut cancelled);
    let _ = cancelled.cancel();
    assert!(cancelled.wait().is_err(), "cancel before result acceptance must win");
    let mut completed = Controller::spawn(binary, &request, &cwd).unwrap();
    finished_output(&mut completed);
    assert!(completed.wait().is_ok());
    assert!(completed.cancel().is_err(), "a terminal result must not be replaced by cancellation");
    assert!(completed.wait().is_ok(), "late cancellation must not revoke the accepted result");
}

#[test]
fn stalled_launch_wait_is_bounded_and_cancel_remains_available() {
    use std::os::unix::fs::PermissionsExt;
    let dir = tempfile::tempdir().unwrap(); let helper = dir.path().join("stalled-helper");
    std::fs::write(&helper, "#!/bin/sh\nexec /bin/sleep 3\n").unwrap();
    std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o700)).unwrap();
    let request = Request { program: "/usr/bin/true".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(&helper, &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    let cancel = controller.cancel_handle().unwrap(); controller.start().unwrap();
    let start = Instant::now();
    assert_eq!(controller.wait_started_timeout(Duration::from_millis(100)).unwrap_err().kind(), std::io::ErrorKind::TimedOut);
    assert!(start.elapsed() < Duration::from_secs(1));
    let _ = cancel.cancel();
    assert!(controller.wait_started_timeout(Duration::from_millis(100)).is_err());
    assert!(controller.wait().is_err());
}

#[test]
fn launch_wait_can_retry_after_a_timeout_without_losing_the_receipt() {
    use std::os::unix::fs::PermissionsExt;
    use poolhouse_node::macos_run_supervisor::OutputEvent;
    let dir = tempfile::tempdir().unwrap(); let helper = dir.path().join("delayed-helper");
    std::fs::write(&helper, format!("#!/bin/sh\n/bin/sleep 0.3\nexec '{}' __owned_run_helper\n", env!("CARGO_BIN_EXE_poolhouse-node"))).unwrap();
    std::fs::set_permissions(&helper, std::fs::Permissions::from_mode(0o700)).unwrap();
    let request = Request { program: "/usr/bin/true".into(), args: vec![], env: Default::default(), stdin: StdinMode::Closed };
    let mut controller = Controller::spawn(&helper, &request, &std::fs::File::open("/tmp").unwrap()).unwrap();
    controller.start().unwrap();
    assert_eq!(controller.wait_started_timeout(Duration::from_millis(50)).unwrap_err().kind(), std::io::ErrorKind::TimedOut);
    assert!(controller.wait_started_timeout(Duration::from_secs(3)).unwrap() > 0);
    let mut events = controller.events().unwrap();
    loop { match events.next().unwrap() {
        OutputEvent::Stdout(_) | OutputEvent::Stderr(_) => (),
        OutputEvent::DirectChildComplete { output_complete, status } => { assert!(output_complete); assert_eq!(status, Some(0)); break; }
    }}
    assert!(controller.wait().is_ok());
}
