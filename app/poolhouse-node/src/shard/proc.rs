//! Retained executor and its cooperative cancellation channel.

use std::io::{self, Write};
use std::process::{Child, ChildStdin, Command, ExitStatus, Stdio};

/// A shard executor and the control pipe connected to that executor.
pub struct OwnedExecutor { child: Child, control: Option<ChildStdin> }
impl OwnedExecutor {
    pub fn spawn(command: &mut Command) -> io::Result<Self> {
        command.stdin(Stdio::piped());
        let mut child = command.spawn()?;
        let control = child.stdin.take().ok_or_else(|| io::Error::other("executor control unavailable"))?;
        Ok(Self { child, control: Some(control) })
    }
    /// Request cancellation through the retained executor's pipe.
    pub fn cancel(&mut self) -> io::Result<()> {
        if let Some(mut control) = self.control.take() { control.write_all(b"cancel\n")?; }
        Ok(())
    }
    pub fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> { self.child.try_wait() }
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
}
