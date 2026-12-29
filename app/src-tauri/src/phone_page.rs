//! The calls of the phone's own page, answered by the daemon on this phone. The page is bundled in the app, so its `/ui/` requests
//! come here (`app/poolhouse-phone/src/shim.js`) and go on to `127.0.0.1` with a signed-in session the app holds and the page never
//! sees. The daemon proves it is this app's own (`identity`) before the app gives it the launch secret or anything a person typed.

use std::collections::{BTreeMap, HashMap};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{Shutdown, TcpStream};
use std::path::PathBuf;
use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant};

use base64::{engine::general_purpose::STANDARD, Engine};

use crate::{identity, launch};

/// What the page is told while the daemon is not answering yet. A request answered this way was not acted on.
pub const STARTING: &str = "Poolhouse on this phone is starting. Try again in a moment.";
/// What the page is told while the person has the phone's node turned off.
pub const OFF: &str = "This phone's node is off. Turn it on under Pool.";
/// How long a page's request waits for a daemon that is starting: the app's first run unpacks its Python before it.
pub const PATIENCE: Duration = Duration::from_secs(90);
const PAUSE: Duration = Duration::from_millis(250);
/// The request headers a page may send on: the session, the origin and the length are the app's to say.
const PASSED: [&str; 4] = ["accept", "content-type", "last-event-id", "cache-control"];
/// The answer headers the page is given; never `set-cookie`.
const RETURNED: [&str; 4] = ["content-type", "cache-control", "content-disposition", "etag"];
const COOKIE: &str = "poolhouse_ui";
const CONNECT_TIMEOUT: Duration = Duration::from_secs(5);
/// How long the daemon has to start its answer: joining a pool speaks to another device first.
const HEAD_TIMEOUT: Duration = Duration::from_secs(180);
const HEAD_BYTES: u64 = 64 * 1024;

/// Whether `url` is the app's own page: the only one that may ask this phone's daemon anything. A linked computer's pages
/// (`computer.localhost`) show what that computer and its models write.
pub fn own_page(url: &tauri::Url) -> bool {
    matches!(url.scheme(), "http" | "https") && url.host_str() == Some("tauri.localhost") && url.port().is_none()
}

/// `attempt`, again while it says the daemon is starting, for as long as `patience`: the page asks once when it opens.
pub fn waiting<T>(patience: Duration, mut attempt: impl FnMut() -> Result<T, String>) -> Result<T, String> {
    let end = Instant::now() + patience;
    loop {
        match attempt() {
            Err(why) if why == STARTING && Instant::now() < end => std::thread::sleep(PAUSE),
            done => return done,
        }
    }
}

/// Only the daemon's page routes, on one request line.
pub fn served(method: &str, path: &str) -> bool {
    matches!(method, "GET" | "HEAD" | "POST" | "PUT" | "PATCH" | "DELETE")
        && path.starts_with("/ui/")
        && !path.contains("..")
        && path.bytes().all(|byte| byte.is_ascii_graphic())
}

/// The daemon's answer: its status, the headers the page may have, the body as it arrives and the connection, for giving up on it.
pub struct Answer {
    pub status: u16,
    pub headers: BTreeMap<String, String>,
    pub body: Box<dyn Read + Send>,
    pub connection: TcpStream,
}

struct Head {
    status: u16,
    headers: Vec<(String, String)>,
}

/// This phone's daemon, as the app asks it: where its records are, and the session of the app's own page.
pub struct Daemon {
    root: PathBuf,
    session: Mutex<Option<String>>,
    /// The requests still being answered, by the page's id of each.
    pub running: Mutex<HashMap<String, TcpStream>>,
}

impl Daemon {
    pub fn new(root: PathBuf) -> Self {
        Self { root, session: Mutex::new(None), running: Mutex::new(HashMap::new()) }
    }

    fn held(&self) -> std::sync::MutexGuard<'_, Option<String>> {
        self.session.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Ask the daemon for `path` as the signed-in page. A session the daemon no longer knows (it started again) is opened anew.
    pub fn ask(&self, method: &str, path: &str, headers: &BTreeMap<String, String>, body: &[u8]) -> Result<Answer, String> {
        if !served(method, path) {
            return Err("The phone's page may ask only for Poolhouse's own page routes.".into());
        }
        let (port, _) = launch::recorded(&self.root).ok_or(STARTING)?;
        // The daemon proves itself before it is given anything: the session, the launch secret or a body a person wrote (a join code).
        // One that stopped or started again may have left its port to another program, so every request asks.
        if !identity::healthy(port, &self.root) {
            return Err(STARTING.into());
        }
        let held = self.held().clone();
        let session = match held {
            Some(session) => session,
            None => self.sign_in(port)?,
        };
        let answer = send(port, method, path, &session, headers, body)?;
        if answer.status != 401 {
            return Ok(answer);
        }
        *self.held() = None;
        if !identity::healthy(port, &self.root) {
            return Err(STARTING.into());
        }
        let session = self.sign_in(port)?;
        send(port, method, path, &session, headers, body)
    }

    /// A page session, opened with a launch ticket as the computer's own window opens its.
    fn sign_in(&self, port: u16) -> Result<String, String> {
        let ticket = launch::session_ticket(&self.root, port).ok_or(STARTING)?;
        let body = serde_json::json!({ "ticket": ticket }).to_string();
        let content = BTreeMap::from([("content-type".to_string(), "application/json".to_string())]);
        let (head, _, _) = exchange(port, "POST", "/ui/session", "", &content, body.as_bytes())?;
        let session = head
            .headers
            .iter()
            .filter(|(name, _)| name == "set-cookie")
            .find_map(|(_, value)| value.split(';').next()?.trim().strip_prefix(COOKIE)?.strip_prefix('='))
            .filter(|_| head.status == 200)
            .ok_or("The daemon on this phone did not let its own app sign in.")?
            .to_string();
        *self.held() = Some(session.clone());
        Ok(session)
    }
}

fn exchange(
    port: u16, method: &str, path: &str, session: &str, headers: &BTreeMap<String, String>, body: &[u8],
) -> Result<(Head, BufReader<TcpStream>, TcpStream), String> {
    let broke = |error: std::io::Error| format!("The daemon on this phone did not answer: {error}");
    let address = std::net::SocketAddr::from(([127, 0, 0, 1], port));
    let mut socket = TcpStream::connect_timeout(&address, CONNECT_TIMEOUT).map_err(|_| STARTING.to_string())?;
    socket.set_read_timeout(Some(HEAD_TIMEOUT)).map_err(broke)?;
    let mut request = format!("{method} {path} HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nX-Poolhouse-UI: 1\r\nContent-Length: {}\r\n", body.len());
    if !session.is_empty() {
        request.push_str(&format!("Cookie: {COOKIE}={session}\r\n"));
    }
    for (name, value) in headers {
        let name = name.to_ascii_lowercase();
        if PASSED.contains(&name.as_str()) && !value.contains(['\r', '\n']) {
            request.push_str(&format!("{name}: {value}\r\n"));
        }
    }
    request.push_str("\r\n");
    socket.write_all(request.as_bytes()).and_then(|()| socket.write_all(body)).map_err(broke)?;
    let connection = socket.try_clone().map_err(broke)?;
    let mut reader = BufReader::new(socket);
    let head = read_head(&mut reader).map_err(broke)?;
    Ok((head, reader, connection))
}

fn read_head(reader: &mut BufReader<TcpStream>) -> std::io::Result<Head> {
    let bad = || std::io::Error::other("its answer was not HTTP");
    let mut lines = reader.take(HEAD_BYTES);
    let mut line = String::new();
    lines.read_line(&mut line)?;
    let status = line.split_whitespace().nth(1).and_then(|word| word.parse().ok()).ok_or_else(bad)?;
    let mut headers = Vec::new();
    loop {
        line.clear();
        if lines.read_line(&mut line)? == 0 {
            return Err(bad());
        }
        let Some((name, value)) = line.trim_end().split_once(':') else {
            return if line.trim_end().is_empty() { Ok(Head { status, headers }) } else { Err(bad()) };
        };
        headers.push((name.to_ascii_lowercase(), value.trim().to_string()));
    }
}

fn send(port: u16, method: &str, path: &str, session: &str, headers: &BTreeMap<String, String>, body: &[u8]) -> Result<Answer, String> {
    let (head, reader, connection) = exchange(port, method, path, session, headers, body)?;
    // An answer may then take as long as it takes: a model writes when it writes.
    connection.set_read_timeout(None).map_err(|error| error.to_string())?;
    let length = head.headers.iter().find(|(name, _)| name == "content-length").and_then(|(_, value)| value.parse::<u64>().ok());
    let body: Box<dyn Read + Send> = match length {
        Some(length) => Box::new(reader.take(length)),
        None => Box::new(reader),
    };
    let headers = head.headers.into_iter().filter(|(name, _)| RETURNED.contains(&name.as_str())).collect();
    Ok(Answer { status: head.status, headers, body, connection })
}

/// Send the answer's body to the page as it arrives (`{"data": base64}`), then `{"end": true}`, or `{"error": why}` when it broke.
pub fn relay(daemon: &Daemon, id: &str, mut body: Box<dyn Read + Send>, say: impl Fn(serde_json::Value)) {
    let mut buffer = [0u8; 16 * 1024];
    loop {
        match body.read(&mut buffer) {
            Ok(0) => break say(serde_json::json!({ "end": true })),
            Ok(read) => say(serde_json::json!({ "data": STANDARD.encode(&buffer[..read]) })),
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => {}
            Err(error) => break say(serde_json::json!({ "error": format!("The daemon on this phone stopped answering: {error}") })),
        }
    }
    daemon.running.lock().unwrap_or_else(PoisonError::into_inner).remove(id);
}

/// Stop the answer the page calls `id`.
pub fn cancel(daemon: &Daemon, id: &str) {
    if let Some(connection) = daemon.running.lock().unwrap_or_else(PoisonError::into_inner).remove(id) {
        let _ = connection.shutdown(Shutdown::Both);
    }
}

#[cfg(test)]
#[path = "phone_page_tests.rs"]
mod tests;
