#![cfg(target_os = "macos")]
use poolhouse_node::macos_run_supervisor::{Controller, Request};
use std::io::{Read, Write};
use std::path::Path;
use std::process::Command;
use std::time::{Duration, Instant};

#[test]
fn controller_helper_child_exchange_cancel_and_bystander() {
    let mut bystander = Command::new("/bin/sleep").arg("30").spawn().unwrap();
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "dd bs=1 count=7 <&3 >/dev/null 2>/dev/null; printf '\\000\\000\\000\\002ok' >&3; exec /bin/sleep 30".into()], cwd: "/tmp".into() };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request).unwrap();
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
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], cwd: "/tmp".into() };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request).unwrap();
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
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], cwd: "/tmp".into() };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request).unwrap();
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
    let request = Request { program: "/bin/sleep".into(), args: vec!["30".into()], cwd: "/tmp".into() };
    let start = Instant::now();
    let mut controller = Controller::spawn(&helper, &request).unwrap();
    assert!(start.elapsed() < Duration::from_secs(2));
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
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), format!(": > '{}'", marker.display())], cwd: "/tmp".into() };
    let mut controller = Controller::spawn(Path::new(env!("CARGO_BIN_EXE_poolhouse-node")), &request).unwrap();
    controller.cancel_handle().unwrap().cancel().unwrap();
    assert!(controller.start().is_err());
    assert!(controller.wait_started().is_err());
    assert!(controller.wait().is_err());
    assert!(!marker.exists());
}
