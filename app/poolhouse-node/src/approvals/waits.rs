//! The actions a person chose to approve on their phone, and the one phone key that decides them.
//!
//! Every choice starts off. A chosen action waits: the node refuses it until a grant that the phone's key signed covers it, so a request
//! nobody answers means it does not happen, and a grant signed by any other key (this device's own, which a program of the account can read)
//! counts for nothing while the choice stands. The waits only add a condition: every check the action already has still applies, so an
//! approval never overrides a protection.
//!
//! The choices are made on the phone and signed by its key (P-256 in the phone's keystore, usable only with the phone unlocked). Only a
//! device the computer's person marked as their own (`device_trust`, which an agent is refused) may sign them; a guest's or another
//! person's device cannot. The first of those to choose something becomes the one that decides, and after that only that key changes the
//! choices. They lapse when the pool removes the phone or the person stops counting it as theirs.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};

use crate::error::{Error, Result};
use crate::fsutil::write_atomic;
use crate::gov::keys::Claim;
use crate::grants::person::{fingerprint_of, verifies_p256, P256};
use crate::grants::Scope;
use crate::membership::Status;
use crate::node::Node;
use crate::row::canonical;

/// What the phone's key signs to say which actions of one device wait for it.
pub const DOMAIN: &str = "poolhouse/approval-waits/v1\n";

/// The actions a person may choose: each is an act of this device's node that `gate` stops.
pub const WAITABLE: [&str; 6] = ["file_delete", "link_read", "link_write", "link_remove", "board_share", "pool_leave"];

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Approver {
    /// The certificate fingerprint of the phone.
    pub device: String,
    /// The fingerprint of the phone's key, as `persons` knows it.
    pub key: String,
    pub actions: BTreeSet<String>,
    /// The time the phone signed: a signature older than this one is not taken again.
    pub at_ms: u64,
}

pub struct Waits {
    path: PathBuf,
    held: Option<Approver>,
}

impl Waits {
    pub fn open(path: &Path) -> Result<Waits> {
        let held = match std::fs::read(path) {
            Ok(bytes) => Some(serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("the chosen waits are unreadable: {e}")))?),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
            Err(e) => return Err(e.into()),
        };
        Ok(Waits { path: path.into(), held })
    }

    /// The phone that decides, unless the pool removed it or the person stopped counting it as their own. A device that left its pool keeps
    /// what was chosen.
    pub fn approver<'a>(&'a self, node: &Node) -> Option<&'a Approver> {
        self.held.as_ref().filter(|a| {
            node.members.get(&a.device).is_none_or(|d| d.status == Status::Active)
                && (node.members.is_unfounded() || node.device_trust.devices(&node.members.id).contains(&a.device))
        })
    }

    /// The key that alone lets ``action`` happen, when the person chose that it waits.
    pub fn key_for<'a>(&'a self, node: &Node, action: &str) -> Option<&'a str> {
        self.approver(node).filter(|a| a.actions.contains(action)).map(|a| a.key.as_str())
    }
}

/// Whether ``resource`` names one thing, so that an approval of ``action`` covers that and nothing else. Leaving the pool has no target.
pub fn exact(action: &str, resource: &str) -> bool {
    action == "pool_leave" || (!resource.ends_with('*') && match action {
        "link_read" | "link_write" | "board_share" => resource.split_once('>').is_some_and(|(a, b)| !a.is_empty() && !b.is_empty()),
        _ => !resource.is_empty(),
    })
}

/// The board of a `board_share` that names none: all of them. No board has this name.
const EVERY_BOARD: &str = "+";

/// What a request for ``action`` on ``resource`` does, in the words the phone signs, naming the real boards, device and direction.
pub fn describe(node: &Node, action: &str, resource: &str) -> Result<String> {
    if !exact(action, resource) {
        return Err(Error::Invalid(format!("{action} waits for the person's phone, so name exactly what it is for: run the refused command again and it prints the resource.")));
    }
    let (from, to) = resource.split_once('>').unwrap_or((resource, ""));
    Ok(match action {
        "link_read" => format!("Let the board {to} read the board {from}, in every channel the link names. It cannot write."),
        "link_write" => format!("Let the board {to} read and write into the board {from}, in every channel the link names."),
        "link_remove" => {
            let link = node.links.all().iter().find(|l| l.id == resource).ok_or_else(|| Error::Invalid("There is no link with that id.".into()))?;
            format!("End the link {resource}, by which the board {} {} the board {}.", link.to, if link.write { "reads and writes into" } else { "reads" }, link.from)
        }
        "board_share" => {
            let name = crate::membership::sentence_name(node.members.get(to).map_or("", |d| d.name.as_str()), to);
            let board = if from == EVERY_BOARD { "every board".into() } else { format!("the board {from}") };
            format!("Share {board} of this computer with the device {name} (certificate {}).", to.chars().filter(char::is_ascii_hexdigit).take(16).collect::<String>())
        }
        _ => crate::approvals::content::sentence(action, resource),
    })
}

/// The bytes the phone's key ``key`` signs: the actions of the device ``node`` that wait, at ``at_ms``.
pub fn bytes(node: &str, key: &str, actions: &BTreeSet<String>, at_ms: u64) -> Vec<u8> {
    format!("{DOMAIN}{}", canonical(&json!({"op": "approval_waits", "node": node, "key": key, "actions": actions, "at_ms": at_ms}))).into_bytes()
}

/// What this device's waits are, for a client.
pub fn shown(node: &Node) -> Value {
    let held = node.waits.approver(node);
    json!({"waitable": WAITABLE, "actions": held.map(|a| a.actions.clone()).unwrap_or_default(),
           "approver": held.map(|a| json!({"device": a.device, "key": a.key})), "device": node.cert.fingerprint()})
}

/// Take the choices the phone ``device`` signed. ``person`` says a person's own session of this device carries them.
pub fn set(node: &mut Node, person: bool, p: &Map<String, Value>) -> Result<Value> {
    let text = |k: &str| p.get(k).and_then(Value::as_str).unwrap_or("");
    let (device, public, sig) = (text("device"), text("public"), text("sig"));
    if !person {
        return Err(Error::Denied("Only the person's own session carries a phone's choices.".into()));
    }
    let actions: BTreeSet<String> = p.get("actions").and_then(|v| serde_json::from_value(v.clone()).ok())
        .ok_or_else(|| Error::Invalid("actions is a list of actions".into()))?;
    if let Some(other) = actions.iter().find(|a| !WAITABLE.contains(&a.as_str())) {
        return Err(Error::Invalid(format!("{} is not an action that can wait", other.chars().filter(char::is_ascii_graphic).take(40).collect::<String>())));
    }
    let member = node.members.get(device).is_some_and(|d| d.status == Status::Active && d.by != "open");
    if device == node.cert.fingerprint() || !member {
        return Err(Error::Denied("Only an invited member of this pool answers for this device.".into()));
    }
    if !node.device_trust.devices(&node.members.id).contains(device) {
        return Err(Error::Denied("This computer has not been told that this phone is yours, so nothing changed. On the computer open Pool and choose \"This is my device\" for it.".into()));
    }
    let key = fingerprint_of(P256, public)?;
    let at_ms = crate::grants::calls::fresh(node, p, "at_ms")?;
    if !verifies_p256(public, &bytes(&node.cert.fingerprint(), &key, &actions, at_ms), sig) {
        return Err(Error::Denied("That signature does not match these choices, so nothing changed.".into()));
    }
    if node.waits.approver(node).is_none() && actions.is_empty() {
        return Ok(shown(node)); // choosing nothing takes no phone's place
    }
    if let Some(held) = node.waits.approver(node) {
        if held.key != key {
            return Err(Error::Denied("Another phone already answers for this device, so nothing changed. It answers until the pool removes it.".into()));
        }
        if at_ms <= held.at_ms {
            return Err(Error::Denied("Those choices are older than the ones held, so nothing changed.".into()));
        }
    }
    node.persons.add_claimed_key(P256, public, "the phone that approves", node.now_ms(), Claim::phone_keystore())?;
    let held = Approver { device: device.into(), key, actions, at_ms };
    write_atomic(&node.waits.path, &serde_json::to_vec(&held)?)?;
    let said = held.actions.iter().cloned().collect::<Vec<_>>().join(",");
    node.waits.held = Some(held);
    node.approvals.notify_change();
    node.record_event("approval.waits", device, &format!("the phone chose the actions that wait: {}", if said.is_empty() { "none" } else { &said }))?;
    Ok(shown(node))
}

/// The act the method ``method`` on ``board`` with ``p`` is, when a person can choose that it waits: the action and exactly what it is on.
fn act(method: &str, board: &str, p: &Map<String, Value>) -> Option<(&'static str, String)> {
    let text = |k: &str| p.get(k).and_then(Value::as_str).unwrap_or("");
    Some(match method {
        "file_delete" => ("file_delete", text("handle").into()),
        "link" => (if text("mode") == "rw" { "link_write" } else { "link_read" }, format!("{board}>{}", text("to"))),
        "unlink" => ("link_remove", text("id").into()),
        "board_share" if p.get("shared") == Some(&Value::Bool(true)) => {
            let of = if text("board").is_empty() { EVERY_BOARD } else { text("board") };
            ("board_share", format!("{of}>{}", text("device")))
        }
        "pool_leave" => ("pool_leave", String::new()),
        _ => return None,
    })
}

/// Refuse the call ``method`` while its action waits for the phone and no grant the phone approved covers it for this session.
pub fn gate(node: &mut Node, method: &str, board: &str, token: &str, p: &Map<String, Value>) -> Result<()> {
    let Some((action, resource)) = act(method, board, p) else { return Ok(()) };
    if node.waits.key_for(node, action).is_none() {
        return Ok(());
    }
    if let Some(holder) = node.tokens.resolve(token).cloned() {
        if crate::grants::check(node, &holder, action, &Scope::on(&resource))? {
            return Ok(());
        }
    }
    let ask = if resource.is_empty() { action.to_string() } else { format!("'{action}:{}'", resource.chars().filter(char::is_ascii_graphic).take(120).collect::<String>()) };
    Err(Error::Denied(format!("{action} waits for the person's approval on their phone, so nothing was done. Ask with `poolhouse-workspace approval request {ask}`, \
                               show the person the number it prints, and run this again once they approved.")))
}
