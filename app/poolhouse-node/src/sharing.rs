//! With which member devices this device shares each of its boards. The device that serves a board decides, for a list, a pull and a
//! push, and its own sync keeps to the same answer; nothing a member says changes it, and the choices are never replicated.
//!
//! A member a person or an admission signer let in is shared the device board (`pool`) unless this device says otherwise, and a project's board
//! only once it is shared (`board_share`). A member nobody vouched for (it joined an `open` pool without a code) is shared nothing until then.
//!
//! Who may say (`may`): the person's own session, for any board, every board and any member; a main session, for the one project's board it is on,
//! with an invited member. An unattended agent, a subagent or job session and a session of another board are refused at once, and every choice
//! and every refusal is written on the device board with who asked.
//!
//! Sharing one project's board also writes an offer on the device board that names the other device, the board and its folder, and withholding it
//! writes the withdrawal. `project_offers` reads the offers that name this device, and takes each as the word of the device whose node wrote it: a
//! session writes messages and notes, never such an entry. An offer says where a board is; it shares nothing.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::cert::{board_fingerprint, valid_fingerprint};
use crate::error::{Error, Result};
use crate::fsutil::write_atomic;
use crate::identity::Holder;
use crate::membership::Status;
use crate::node::Node;
use crate::poolops::POOL_BOARD;
use crate::row::{valid_name, Kind};

/// The grant, and the ticket operation, that changes a choice.
pub const SHARE: &str = "board_share";
/// The record of a `board_share` this node refused.
const REFUSED: &str = "board_share_refused";
/// The entry that tells one device which board it is offered, and the one that takes the offer back.
const OFFER: &str = "project_offer";
const WITHDRAWN: &str = "project_withdrawn";
/// The most characters of a folder's name an offer carries.
const MOST_FOLDER: usize = 80;
/// How the record names a device that nobody vouched for: every admit that stands for it was signed for a device that joined without a code.
const UNVOUCHED: &str = "open";
const UNATTENDED: &str = "an unattended agent (an agent job or a board's local agent), and what it starts, shares no board and reads no offer";

/// What this device chose for one member: for every board, and for single boards over that.
#[derive(Serialize, Deserialize, Default)]
struct Choice {
    /// Whether the device was a guest when this was chosen: a choice made for a device of the owner's gives a guest nothing.
    #[serde(default)]
    guest: bool,
    #[serde(default)]
    every: Option<bool>,
    #[serde(default)]
    boards: BTreeMap<String, bool>,
}

#[derive(Serialize, Deserialize, Default)]
struct File {
    pool: String,
    devices: BTreeMap<String, Choice>,
}

/// The choices made in one pool, kept in one atomically replaced file.
pub struct Sharing {
    path: PathBuf,
    file: File,
    /// Whether the runner of an unattended agent above a request refuses it: so on the account's own node, which is the setup such an agent is
    /// limited on. A node on a state of its own (a test's) is not, so an agent runs the tests it was given.
    pub limits_runners: bool,
}

impl Sharing {
    /// The choices in ``path``. A file that cannot be read stops the node: reading it as empty would share a board that was withheld.
    pub fn open(path: &Path) -> Result<Sharing> {
        let file = match std::fs::read(path) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("{} unreadable: {e}", path.display())))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => File::default(),
            Err(e) => return Err(e.into()),
        };
        let limits_runners = path.parent().is_some_and(crate::presence::on_real_home);
        Ok(Sharing { path: path.into(), file, limits_runners })
    }

    /// What was chosen for ``board`` and the device ``fingerprint`` in ``pool``; None when nothing was.
    fn chosen(&self, pool: &str, fingerprint: &str, board: &str, guest: bool) -> Option<bool> {
        let choice = self.file.devices.get(fingerprint).filter(|c| self.file.pool == pool && c.guest == guest)?;
        choice.boards.get(board).copied().or(choice.every)
    }

    /// Share ``board`` with the device, or withhold it; without a board, every board, which replaces the choices for single ones.
    fn set(&mut self, pool: &str, fingerprint: &str, board: Option<&str>, shared: bool, guest: bool) -> Result<()> {
        if self.file.pool != pool {
            self.file = File { pool: pool.into(), devices: BTreeMap::new() };
        }
        let choice = self.file.devices.entry(fingerprint.into()).or_default();
        if choice.guest != guest {
            *choice = Choice { guest, ..Choice::default() };
        }
        match board {
            Some(board) => {
                choice.boards.insert(board.into(), shared);
            }
            None => *choice = Choice { guest, every: Some(shared), boards: BTreeMap::new() },
        }
        write_atomic(&self.path, &serde_json::to_vec(&self.file)?)
    }
}

impl Node {
    /// Whether this device shares ``board`` with the device ``fingerprint``: an active member, by this device's choice, else the device board
    /// alone, and that only to a member someone vouched for.
    pub fn shares(&self, board: &str, fingerprint: &str) -> bool {
        let Some(device) = self.members.get(fingerprint).filter(|d| d.status == Status::Active) else { return false };
        // the pool board names projects, sessions, approval requests and keys: no choice of anyone's gives a guest it
        if board == POOL_BOARD && self.members.is_guest(fingerprint) {
            return false;
        }
        self.sharing.chosen(&self.members.id, fingerprint, board, self.members.is_guest(fingerprint)).unwrap_or(board == POOL_BOARD && device.by != UNVOUCHED)
    }

    /// The boards of this device that it shares with the device ``fingerprint``.
    pub fn boards_shared_with(&self, fingerprint: &str) -> Vec<String> {
        self.boards.keys().filter(|board| self.shares(board, fingerprint)).cloned().collect()
    }

    /// Whether this device gives ``fingerprint`` anything: its device board, or any board it holds.
    pub fn shares_any(&self, fingerprint: &str) -> bool {
        self.shares(POOL_BOARD, fingerprint) || !self.boards_shared_with(fingerprint).is_empty()
    }

    /// The name of the folder of the project ``board``, as an offer carries it; None when no folder of this computer is that project.
    fn folder_of(&self, board: &str) -> Option<String> {
        let place = self.projects.get(board)?.sources.iter().find(|s| matches!(s.kind.as_str(), "git" | "folder"))?;
        Some(shown(&place.path.file_name()?.to_string_lossy()))
    }
}

fn shown(folder: &str) -> String {
    folder.chars().filter(|c| !c.is_control()).take(MOST_FOLDER).collect()
}

fn text<'a>(p: &'a Map<String, Value>, key: &str) -> Result<&'a str> {
    match p.get(key) {
        None => Ok(""),
        Some(Value::String(s)) => Ok(s),
        _ => Err(Error::Invalid(format!("{key} is text"))),
    }
}

/// Whether the request comes from below the runner of an unattended agent; a process the system does not name is taken to.
fn unattended(node: &Node) -> bool {
    node.sharing.limits_runners && node.asking.peer.pid.is_none_or(crate::unattended::below_runner)
}

/// Why ``holder`` may not make this choice, or None where it may.
fn may(node: &mut Node, holder: &Holder, device: &str, board: &str, shared: bool) -> Option<&'static str> {
    if unattended(node) {
        return Some(UNATTENDED);
    }
    if crate::presence::person_session(node, holder) {
        return None;
    }
    if board.is_empty() {
        Some("only the person's own session shares or withholds every board of this computer: name the board of this session's project")
    } else if board == POOL_BOARD {
        Some("the device board is shared or withheld by the person's own session only")
    } else if holder.board != board {
        Some("a board is shared by a session of that board, and this session is on another")
    } else if !crate::presence::main_session(node, holder) {
        Some("a subagent or job session shares no board: ask the session that started it")
    } else if shared && node.members.get(device).is_some_and(|d| d.by == UNVOUCHED) {
        Some("that device joined without a code: only the person's own session shares a board with it")
    } else if shared && node.members.is_guest(device) {
        Some("that device is a guest: only the person's own session gives a guest a board")
    } else {
        None
    }
}

/// The local `board_share`: shares a board of this device with another member, or withholds it, for whoever `may`.
pub fn call(node: &mut Node, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let (device, board, ticket) = (text(p, "device")?, text(p, "board")?, text(p, "ticket")?);
    let shared = p.get("shared").and_then(Value::as_bool).ok_or_else(|| Error::Invalid("shared is true or false".into()))?;
    if !valid_fingerprint(device) || device == node.cert.fingerprint() || !node.members.is_active(device) {
        return Err(Error::Invalid("boards are shared with another active member of this pool, named by its fingerprint".into()));
    }
    if !board.is_empty() && !node.boards.contains_key(board) {
        return Err(Error::Invalid("this device holds no board of that name".into()));
    }
    let holder = crate::poolapi::session(node, token)?;
    let by = format!("{}/{}", holder.board, holder.name);
    let what = if board.is_empty() { "every board".into() } else { format!("the board {board}") };
    if let Some(why) = may(node, &holder, device, board, shared) {
        node.record_event(REFUSED, device, &format!("{what} refused to {by}, asked by {by}: {why}"))?;
        return Err(Error::Denied(why.into()));
    }
    if !ticket.is_empty() {
        let mut args = p.clone();
        args.remove("ticket");
        node.spend_op(&by, ticket, SHARE, &args)?;
    }
    let pool = node.members.id.clone();
    let guest = node.members.is_guest(device);
    if shared && guest && board == POOL_BOARD {
        return Err(Error::Denied("That device is a guest, and a guest is never given the pool board.".into()));
    }
    node.sharing.set(&pool, device, (!board.is_empty()).then_some(board), shared, guest)?;
    node.record_event(SHARE, device, &format!("{what} {} by {by}", if shared { "shared" } else { "withheld" }))?;
    if !shared {
        node.record_event(WITHDRAWN, device, &json!({"board": board}).to_string())?;
    } else if let Some(folder) = node.folder_of(board) {
        node.record_event(OFFER, device, &json!({"board": board, "folder": folder}).to_string())?;
    }
    Ok(json!({"device": device, "board": board, "shared": shared}))
}

/// The local `project_offers`: the boards the other devices of this pool offer this one, each as the node of that device wrote it on the device
/// board. Only a device a person or an admission signer let in is listened to.
pub fn offers(node: &mut Node, token: &str) -> Result<Value> {
    crate::poolapi::session(node, token)?;
    if unattended(node) {
        return Err(Error::Denied(UNATTENDED.into()));
    }
    let me = node.cert.fingerprint();
    // by the key a device signs its rows with: the certificate fingerprint and the name the pool lists it under
    let members: BTreeMap<String, (String, String)> = node.members.devices().into_iter()
        .filter(|d| d.status == Status::Active && d.by != UNVOUCHED && d.fingerprint != me)
        .filter_map(|d| Some((board_fingerprint(&d.der()?).ok()?, (d.fingerprint, d.name))))
        .collect();
    let mut said = Vec::new();
    if let Some(hosted) = node.boards.get(POOL_BOARD) {
        let own = hosted.board.origin();
        for origin in hosted.board.origins().into_iter().filter(|o| o != own) {
            let Some(from) = hosted.board.writer_fingerprint(&origin).and_then(|key| members.get(&key)) else { continue };
            let rows = hosted.board.rows(&origin).iter().filter(|r| r.kind == Kind::Audit && r.actor == "node" && r.body["subject"] == me.as_str());
            said.extend(rows.filter(|r| r.body["event"] == OFFER || r.body["event"] == WITHDRAWN).map(|r| (r.hlc.clone(), r.seq, from, r.body.clone())));
        }
    }
    said.sort_by(|a, b| (&a.0, a.1).cmp(&(&b.0, b.1)));
    let mut open: BTreeMap<(&(String, String), String), String> = BTreeMap::new();
    for (_, _, from, body) in &said {
        let Some(detail) = body["detail"].as_str().and_then(|d| serde_json::from_str::<Value>(d).ok()) else { continue };
        let Some(board) = detail["board"].as_str() else { continue };
        if body["event"] == WITHDRAWN {
            if board.is_empty() {
                open.retain(|(device, _), _| device != from);
            }
            open.remove(&(*from, board.to_string()));
        } else if valid_name(board) && board != POOL_BOARD {
            open.insert((*from, board.to_string()), shown(detail["folder"].as_str().unwrap_or("")));
        }
    }
    let offers: Vec<Value> = open.into_iter().map(|(((device, name), board), folder)| json!({"device": device, "name": name, "board": board, "folder": folder})).collect();
    Ok(json!({"offers": offers}))
}
