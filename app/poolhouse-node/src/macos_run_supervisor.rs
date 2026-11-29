//! Provisional dedicated process for one run; no guarantee covers escaped descendants.
use crate::macos_run_relay::{forward_frame, MAX_FRAME};
use crate::macos_run_spawn::{initialize_sole_waiter, Run};
use std::io::{self, Read, Write};
use std::path::Path;
use std::sync::mpsc;
use std::thread;
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize)]
pub struct Request { pub program: String, pub args: Vec<String>, pub cwd: String }

/// The helper owns its child and is the sole waiter. stdin and stdout carry only
/// broker frames after the initial launch request; child stdio is separate.
/// EOF, a malformed frame, or a broken receiver cancels the run.
pub fn helper_main() -> io::Result<()> {
    unsafe { initialize_sole_waiter()?; }
    let mut input = io::stdin();
    let mut header = [0u8; 4]; input.read_exact(&mut header)?;
    let size = u32::from_be_bytes(header) as usize;
    if size > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidData, "launch request too large")); }
    let mut data = vec![0; size]; input.read_exact(&mut data)?;
    let request: Request = serde_json::from_slice(&data)?;
    let args: Vec<&str> = request.args.iter().map(String::as_str).collect();
    let mut child = Run::spawn(Path::new(&request.program), &args, Path::new(&request.cwd))?;
    let mut outgoing = child.channel.try_clone()?;
    let mut incoming = child.channel.try_clone()?;
    let mut stderr = child.stderr.try_clone()?;
    let mut stdout = child.stdout.try_clone()?;
    child.stdin.shutdown(std::net::Shutdown::Write)?;
    // Child output is not an authority channel; drain it to avoid deadlock.
    thread::spawn(move || { let _ = io::copy(&mut stdout, &mut io::sink()); });
    thread::spawn(move || { let _ = io::copy(&mut stderr, &mut io::sink()); });
    let (done, receiver) = mpsc::channel();
    let input_done = done.clone();
    thread::spawn(move || {
        let result = loop { match forward_frame(&mut input, &mut outgoing) { Ok(true) => (), Ok(false) => break Ok(()), Err(e) => break Err(e) } };
        let _ = input_done.send(result);
    });
    thread::spawn(move || {
        let mut output = io::stdout();
        let result = loop { match forward_frame(&mut incoming, &mut output) { Ok(true) => { if let Err(e) = output.flush() { break Err(e); } }, Ok(false) => break Ok(()), Err(e) => break Err(e) } };
        let _ = done.send(result);
    });
    let relay_result = receiver.recv().map_err(|_| io::Error::other("relay failed"))?;
    // On EPERM or any other failure, return uncertainty rather than claiming cleanup.
    let cleanup = child.cancel();
    relay_result?;
    cleanup?;
    Ok(())
}
