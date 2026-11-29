#![cfg(target_os = "macos")]
use poolhouse_node::macos_run_supervisor::Request;
use std::io::{Read, Write};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

#[test]
fn node_helper_child_exchange_and_eof_cancel_leave_bystander_alive() {
    let mut bystander = Command::new("/bin/sleep").arg("30").spawn().unwrap();
    let mut helper = Command::new(env!("CARGO_BIN_EXE_poolhouse-node"))
        .arg("__owned_run_helper").stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().unwrap();
    let mut input = helper.stdin.take().unwrap();
    let mut output = helper.stdout.take().unwrap();
    let request = Request { program: "/bin/sh".into(), args: vec!["-c".into(), "dd bs=1 count=7 <&3 >/dev/null 2>/dev/null; printf '\\000\\000\\000\\002ok' >&3; exec /bin/sleep 30".into()], cwd: "/tmp".into() };
    let payload = serde_json::to_vec(&request).unwrap();
    input.write_all(&(payload.len() as u32).to_be_bytes()).unwrap(); input.write_all(&payload).unwrap();
    input.write_all(b"\0\0\0\x03hey").unwrap();
    let mut frame = [0; 6]; output.read_exact(&mut frame).unwrap();
    assert_eq!(&frame, b"\0\0\0\x02ok");
    drop(input);
    let deadline = Instant::now() + Duration::from_secs(5);
    let status = loop { if let Some(status) = helper.try_wait().unwrap() { break status; } if Instant::now() > deadline { helper.kill().unwrap(); panic!("helper did not stop"); } std::thread::sleep(Duration::from_millis(10)); };
    let alive = bystander.try_wait().unwrap().is_none(); bystander.kill().unwrap(); bystander.wait().unwrap();
    assert!(status.success()); assert!(alive);
}
