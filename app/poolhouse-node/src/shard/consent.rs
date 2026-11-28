//! Whether this device takes test shards and sends them, and which interpreter and checkout run them.
//!
//! Being in a pool a person made secure is what turns it on: a device takes tests from, and sends tests to, the members a person
//! vouched for (`Pool::vouched`), with no step in between. `<state>/shards.json` holds what a person changed on this device, and is read at
//! every request, so switching a device off stops the next upload at once. The file is absent on a device nobody changed: that is the
//! default, `on`. A file that cannot be read counts as `off`, never as the default. Changing it is `shard_consent` on the local API, which
//! needs the person's grant and writes an audit entry to the pool board.

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::{Error, Result};
use crate::fsutil::write_atomic;
use crate::node::Node;
use crate::row::is_line;

pub const FILE: &str = "shards.json";
/// The file inside a checkout the executor is started from; a `repo` that lacks it is refused.
pub const EXECUTOR: &str = "src/poolhouse/fleet/shard_exec.py";

/// How this device treats the tests other devices send, and whether its own sessions need a grant to send tests.
#[derive(Serialize, Deserialize, Clone, Copy, Debug, Default, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    /// Takes tests from every member a person vouched for, and sends them to those members with no grant: the default.
    #[default]
    On,
    /// Asks first: takes tests only from the devices a person allowed one by one (a typed yes each), and a session sends only with a `shard_call` grant.
    Gated,
    /// Takes none and, as in `gated`, sends only with a grant.
    Off,
}

impl Mode {
    pub fn parse(text: &str) -> Result<Mode> {
        match text {
            "on" => Ok(Mode::On),
            "gated" => Ok(Mode::Gated),
            "off" => Ok(Mode::Off),
            _ => Err(Error::Invalid("mode is on, gated or off".into())),
        }
    }

    pub fn word(self) -> &'static str {
        match self {
            Mode::On => "on",
            Mode::Gated => "gated",
            Mode::Off => "off",
        }
    }
}

#[derive(Serialize, Deserialize, Clone, Debug, Default, PartialEq, Eq)]
#[serde(default, deny_unknown_fields)]
pub struct Consent {
    pub mode: Mode,
    /// A person's own interpreter for shards: absolute, and Python 3.13. Empty: the one the node was started with (`Places`).
    pub python: String,
    /// A person's own checkout, where the executor code comes from (never from a sender). Empty: the one the node was started with.
    pub repo: String,
    /// The accept list: fingerprints of the members a person named, whose tests this device takes in `on` and in `gated`.
    pub allowed: Vec<String>,
    /// Fingerprints of the members a person refused: their tests are not taken in any mode.
    pub denied: Vec<String>,
    /// Who last changed it (`board/name`) and when.
    pub by: String,
    pub at_ms: u64,
}

/// The interpreter and checkout the process that started this node named (`--shard-python`, `--shard-repo`): what runs a shard here
/// unless a person named others. Nothing a peer sends and nothing the local API holds changes them.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Places {
    pub python: String,
    pub repo: String,
}

/// The saved consent; the default (on) when there is none.
pub fn load(dir: &Path) -> Result<Consent> {
    match std::fs::read(dir.join(FILE)) {
        Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("{FILE} is unreadable: {e}"))),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Consent::default()),
        Err(e) => Err(e.into()),
    }
}

/// The saved consent, or `off` when the file cannot be read: a device that cannot tell what its person chose takes nothing.
pub fn load_or_off(dir: &Path) -> Consent {
    load(dir).unwrap_or_else(|_| Consent { mode: Mode::Off, ..Consent::default() })
}

impl Consent {
    /// This consent with the starter's interpreter and checkout where a person named none.
    pub fn placed(mut self, places: &Places) -> Consent {
        if self.python.is_empty() {
            self.python = places.python.clone();
        }
        if self.repo.is_empty() {
            self.repo = places.repo.clone();
        }
        self
    }

    /// The reason the interpreter and checkout cannot run a shard; Ok when they can be tried.
    pub fn usable(&self) -> Result<()> {
        if self.python.is_empty() || self.repo.is_empty() {
            return Err(Error::Invalid("this device's node was started with no Python 3.13 and checkout for shards: `python -m poolhouse.testfarm.consent on --python PATH --repo PATH` names them".into()));
        }
        check_places(&self.python, &self.repo)
    }

    /// Whether this device takes the tests of ``fp`` now. Never a device that is not an active member, and never one a person refused; then
    /// `off` takes none, `gated` takes the devices on the accept list, and `on` takes those and every member a person vouched for, provided this
    /// device is itself one (a device that joined under policy `open` takes nobody's tests by default, whoever founded the pool it joined).
    pub fn takes_from(&self, node: &Node, fp: &str) -> bool {
        if self.mode == Mode::Off || !node.members.is_active(fp) || self.denied.iter().any(|d| d == fp) {
            return false;
        }
        self.allowed.iter().any(|a| a == fp) || (self.mode == Mode::On && node.members.vouched(fp) && node.members.vouched(&node.cert.fingerprint()))
    }

    /// Whether a session of this device may send tests to ``fp`` with no `shard_call` grant: the mode is `on` and both devices are vouched members.
    pub fn sends_to(&self, node: &Node, fp: &str) -> bool {
        self.mode == Mode::On && node.members.vouched(&node.cert.fingerprint()) && node.members.vouched(fp)
    }
}

fn absolute(text: &str) -> bool {
    let b = text.as_bytes();
    text.starts_with('/') || (b.len() > 2 && b[0].is_ascii_alphabetic() && b[1] == b':' && matches!(b[2], b'/' | b'\\'))
}

/// Check the interpreter and checkout a person named; the reason when one cannot be used.
pub fn check_places(python: &str, repo: &str) -> Result<()> {
    for (what, text) in [("python", python), ("repo", repo)] {
        if text.is_empty() || text.len() > 500 || !is_line(text) || !absolute(text) || text.contains("..") {
            return Err(Error::Invalid(format!("{what} is one absolute path with no .. in it")));
        }
    }
    if !Path::new(python).is_file() {
        return Err(Error::Invalid(format!("python {python} is not a file on this device")));
    }
    if !Path::new(repo).join(EXECUTOR).is_file() {
        return Err(Error::Invalid(format!("repo {repo} has no {EXECUTOR}: name this device's own checkout")));
    }
    Ok(())
}

/// Take ``fp`` off both lists (a member put out of the pool); whether it was on one.
pub fn forget(dir: &Path, fp: &str) -> Result<bool> {
    let mut saved = load(dir)?;
    let before = (saved.allowed.len(), saved.denied.len());
    saved.allowed.retain(|a| a != fp);
    saved.denied.retain(|d| d != fp);
    let changed = (saved.allowed.len(), saved.denied.len()) != before;
    if changed {
        save(dir, &saved)?;
    }
    Ok(changed)
}

pub fn save(dir: &Path, consent: &Consent) -> Result<()> {
    write_atomic(&dir.join(FILE), &serde_json::to_vec(consent)?)
}
