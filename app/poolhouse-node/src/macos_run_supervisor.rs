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
    let pid = child.id();
    let mut wire = io::stdout();
    wire.write_all(&4u32.to_be_bytes())?; wire.write_all(&pid.to_be_bytes())?; wire.flush()?;
    let mut outgoing = child.channel.try_clone()?;
    let mut incoming = child.channel.try_clone()?;
    let stderr = child.stderr.try_clone()?;
    let stdout = child.stdout.try_clone()?;
    child.stdin.shutdown(std::net::Shutdown::Write)?;
    let (done, receiver) = mpsc::channel();
    // This experimental interface discards child output and caps each stream.
    for mut stream in [stdout, stderr] {
        let output_done = done.clone();
        thread::spawn(move || {
            let result = io::copy(&mut std::io::Read::by_ref(&mut stream).take((MAX_FRAME + 1) as u64), &mut io::sink());
            match result {
                Ok(n) if n <= MAX_FRAME as u64 => (),
                Ok(_) => { let _ = output_done.send(Err(io::Error::other("child output limit exceeded"))); },
                Err(e) => { let _ = output_done.send(Err(e)); },
            }
        });
    }
    // A separate full-duplex control socket is installed as fd 2. It remains
    // readable while either frame direction is blocked on backpressure.
    let cancel_done = done.clone();
    thread::spawn(move || {
        use std::os::fd::FromRawFd;
        let mut control = unsafe { std::os::unix::net::UnixStream::from_raw_fd(2) };
        let mut byte = [0]; let _ = control.read(&mut byte);
        let _ = cancel_done.send(Err(io::Error::new(io::ErrorKind::Interrupted, "run cancelled")));
    });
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

/// Node-held helper and run channel. Child output is explicitly discarded, up
/// to MAX_FRAME per stream. The child identity is helper-reported and bound to
/// this retained helper connection; it is not an independent review authority.
pub struct Controller {
    helper: Option<std::process::Child>,
    channel: std::os::unix::net::UnixStream,
    control: std::os::unix::net::UnixStream,
    pub child_pid: u32,
}
impl Controller {
    pub fn spawn(binary: &Path, request: &Request) -> io::Result<Self> {
        use std::os::fd::OwnedFd;
        use std::process::{Command, Stdio};
        use std::time::Duration;
        if !binary.is_absolute() { return Err(io::Error::new(io::ErrorKind::InvalidInput, "absolute helper path required")); }
        let payload = serde_json::to_vec(request)?;
        if payload.len() > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidInput, "launch request too large")); }
        let (mut channel, child_channel) = std::os::unix::net::UnixStream::pair()?;
        let (control, child_control) = std::os::unix::net::UnixStream::pair()?;
        let child_input: OwnedFd = child_channel.try_clone()?.into();
        let child_output: OwnedFd = child_channel.into();
        let child_control: OwnedFd = child_control.into();
        let helper = crate::owned_process::spawn_node(Command::new(binary).arg("__owned_run_helper").env_clear()
            .stdin(Stdio::from(child_input)).stdout(Stdio::from(child_output)).stderr(Stdio::from(child_control)))?;
        let mut controller = Self { helper: Some(helper), channel: channel.try_clone()?, control, child_pid: 0 };
        channel.set_read_timeout(Some(Duration::from_secs(10)))?;
        channel.set_write_timeout(Some(Duration::from_secs(10)))?;
        channel.write_all(&(payload.len() as u32).to_be_bytes())?; channel.write_all(&payload)?;
        let mut ack = [0; 8]; channel.read_exact(&mut ack)?;
        if &ack[..4] != 4u32.to_be_bytes().as_slice() { return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid child launch receipt")); }
        controller.child_pid = u32::from_be_bytes(ack[4..].try_into().unwrap());
        if controller.child_pid == 0 { return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid child identity")); }
        Ok(controller)
    }
    pub fn helper_pid(&self) -> u32 { self.helper.as_ref().unwrap().id() }
    pub fn channel(&self) -> io::Result<std::os::unix::net::UnixStream> { self.channel.try_clone() }
    pub fn cancel(&self) -> io::Result<()> { self.control.shutdown(std::net::Shutdown::Both) }
    /// A nonzero helper exit is uncertain and must not be treated as cleanup proof.
    pub fn wait(&mut self) -> io::Result<()> {
        let status = self.helper.as_mut().ok_or_else(|| io::Error::other("helper unavailable"))?.wait()?;
        if status.success() { Ok(()) } else { Err(io::Error::other("run cleanup or channel ended uncertain")) }
    }
}
impl Drop for Controller {
    fn drop(&mut self) {
        let _ = self.cancel();
        if let Some(mut helper) = self.helper.take() {
            let _ = std::thread::Builder::new().name("run-helper-reap".into()).spawn(move || { let _ = helper.wait(); });
        }
    }
}
