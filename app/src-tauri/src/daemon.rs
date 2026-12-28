//! The poolhouse daemon: the one already answering on the port, or one started here.

use std::path::Path;
use std::time::{Duration, Instant};

use crate::identity;
use tauri::AppHandle;
use tauri_plugin_shell::process::CommandChild;
use tauri_plugin_shell::ShellExt;

const SIDECAR: &str = "poolhouse-headless";
const HEALTH_SECONDS: u64 = 60;
const STOP_GRACE: Duration = Duration::from_secs(30);

#[cfg(test)]
#[path = "daemon_tests.rs"]
mod tests;

/// Block until the daemon answers, or give up.
pub fn wait_for_health(port: u16, root: &Path) -> bool {
    let deadline = Instant::now() + Duration::from_secs(HEALTH_SECONDS);
    while Instant::now() < deadline {
        if identity::healthy(port, root) {
            return true;
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    false
}

/// Start the sidecar daemon on this port and wait for it to answer.
pub fn start(app: &AppHandle, port: u16, root: &str) -> Result<CommandChild, String> {
    let command = app
        .shell()
        .sidecar(SIDECAR)
        .map_err(|e| format!("no {SIDECAR} beside the app: {e}"))?
        .args(["--port", &port.to_string(), "--root", root, "--no-browser"]);
    let (_events, child) = command
        .spawn()
        .map_err(|e| format!("could not start {SIDECAR}: {e}"))?;
    if !wait_for_health(port, Path::new(root)) {
        stop(child);
        return Err(format!("the daemon did not start on port {port}"));
    }
    Ok(child)
}

/// Whether a process with this id is still there.
#[cfg(unix)]
fn alive(pid: u32) -> bool {
    std::process::Command::new("/bin/kill")
        .args(["-0", &pid.to_string()])
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

/// Poll `alive` until it says no or `grace` has passed; true when the process is gone.
fn gone_within(alive: impl Fn() -> bool, grace: Duration, poll: Duration) -> bool {
    let deadline = Instant::now() + grace;
    while alive() {
        if Instant::now() >= deadline {
            return false;
        }
        std::thread::sleep(poll);
    }
    true
}

/// Stop a daemon this app started, and the worker the frozen launcher runs under it.
///
/// The daemon closes its stores on SIGTERM; killing it first would leave the graph store's
/// write-ahead log behind, so it is given `STOP_GRACE` to exit before anything stronger.
pub fn stop(child: CommandChild) {
    #[cfg(unix)]
    {
        let pid = child.pid();
        let _ = std::process::Command::new("/bin/kill")
            .args(["-TERM", &pid.to_string()])
            .status();
        if gone_within(|| alive(pid), STOP_GRACE, Duration::from_millis(100)) {
            return;
        }
    }
    let _ = child.kill();
}
