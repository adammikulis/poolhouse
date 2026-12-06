//! Names and tokens. A session gets one neutral readable name per board, made from a suffix
//! of the hash of its native identity; model and harness are separate metadata. The node stamps every write with
//! the name its token resolves to, so no request ever says who it is.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::error::{Error, Result};
use crate::fsutil::{hex, random_hex, sha256_hex, write_atomic};
use crate::lineage::{running, shares, Anchor, ENFORCED};

pub const SHORT: usize = 6;
pub const MAX_IDENTITIES: usize = 10_000;
const MAX_TOKENS_PER_NAME: usize = 8;
/// How many tokens a node keeps; when it is full, the tokens of sessions idle for `IDLE_MS` make room.
pub const MOST_TOKENS: usize = 2048;
pub const IDLE_MS: u64 = 30 * 24 * 3600 * 1000;

/// The lower-case model family of an exact model id (`agent` when it names none).
pub fn family_word(model: &str) -> &'static str {
    let model = model.to_lowercase();
    let model = model.rsplit('/').next().unwrap_or("");
    if model.starts_with("claude-") {
        "claude"
    } else if ["gpt-", "chatgpt-", "o1", "o3", "o4"].iter().any(|p| model.starts_with(p)) {
        "chatgpt"
    } else if model.starts_with("qwen") || model.starts_with("thinkingcap-qwen") {
        "qwen"
    } else {
        "agent"
    }
}

/// The full identity of a native session: SHA-256 of harness, a NUL, and the session id.
pub fn digest(harness: &str, session: &str) -> String {
    hex(&Sha256::digest(format!("{harness}\0{session}").as_bytes()))
}

/// How far a session's model id is believed: what it said, or what the node checked.
#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum ModelState {
    Unknown,
    Claimed,
    /// A subagent that named no model runs the one its parent runs.
    Inherited,
    Verified,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Ident {
    pub digest: String,
    pub family: String,
    pub parent: String,
    pub model: String,
    pub model_state: ModelState,
    pub harness: String,
    pub retired: bool,
    /// Why a retired session ended: empty, ``done`` or ``idle`` for an ordinary end (the session comes back when it registers), ``revoked`` or
    /// ``forged`` for a cause (a block its parent placed on purpose: it does not come back).
    #[serde(default)]
    pub retired_reason: String,
    /// Whether this is the person's own session, made by `register_person`; no claim sets it and no other device's entry carries it.
    #[serde(default)]
    pub person: bool,
    /// The parent was read from native metadata and not proven by the parent's own token: shown so until that parent registers the session.
    /// It gates nothing: a review counts for any session other than its authors, wherever it stands in the tree.
    #[serde(default)]
    pub provisional: bool,
    /// Wall milliseconds of the last request this session made (written at most every 30 s).
    pub seen_ms: u64,
    /// Wall milliseconds when this session was first registered on this board: of two main sessions of one terminal, the older is the one the
    /// person started, and the later is its helper (`Registry::helper_of_a_live_session`).
    #[serde(default)]
    pub since_ms: u64,
    /// The processes the session was registered from (`lineage`); empty when they were not known.
    #[serde(default)]
    pub lineage: Vec<Anchor>,
    /// Changes whenever this session ends, returns or moves, invalidating approvals for its earlier state.
    #[serde(default)]
    pub incarnation: String,
    /// How far the session has read its inbox: the furthest cursor it presented when it read it, by origin.
    #[serde(default)]
    pub inbox_read: BTreeMap<String, u64>,
}

/// The harness and model of the person's own session, set by `register_person` and by no other call.
pub const PERSON_HARNESS: &str = "poolhouse-ui";
pub const PERSON_MODEL: &str = "person";

/// Whether ``harness`` (as `clean` keeps it) names the person's own session.
pub fn is_person_harness(harness: &str) -> bool {
    harness.eq_ignore_ascii_case(PERSON_HARNESS)
}

/// The folder of the state directory that keeps the person's secrets, which the harness's deny lists keep from a process an agent started (it is the
/// account's own, and any other process of the account reads it), and the file in it
/// that holds the secret of the person's own session: the node makes it once and reads it back at each `register_person`.
pub const PERSON_DIR: &str = "person";
const PERSON_SECRET: &str = "ui.secret";

/// Where the secret of the person's own session is kept in the state directory ``dir``.
pub fn person_secret_path(dir: &Path) -> PathBuf {
    dir.join(PERSON_DIR).join(PERSON_SECRET)
}

/// Make the secret of the person's own session in ``dir`` when there is none: 32 random bytes only the account can read.
pub fn ensure_person_secret(dir: &Path) -> Result<()> {
    let path = person_secret_path(dir);
    if path.exists() {
        return Ok(());
    }
    crate::fsutil::private_dir(&dir.join(PERSON_DIR))?;
    write_atomic(&path, random_hex(32)?.as_bytes())
}

/// Whether ``proof`` is the secret of the person's own session of the node of ``dir``: read from the file at each call, compared in constant time.
pub fn proves_person(dir: &Path, proof: &str) -> bool {
    let Ok(kept) = std::fs::read_to_string(person_secret_path(dir)) else { return false };
    let kept = kept.trim();
    kept.len() == 64 && kept.len() == proof.len() && kept.bytes().zip(proof.bytes()).fold(0u8, |d, (a, b)| d | (a ^ b)) == 0
}

/// The most characters of a model id or harness name that are kept.
pub const MOST_WORD: usize = 48;

/// A model id or harness name as it is kept: letters, digits and `._/-`, at most `MOST_WORD` of them, anything else a hyphen. A session
/// chooses these strings and they are put in the words a person reads, so whatever it sends is made harmless here and is shown as
/// unverified unless the node checked it.
pub fn clean(text: &str) -> Result<String> {
    Ok(text.trim().chars().take(MOST_WORD).map(|c| if c.is_ascii_alphanumeric() || "._/-".contains(c) { c } else { '-' }).collect())
}

/// A model id as it is kept: the trimmed claim when it is 1 to 80 characters of letters, digits and `._:/+@-` starting with a letter
/// or digit. Valid ids are retained exactly; anything else is no model, so no sentence a session
/// writes reaches a reader through it.
pub fn clean_model(text: &str) -> Result<String> {
    let text = text.trim();
    let first = text.chars().next().is_some_and(|c| c.is_ascii_alphanumeric());
    let id = first && text.len() <= 80 && text.chars().all(|c| c.is_ascii_alphanumeric() || "._:/+@-".contains(c));
    Ok(if id { text.to_string() } else { String::new() })
}

/// The names of one board.
pub struct Registry {
    path: PathBuf,
    names: BTreeMap<String, Ident>,
}

impl Registry {
    pub fn open(path: &Path) -> Result<Registry> {
        let names = match std::fs::read(path) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("names unreadable: {e}")))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => BTreeMap::new(),
            Err(e) => return Err(e.into()),
        };
        Ok(Registry { path: path.into(), names })
    }

    pub fn contains(&self, name: &str) -> bool {
        self.names.contains_key(name)
    }

    pub fn get(&self, name: &str) -> Option<&Ident> {
        self.names.get(name)
    }

    /// The main session ``name`` belongs to: the top of the chain of sessions that started it, which the node knows from who registered
    /// whom and not from anything a session says about itself.
    pub fn root(&self, name: &str) -> String {
        let mut at = name;
        for _ in 0..16 {
            match self.names.get(at) {
                Some(i) if !i.parent.is_empty() => at = i.parent.as_str(),
                _ => break,
            }
        }
        at.to_string()
    }

    pub fn all(&self) -> &BTreeMap<String, Ident> {
        &self.names
    }

    /// What the share of a log is kept under for ``name``: the process tree its main session was registered from, or that main session
    /// alone when no tree is known.
    pub fn tree(&self, name: &str) -> String {
        let root = self.root(name);
        match self.names.get(&root).and_then(|i| crate::lineage::tree_of(&i.lineage)) {
            Some(top) => format!("tree:{}:{}", top.pid, top.start),
            None => format!("session:{root}"),
        }
    }

    /// Put ``name`` back as it was before a registration that was refused: ``before`` is what the registry held for it, nothing when it
    /// was new.
    pub fn restore(&mut self, name: &str, before: Option<Ident>) -> Result<()> {
        match before {
            Some(ident) => self.names.insert(name.into(), ident),
            None => self.names.remove(name),
        };
        self.save()
    }

    fn save(&self) -> Result<()> {
        write_atomic(&self.path, &serde_json::to_vec(&self.names)?)
    }

    /// The name already given to this native session, if any.
    pub fn find(&self, harness: &str, session: &str) -> Option<&str> {
        let full = digest(harness, session);
        self.names.iter().find(|(_, i)| i.digest == full).map(|(n, _)| n.as_str())
    }

    /// Record what a session says it runs on; a verified model is never lowered to a claim. The person's session keeps the harness and
    /// model the node gave it, and no other session takes that harness.
    pub fn claim_model(&mut self, name: &str, model: &str, harness: &str) -> Result<bool> {
        let (model, harness) = (clean_model(model)?, clean(harness)?);
        let ident = self.names.get_mut(name).ok_or_else(|| Error::Denied("no such session".into()))?;
        if ident.person {
            if (!model.is_empty() && model != ident.model) || (!harness.is_empty() && harness != ident.harness) {
                return Err(Error::Denied("the person's session is named by the node".into()));
            }
        } else if is_person_harness(&harness) {
            return Err(Error::Denied(format!("the harness {PERSON_HARNESS} is the person's own session, which only the person's own call registers")));
        }
        let new_harness = if harness.is_empty() { ident.harness.clone() } else { harness };
        let (new, state) = match (model.is_empty(), ident.model_state) {
            (true, state) => (ident.model.clone(), state),
            (false, ModelState::Verified) if model == ident.model => (model, ModelState::Verified),
            (false, ModelState::Verified) => return Err(Error::Denied("the model of this session was verified; a claim cannot change it".into())),
            (false, _) => (model, ModelState::Claimed),
        };
        let changed = (new.as_str(), new_harness.as_str(), state) != (ident.model.as_str(), ident.harness.as_str(), ident.model_state);
        (ident.model, ident.harness, ident.model_state) = (new, new_harness, state);
        if changed {
            self.save()?;
        }
        Ok(changed)
    }

    /// Record that the node checked ``name`` runs ``model``; only the node's own checks call this.
    pub fn verify_model(&mut self, name: &str, model: &str) -> Result<()> {
        let model = clean_model(model)?;
        let ident = self.names.get_mut(name).ok_or_else(|| Error::Denied("no such session".into()))?;
        (ident.model, ident.model_state) = (model, ModelState::Verified);
        self.save()
    }

    /// Mark ``name`` as the person's own session; only `Node::register_person` calls this.
    pub fn mark_person(&mut self, name: &str) -> Result<()> {
        let ident = self.names.get_mut(name).ok_or_else(|| Error::Denied("no such session".into()))?;
        if !ident.person {
            ident.person = true;
            self.save()?;
        }
        Ok(())
    }

    /// Record inferred parentage, or its establishment by the actual authenticated parent.
    pub fn set_provisional(&mut self, name: &str, provisional: bool) -> Result<()> {
        let ident = self.names.get_mut(name).ok_or_else(|| Error::Denied("no such session".into()))?;
        if ident.provisional != provisional {
            ident.provisional = provisional;
            self.save()?;
        }
        Ok(())
    }

    /// Mark ``name`` retired for ``reason`` (``done``, ``revoked`` or ``forged``); true when it was not already.
    pub fn retire(&mut self, name: &str, reason: &str) -> Result<bool> {
        let incarnation = random_hex(16)?;
        let ident = self.names.get_mut(name).ok_or_else(|| Error::Denied("no such session".into()))?;
        let fresh = !ident.retired;
        ident.retired = true;
        ident.retired_reason = reason.into();
        ident.incarnation = incarnation;
        self.save()?;
        Ok(fresh)
    }

    /// Note that ``name`` was just active, writing at most every 30 seconds.
    pub fn touch(&mut self, name: &str, now_ms: u64) -> Result<()> {
        match self.names.get_mut(name) {
            Some(i) if now_ms >= i.seen_ms + 30_000 => {
                i.seen_ms = now_ms;
                self.save()
            }
            _ => Ok(()),
        }
    }

    /// Note that ``name`` read its inbox from ``cursor`` on: what is before it was read. Written only when it moved.
    pub fn note_inbox_read(&mut self, name: &str, cursor: &BTreeMap<String, u64>) -> Result<()> {
        let Some(ident) = self.names.get_mut(name) else { return Ok(()) };
        let mut moved = false;
        for (origin, seq) in cursor {
            let seen = ident.inbox_read.entry(origin.clone()).or_insert(0);
            if *seq > *seen {
                *seen = *seq;
                moved = true;
            }
        }
        if moved { self.save() } else { Ok(()) }
    }

    /// ``name`` and everything below it by parent links.
    pub fn descendants(&self, name: &str) -> Vec<String> {
        let mut out = Vec::new();
        let mut frontier = vec![name.to_string()];
        while let Some(top) = frontier.pop() {
            for (n, i) in &self.names {
                if i.parent == top && !out.contains(n) {
                    out.push(n.clone());
                    frontier.push(n.clone());
                }
            }
        }
        out
    }

    pub fn len(&self) -> usize {
        self.names.len()
    }

    pub fn is_empty(&self) -> bool {
        self.names.is_empty()
    }

    /// Whether the session ``name``, registered with no parent, is the helper of an older main session of its own terminal that still runs: a
    /// registration with no parent token is a claim to be a main session, and a helper that was told to claim it (an instruction it took from
    /// outside content) shares the terminal of the session that started it. The older session is the one the person started; it still runs while a
    /// process of the lineage it registered from other than the terminal's own leader (the shell, which outlives every harness) runs. A main
    /// session of another terminal, a retired one, the person's own and a lineage the node could not read are never the older one.
    pub fn helper_of_a_live_session(&self, name: &str) -> bool {
        let Some(me) = self.names.get(name) else { return false };
        if !ENFORCED || me.person || !me.parent.is_empty() || me.lineage.is_empty() {
            return false;
        }
        self.names.iter().any(|(other_name, other)| {
            other_name != name && other.parent.is_empty() && !other.person && !other.retired
                && (other.since_ms, other_name.as_str()) < (me.since_ms, name)
                && shares(&other.lineage, &me.lineage) && running(&other.lineage[..other.lineage.len() - 1])
        })
    }

    /// The unique name of this session, recorded so no later session takes the same one. The same session always gets the same name back
    /// (`Assigned::created` is true when it is new), from whichever process registers it (`admit`); a session whose short suffix collides
    /// with another's gets a longer one.
    pub fn assign(&mut self, who: Who, model: &str, state: ModelState, now_ms: u64, lineage: &[Anchor]) -> Result<Assigned> {
        let Who { harness, session, parent } = who;
        if session.is_empty() || harness.is_empty() {
            return Err(Error::Denied("a session name needs the native harness and session id".into()));
        }
        let (full, word) = (digest(harness, session), family_word(model));
        let model = clean_model(model)?;
        let known = self.names.iter().find(|(_, i)| i.digest == full).map(|(n, _)| n.clone());
        if let Some(name) = known {
            let moved = self.admit(&name, (parent, lineage), now_ms)?;
            return Ok(Assigned { name, created: false, moved });
        }
        if self.names.len() >= MAX_IDENTITIES {
            return Err(crate::limits::refuse("this board holds as many sessions as it may", MAX_IDENTITIES, "MAX_IDENTITIES", "identity.rs"));
        }
        let name = (SHORT..=full.len()).step_by(2).map(|w| format!("agent-{}", &full[..w])).find(|n| !self.names.contains_key(n))
            .ok_or_else(|| crate::limits::refuse("no free name is left for this session", format!("names of {SHORT} to {} characters", full.len()), "SHORT", "identity.rs"))?;
        let state = if model.is_empty() { ModelState::Unknown } else { state };
        self.names.insert(name.clone(), Ident {
            digest: full, family: word.into(), parent: parent.into(), model, model_state: state, harness: clean(harness)?,
            retired: false, retired_reason: String::new(), person: false, provisional: false, seen_ms: now_ms, since_ms: now_ms, lineage: lineage.to_vec(), incarnation: random_hex(16)?, inbox_read: BTreeMap::new(),
        });
        self.save()?;
        Ok(Assigned { name, created: true, moved: false })
    }

    /// Register the session ``name`` again from ``lineage`` under ``parent``; true when the session moved to ``lineage``. A registration of a known session never
    /// fails for the process it comes from, since a person has nothing to do about that:
    ///
    /// - a session that ended (``done``) or was retired idle comes back to life, from wherever its harness runs it now, under a new incarnation
    ///   and bound to the lineage that registers it (a subagent comes back under its own parent only);
    /// - a main session registered from a lineage none of whose processes runs any more, or from none that was recorded, moves to the lineage
    ///   registering it: a terminal that was closed, a session resumed in another, a daemon;
    /// - a main session registered from a lineage that still runs is not moved by a process of another: that one is a live sibling, it gets a
    ///   token bound to its own lineage, and the session's grants stay with the lineage that runs it (`grants::lineage_allows`);
    /// - a request whose process could not be read registers and moves nothing: its token spends no grant.
    ///
    /// What stays refused is a block placed on purpose: a session its parent ended for cause (``revoked`` or ``forged``).
    fn admit(&mut self, name: &str, (parent, lineage): (&str, &[Anchor]), now_ms: u64) -> Result<bool> {
        let known = self.names.get(name).expect("found above");
        if known.parent != parent {
            return Err(Error::Denied(format!("{name} is already registered under another parent")));
        }
        let (back, cause) = (known.retired, known.retired_reason.clone());
        if back && matches!(cause.as_str(), "revoked" | "forged") {
            return Err(Error::Denied(format!("{name} was ended for cause ({cause}) by its parent and stays ended: a block placed on purpose is not lifted by registering again. \
                                              Its parent starts a new subagent, and a new session of a harness has a name of its own")));
        }
        let from_here = ENFORCED && !lineage.is_empty();
        let moves = !back && parent.is_empty() && from_here && !shares(&known.lineage, lineage) && !running(&known.lineage);
        if !back && !moves {
            return Ok(false);
        }
        let incarnation = random_hex(16)?;
        let known = self.names.get_mut(name).expect("found above");
        if back {
            (known.retired, known.retired_reason, known.seen_ms) = (false, String::new(), now_ms);
        }
        if from_here {
            known.lineage = lineage.to_vec();
        }
        known.incarnation = incarnation;
        self.save()?;
        Ok(moves)
    }

    /// Move the main session ``name`` to ``lineage``: it is registered from there from now on.
    pub fn rebind(&mut self, name: &str, lineage: &[Anchor]) -> Result<()> {
        let incarnation = random_hex(16)?;
        let ident = self.names.get_mut(name).ok_or_else(|| Error::Denied("no such session".into()))?;
        if ident.retired || !ident.parent.is_empty() {
            return Err(Error::Denied("only a main session that has not retired is moved".into()));
        }
        ident.lineage = lineage.to_vec();
        ident.incarnation = incarnation;
        self.save()
    }
}

/// What `Registry::assign` did for a registration.
pub struct Assigned {
    pub name: String,
    /// The session had no name before.
    pub created: bool,
    /// The session was registered before and moved to the lineage that registered it now: the one it had has ended or was never known.
    pub moved: bool,
}

/// The native session a registration names: its harness, its id and the parent it registers under (empty for a main session).
#[derive(Clone, Copy)]
pub struct Who<'a> {
    pub harness: &'a str,
    pub session: &'a str,
    pub parent: &'a str,
}

/// Where a token leads: a board and a name on it.
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
pub struct Holder {
    pub board: String,
    pub name: String,
}

/// A token as the file keeps it: whose it is, when in order of issue it was made, and the lineage it was registered from
/// (empty when none was recorded: such a token spends no grant, and the session registers again from a readable process).
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
struct Held {
    #[serde(flatten)]
    holder: Holder,
    #[serde(default)]
    seq: u64,
    #[serde(default)]
    lineage: Vec<Anchor>,
}

/// The tokens of this node, kept as hashes in a file only its owner reads.
pub struct Tokens {
    path: PathBuf,
    held: BTreeMap<String, Held>,
    next: u64,
    most: usize,
}

impl Tokens {
    pub fn open(path: &Path) -> Result<Tokens> {
        let held: BTreeMap<String, Held> = match std::fs::read(path) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("tokens unreadable: {e}")))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => BTreeMap::new(),
            Err(e) => return Err(e.into()),
        };
        let next = held.values().map(|h| h.seq).max().map_or(1, |n| n + 1);
        Ok(Tokens { path: path.into(), held, next, most: MOST_TOKENS })
    }

    /// A fresh random token for ``board``/``name`` bound to ``lineage``, returned once and never stored. A name holds at most a
    /// few tokens; past them the oldest goes, except the first the name was given, which only the end of the session (or a
    /// move of the session, `rebind`) takes away. A node holds `MOST_TOKENS` at most.
    pub fn issue(&mut self, board: &str, name: &str, lineage: &[Anchor]) -> Result<String> {
        let holder = Holder { board: board.into(), name: name.into() };
        let mut same: Vec<(u64, String)> = self.held.iter().filter(|(_, h)| h.holder == holder).map(|(k, h)| (h.seq, k.clone())).collect();
        same.sort();
        let dropped = (same.len() + 1).saturating_sub(MAX_TOKENS_PER_NAME).min(same.len().saturating_sub(1));
        if self.held.len() + 1 > self.most + dropped {
            return Err(crate::limits::refuse("this node holds as many tokens as it may", self.most, "MOST_TOKENS", "identity.rs"));
        }
        for (_, old) in same.iter().skip(1).take(dropped) {
            self.held.remove(old);
        }
        let token = random_hex(32)?;
        self.held.insert(Tokens::key(&token), Held { holder, seq: self.next, lineage: lineage.to_vec() });
        self.next += 1;
        write_atomic(&self.path, &serde_json::to_vec(&self.held)?)?;
        Ok(token)
    }

    /// Drop every token of ``board``/``name``; how many there were.
    pub fn revoke_name(&mut self, board: &str, name: &str) -> Result<usize> {
        let before = self.held.len();
        self.held.retain(|_, h| !(h.holder.board == board && h.holder.name == name));
        let gone = before - self.held.len();
        if gone > 0 {
            write_atomic(&self.path, &serde_json::to_vec(&self.held)?)?;
        }
        Ok(gone)
    }

    /// Drop the tokens of ``board``/``name`` that were registered from a lineage no process of which runs (or none was recorded): the tokens of
    /// a session that moved off a lineage that ended. A token of a lineage that still runs stays. How many were dropped.
    pub fn revoke_unrunning(&mut self, board: &str, name: &str) -> Result<usize> {
        self.revoke_where_held(&|h, lineage| h.board == board && h.name == name && !running(lineage))
    }

    /// Who ``token`` belongs to.
    pub fn resolve(&self, token: &str) -> Option<&Holder> {
        self.held.get(&Tokens::key(token)).map(|h| &h.holder)
    }

    /// What a token is kept under: its hash.
    pub fn key(token: &str) -> String {
        sha256_hex(token.as_bytes())
    }

    /// Who the token kept under ``key`` belongs to, and the lineage it was registered from.
    pub fn bound(&self, key: &str) -> Option<(&Holder, &[Anchor])> {
        self.held.get(key).map(|h| (&h.holder, h.lineage.as_slice()))
    }

    /// The lineage ``token`` was registered from; empty when none was recorded.
    pub fn lineage_of(&self, token: &str) -> Option<&[Anchor]> {
        self.bound(&Tokens::key(token)).map(|(_, lineage)| lineage)
    }

    pub fn len(&self) -> usize {
        self.held.len()
    }

    pub fn is_empty(&self) -> bool {
        self.held.is_empty()
    }

    /// Drop every token whose holder ``gone`` names; how many there were.
    pub fn revoke_where(&mut self, gone: &dyn Fn(&Holder) -> bool) -> Result<usize> {
        self.revoke_where_held(&|holder, _| gone(holder))
    }

    fn revoke_where_held(&mut self, gone: &dyn Fn(&Holder, &[Anchor]) -> bool) -> Result<usize> {
        let before = self.held.len();
        self.held.retain(|_, h| !gone(&h.holder, &h.lineage));
        let ended = before - self.held.len();
        if ended > 0 {
            write_atomic(&self.path, &serde_json::to_vec(&self.held)?)?;
        }
        Ok(ended)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn model_identity_keeps_neutral_names_exact_models_and_native_harnesses() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("identities.json");
        let mut names = Registry::open(&path).unwrap();
        let made = names.assign(Who { harness: "opencode", session: "native-qwen", parent: "" },
            "Qwen3.8-Flash-Next-UD-IQ2_XS-00001-of-00003.gguf", ModelState::Claimed, 1, &[]).unwrap();
        assert!(made.name.starts_with("agent-"));
        assert_eq!(names.get(&made.name).unwrap().harness, "opencode");
        assert_eq!(names.get(&made.name).unwrap().model, "Qwen3.8-Flash-Next-UD-IQ2_XS-00001-of-00003.gguf");
        assert!(names.claim_model(&made.name, "gpt-6:high+local@1", "opencode").unwrap());
        let ident = names.get(&made.name).unwrap();
        assert_eq!((&*ident.model, &*ident.family, &*ident.harness), ("gpt-6:high+local@1", "qwen", "opencode"));
        assert!(names.claim_model(&made.name, "other-model", "").unwrap());
        assert_eq!(names.get(&made.name).unwrap().harness, "opencode");
        let again = names.assign(Who { harness: "opencode", session: "native-qwen", parent: "" },
            "Qwen3.8-Flash", ModelState::Claimed, 2, &[]).unwrap();
        assert_eq!(again.name, made.name);
        let reopened = Registry::open(&path).unwrap();
        assert_eq!(reopened.get(&made.name).unwrap().model, "other-model");
        assert_eq!(reopened.get(&made.name).unwrap().harness, "opencode");
        assert_eq!(clean_model(&"x".repeat(80)).unwrap(), "x".repeat(80));
        assert_eq!(clean_model("<model>").unwrap(), "");
    }

    #[test]
    fn a_token_keeps_the_lineage_it_was_made_for_across_a_reopen_and_a_node_holds_a_bounded_number() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("tokens.json");
        let from = [Anchor { pid: 7, start: 9 }, Anchor { pid: 3, start: 1 }];
        let mut tokens = Tokens::open(&path).unwrap();
        tokens.most = 12;
        let first = tokens.issue("demo", "claude-aaaaaa", &from).unwrap();
        assert_eq!(tokens.lineage_of(&first), Some(&from[..]));
        let again = Tokens::open(&path).unwrap();
        assert_eq!(again.lineage_of(&first), Some(&from[..]), "the lineage outlasts a restart");
        assert_eq!(again.bound(&Tokens::key(&first)).map(|(h, _)| h.name.as_str()), Some("claude-aaaaaa"));
        for i in 1..12 {
            tokens.issue("demo", &format!("claude-{i:06}"), &[]).unwrap();
        }
        assert!(matches!(tokens.issue("demo", "claude-one-more", &[]), Err(Error::Quota(_))), "a full node issues no more tokens");
        assert_eq!(tokens.len(), 12);
    }

    #[test]
    fn the_tokens_of_idle_sessions_are_dropped_by_a_predicate_and_the_rest_stay() {
        let dir = tempfile::tempdir().unwrap();
        let mut tokens = Tokens::open(&dir.path().join("tokens.json")).unwrap();
        let (keep, drop) = (tokens.issue("demo", "claude-aaaaaa", &[]).unwrap(), tokens.issue("demo", "claude-bbbbbb", &[]).unwrap());
        assert_eq!(tokens.revoke_where(&|h| h.name == "claude-bbbbbb").unwrap(), 1);
        assert!(tokens.resolve(&keep).is_some() && tokens.resolve(&drop).is_none());
    }
}
