//! Whether this device takes test shards and sends them, and which interpreter and checkout run them.
//!
//! Being a member of the pool is the whole rule: a device takes tests from, and sends tests to, every other member that came in through a
//! person (`Pool::vouched`), with no grant, no approval and no list. `<state>/shards.json` holds the one thing a person may change on a
//! device: `off`, which stops the next upload and the next send at once. The file is absent on a device nobody changed: that is `on`. A file
//! that cannot be read counts as `off`, never as `on`. Changing it is `shard_consent` on the local API, for any registered session.

use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::error::{Error, Result};
use crate::fsutil::write_atomic;
use crate::node::Node;
use crate::row::is_line;

pub const FILE: &str = "shards.json";
/// The file inside a checkout the executor is started from; a `repo` that lacks it is refused.
pub const EXECUTOR: &str = "src/poolhouse/fleet/shard_exec.py";

/// Whether this device takes test shards and sends them.
#[derive(Serialize, Deserialize, Clone, Copy, Debug, Default, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    /// Takes tests from every vouched member and sends them to every vouched member: the default.
    #[default]
    On,
    /// Takes none and sends none: a person opted this device out.
    Off,
}

impl Mode {
    pub fn parse(text: &str) -> Result<Mode> {
        match text {
            "on" => Ok(Mode::On),
            "off" => Ok(Mode::Off),
            _ => Err(Error::Invalid("mode is on or off".into())),
        }
    }

    pub fn word(self) -> &'static str {
        match self {
            Mode::On => "on",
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
    /// Who last changed it (`board/name`) and when.
    pub by: String,
    pub at_ms: u64,
}

/// The interpreter and checkout the process that started this node named (`--shard-python`, `--shard-repo`): what runs a shard here
/// unless a person named others. Nothing a peer sends changes them.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Places {
    pub python: String,
    pub repo: String,
    /// Whether the process that started this node can box a received test run (`--shard-boxed`) so that it cannot read this device's keys and
    /// credentials. A device that cannot takes no test run, and still sends its own.
    pub boxed: bool,
}

/// What a device that cannot box a received run says to the one that asks.
pub const UNBOXED: &str = "this device cannot yet box a received test run, so it takes none (a run could read its keys and credentials); it still sends its own";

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

    /// Whether this device takes the tests of ``fp`` now, and sends tests to it: this device is not opted out, and both it and ``fp`` are members a
    /// person vouched for. A device that joined under policy `open` is not, so it takes nobody's tests and sends none, whoever founded the pool it
    /// joined; and a member that was put out or left is not an active member at all.
    pub fn reaches(&self, node: &Node, fp: &str) -> bool {
        self.mode == Mode::On && node.members.vouched(fp) && node.members.vouched(&node.cert.fingerprint())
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

pub fn save(dir: &Path, consent: &Consent) -> Result<()> {
    write_atomic(&dir.join(FILE), &serde_json::to_vec(consent)?)
}
