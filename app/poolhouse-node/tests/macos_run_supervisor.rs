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
    assert!(controller.child_pid > 0); assert_ne!(controller.child_pid, controller.helper_pid());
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
    let mut channel = controller.channel().unwrap();
    let (done, result) = std::sync::mpsc::channel();
    std::thread::spawn(move || { let mut byte = [0]; let _ = done.send(channel.read(&mut byte)); });
    controller.cancel().unwrap();
    assert!(matches!(result.recv_timeout(Duration::from_secs(5)).unwrap(), Ok(0) | Err(_)));
    assert!(controller.wait().is_err());
}
