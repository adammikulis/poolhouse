//! The poolhouse daemon: the one already answering on the port, or one started here.

use std::io::{Read, Write};
use std::net::{Shutdown, TcpStream};
use std::path::Path;
use std::time::{Duration, Instant};

use crate::identity;
use tauri::AppHandle;
use tauri_plugin_shell::process::CommandChild;
use tauri_plugin_shell::ShellExt;

const SIDECAR: &str = "poolhouse-headless";
const CONNECT_TIMEOUT: Duration = Duration::from_millis(500);
/// How long a daemon that accepted the connection has to answer: `/health` reads the device first, which on a loaded
/// Mac has taken 17 s and on a loaded Windows PC 6 s. Giving up sooner starts a second daemon on a port that is taken.
const ANSWER_TIMEOUT: Duration = Duration::from_secs(30);
const HEALTH_SECONDS: u64 = 60;
const HEALTH_BYTES: u64 = 1024 * 1024;
const STOP_GRACE: Duration = Duration::from_secs(30);

#[cfg(test)]
#[path = "daemon_tests.rs"]
mod tests;

/// Whether our daemon answers `/health` on this port: one that proves, from the secret kept
/// in `root`, that it is the daemon of this installation and not another process on the port.
pub fn healthy(port: u16, root: &Path) -> bool {
    let addr = format!("127.0.0.1:{port}").parse();
    let Ok(addr) = addr else { return false };
    let Some(challenge) = identity::challenge() else {
        return false;
    };
    let Ok(mut sock) = TcpStream::connect_timeout(&addr, CONNECT_TIMEOUT) else {
        return false;
    };
    let _ = sock.set_read_timeout(Some(ANSWER_TIMEOUT));
    let request = format!(
        "GET /health HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n{}: {challenge}\r\n\r\n",
        identity::HEADER
    );
    if sock.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut response = Vec::new();
    let read = Read::by_ref(&mut sock).take(HEALTH_BYTES + 1).read_to_end(&mut response);
    let _ = sock.shutdown(Shutdown::Both);
    // the secret is read after the answer: the daemon makes it while handling the challenge
    let Some(secret) = identity::secret(root) else {
        return false;
    };
    read.is_ok()
        && response.len() <= HEALTH_BYTES as usize
        && valid_health(&response, &identity::expected(&secret, &challenge))
}

fn valid_health(response: &[u8], proof: &str) -> bool {
    let Some(split) = response.windows(4).position(|part| part == b"\r\n\r\n") else {
        return false;
    };
    let headers = String::from_utf8_lossy(&response[..split]);
    let status: Vec<_> = headers.lines().next().unwrap_or("").split_whitespace().collect();
    if status.len() < 2 || !matches!(status[0], "HTTP/1.0" | "HTTP/1.1") || status[1] != "200" {
        return false;
    }
    let Ok(body) = serde_json::from_slice::<serde_json::Value>(&response[split + 4..]) else {
        return false;
    };
    body["ok"].as_bool() == Some(true)
        && body["name"].as_str().is_some()
        && body["slots"].as_u64().is_some()
        && body["free"].as_u64().is_some()
        && body["busy"].as_bool().is_some()
        && body["proof"].as_str().is_some_and(|said| identity::same(said, proof))
}

/// Block until the daemon answers, or give up.
pub fn wait_for_health(port: u16, root: &Path) -> bool {
    let deadline = Instant::now() + Duration::from_secs(HEALTH_SECONDS);
    while Instant::now() < deadline {
        if healthy(port, root) {
            return true;
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    false
}

/// How a started daemon's wait ended.
#[derive(Debug, PartialEq, Eq)]
pub(crate) enum Wait {
    Answered,
    Exited,
    TimedOut,
}

/// Poll `answers` until it says yes, the process `running` watches has ended, or `limit` has passed.
/// A slow cold start is waited for as long as the process lives; one that has ended is not.
pub(crate) fn answered_while(
    mut answers: impl FnMut() -> bool,
    mut running: impl FnMut() -> bool,
    limit: Duration,
    poll: Duration,
) -> Wait {
    let deadline = Instant::now() + limit;
    loop {
        if answers() {
            return Wait::Answered;
        }
        if !running() {
            // it may have answered just before it handed over and ended
            return if answers() { Wait::Answered } else { Wait::Exited };
        }
        if Instant::now() >= deadline {
            return Wait::TimedOut;
        }
        std::thread::sleep(poll);
    }
}

/// Start a daemon on this port and wait for it to answer. On Windows the installed runtime's own
/// daemon is started when there is one: it is the device's daemon, which the command line, agents
/// and the logon task share, so it is left running when the window closes and `None` comes back.
/// Otherwise the sidecar beside the app is started, and handed back for `stop` on exit.
pub fn start(app: &AppHandle, port: u16, root: &str) -> Result<Option<CommandChild>, String> {
    #[cfg(windows)]
    if let Some(program) = installed(Path::new(root)) {
        let mut child = start_installed(&program, port, root)?;
        let running = || matches!(child.try_wait(), Ok(None));
        return match answered_while(|| healthy(port, Path::new(root)), running, INSTALLED_START, Duration::from_millis(250)) {
            Wait::Answered => Ok(None),
            Wait::Exited => Err(format!("{} ended without answering on port {port}", program.display())),
            Wait::TimedOut => Err(format!("{} did not answer on port {port} within {} seconds", program.display(), INSTALLED_START.as_secs())),
        };
    }
    start_sidecar(app, port, root).map(Some)
}

/// How long a living installed daemon is given to answer: its first start on a device prepares its runtime.
#[cfg(windows)]
const INSTALLED_START: Duration = Duration::from_secs(600);

/// The installed runtime's daemon command for this root: `<state>/bin/poolhouse-traind.exe`,
/// where `root` is `<state>/traind`.
#[cfg(windows)]
pub(crate) fn installed(root: &Path) -> Option<std::path::PathBuf> {
    let program = root.parent()?.join("bin").join(RUNTIME_DAEMON);
    program.is_file().then_some(program)
}

#[cfg(windows)]
const RUNTIME_DAEMON: &str = "poolhouse-traind.exe";

/// Start the installed daemon with no console window. The handle is only watched: dropping it
/// leaves the process running past this app.
#[cfg(windows)]
fn start_installed(program: &Path, port: u16, root: &str) -> Result<std::process::Child, String> {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
    Command::new(program)
        .args(["--port", &port.to_string(), "--root", root])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .creation_flags(CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)
        .spawn()
        .map_err(|e| format!("could not start {}: {e}", program.display()))
}

fn start_sidecar(app: &AppHandle, port: u16, root: &str) -> Result<CommandChild, String> {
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
