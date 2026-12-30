//! The node's part of governance: founding a pool, admitting, removing, leaving, and the acts a person's key signs.
//!
//! An agent asks; the signature of a person's key (put to a `Signer`) is what makes an act true for everyone. A device signs by its
//! own key only where the table of acts says so: an `admit` of an open pool's member or of a live admission signer, and its own `leave`.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

use ed25519_dalek::{Signer as _, SigningKey};
use serde_json::{json, Value};

use crate::cert::{cert_fingerprint, valid_fingerprint};
use crate::device::Custody;
use crate::error::{Error, Result};
use crate::fsutil::hex;
use crate::grants::spec::SKEW_MS;
use crate::membership::{Device, Policy, Pool, Status};
use crate::node::Node;
use crate::poolops::wall_ms;

use super::act::{Act, ActSig, SigKind};
use super::charter::{floor_class, shown_whole, Charter, Class, First, Floors, Unit, NO_COUNTING_KEY, UNSHOWABLE_NAME};
use super::describe::{describe, founding_line, quoted};
use super::keys::{fingerprint_of, Alg, AdminKey, Claim, Level, Role};
use super::pool::{ActStatus, GovPool, Ingest};
use super::signer::{Signer, SignerKey};
use crate::presence::card::{Draft, Generated};

const MOST_REPLIES: usize = 8;

fn no_pool() -> Error {
    Error::say("denied", "This device is not in a pool yet; make one, or join one.", "approval", "ask-owner")
}

fn unknown_epoch() -> Error {
    declined("That act follows a charter this device does not hold.")
}

fn no_signer() -> Error {
    Error::say("denied", "I need your OK for that, and nothing here can ask you yet.", "approval", "ask-owner")
}

fn not_admin() -> Error {
    Error::say("denied", "None of the keys I can ask is an admin of this pool.", "approval", "ask-owner")
}

fn declined(why: &str) -> Error {
    Error::say("denied", why, "none", "stop")
}

/// What a member that did not make the pool says when asked to let a device in: where that is done, by the maker's name.
fn made_elsewhere(maker: &str) -> Error {
    Error::say("denied", &format!("This computer cannot add devices to the pool. Open Poolhouse on {}, the computer that made it, and choose Add my device.", quoted(maker)), "device", "ask-owner")
}

/// How many signers an act of ``kind`` needs: a class, or one key at the sensitive floor (`None`).
pub(super) fn class_of(kind: &str) -> Result<Option<Class>> {
    match kind {
        "admit" | "veto" => Ok(None),
        "cancel" | "delegate_end" => Ok(Some(Class::Routine)),
        "remove" | "window" => Ok(Some(Class::Sensitive)),
        "admin_add" | "admin_remove" | "set_threshold" | "set_holds" | "set_mode" | "set_floors" | "recovery_replace" | "delegate" => Ok(Some(Class::Governance)),
        _ => Err(Error::Invalid("a person's key signs an admit, a removal, a change of admins, thresholds or floors, an admission signer, a cancel or a veto".into())),
    }
}

/// The keys of ``signer`` that count in ``charter`` at the floor of ``floor`` (any admin key when none), one per person (or per key under
/// `unit: key`), at most ``need``.
fn keys_for(signer: &dyn Signer, charter: &Charter, floor: Option<Class>, need: usize, skip: &[&str]) -> Vec<SignerKey> {
    let mut seen: BTreeSet<String> = BTreeSet::new();
    let mut chosen = Vec::new();
    for key in signer.keys().into_iter().filter(|k| !skip.contains(&k.public.as_str())) {
        let Some(listed) = charter.admin(&key.public).filter(|l| l.role == Role::Admin && floor.is_none_or(|c| charter.counts(l, c))) else { continue };
        let who = if charter.thresholds.unit == Unit::Person { listed.person.clone() } else { key.public.clone() };
        if seen.len() < need && seen.insert(who) {
            chosen.push(key);
        }
    }
    chosen
}

fn sign_with(act: &mut Act, signer: &dyn Signer, keys: &[SignerKey], summary: &str) -> Result<()> {
    for key in keys {
        let sig = signer.sign(&key.public, &act.sign_bytes(), summary)?;
        act.add_signature(ActSig { kind: SigKind::Admin, key: key.public.clone(), sig });
    }
    Ok(())
}

fn device_sign(act: &mut Act, key: &SigningKey, fingerprint: &str) {
    let sig = hex(&key.sign(&act.sign_bytes()).to_bytes());
    act.add_signature(ActSig { kind: SigKind::Device, key: fingerprint.into(), sig });
}

/// The founding act of a call: the act itself, or the charter a person's keys accepted (the act is made of it); not both, not neither.
pub fn founding_act(act: Option<&Value>, charter: Option<&Value>) -> Result<Value> {
    match (act, charter) {
        (Some(act), None) => Ok(act.clone()),
        (None, Some(charter)) => {
            let c = Charter::read(charter).map_err(|e| declined(&e.to_string()))?;
            Ok(json!(c.found_act()))
        }
        _ => Err(Error::Invalid("a pool is founded by an act or by a charter, one of them".into())),
    }
}

/// The founding act in ``act`` and the charter it carries, as far as the charter itself says: nothing of this device is read.
fn charter_of(act: &Value) -> Result<(Act, Charter)> {
    let found: Act = serde_json::from_value(act.clone()).map_err(|e| Error::Invalid(format!("that is not an act: {}", e.to_string().chars().take(80).collect::<String>())))?;
    let charter = super::pool::founding(&found).map_err(|e| declined(&e.to_string()))?;
    Ok((found, charter))
}

/// The name and anchor of the pool an act a person's keys signed elsewhere would found, for the grant that lets a session found it; what this device
/// derives about the keys is not read, so a session that holds no grant learns none of it.
pub fn founding_name(act: &Value) -> Result<(String, String)> {
    let charter = charter_of(act)?.1;
    Ok((charter.name.clone(), charter.anchor()))
}

/// What the operating system's prompt says to found the pool of ``c``, written from its name, its policy, its first key and whether its first
/// computer may admit devices, and nothing a session said: the yes adds a key, and what the key allows.
pub fn founding_prompt(c: &Charter) -> String {
    let keys: Vec<String> = c.admins.iter().filter(|k| k.role == Role::Admin).map(|k| crate::cert::words(&k.fingerprint())).collect();
    let (label, key) = (if keys.len() == 1 { "Key" } else { "Keys" }, keys.join(", "));
    let (open, anyone) = if c.policy == Policy::Open { ("OPEN ", " Anyone on this network can join it.") } else { ("", "") };
    let allows = if c.first.admission_signer {
        " Your yes adds a key for this computer that approves changes and admits devices for 30 days."
    } else {
        " Your yes adds a key held by a typed yes. A program running as you could use it."
    };
    format!("Poolhouse - make the {open}pool {}.{anyone}{allows} {label} {key}.", c.name)
}

/// What the operating system's prompt says to sign ``act``, written from its kind, the device it names by the words of its fingerprint (a
/// device's own name is the device's to choose and cannot be shown whole) and the pool's name.
pub(crate) fn act_prompt(act: &Act, g: &GovPool) -> String {
    let pool = &g.state().chain.latest().charter.name;
    let device = |fingerprint: &str| crate::cert::words(fingerprint);
    // the key a governance yes adds or removes, by the words of its fingerprint: the yes is for that key
    let key = |public: &Value| crate::cert::words(&fingerprint_of(public.as_str().unwrap_or("")));
    match (act.kind.as_str(), act.body["fingerprint"].as_str()) {
        ("admin_add", _) => format!("Poolhouse - your yes adds the key {} as an admin of the pool {pool}, which then approves its changes.", key(&act.body["entry"]["key"])),
        ("recovery_replace", _) => format!("Poolhouse - your yes makes the key {} the recovery key of the pool {pool}.", key(&act.body["entry"]["key"])),
        ("admin_remove", _) => format!("Poolhouse - your yes removes the key {} from the admins of the pool {pool}.", key(&act.body["key"])),
        ("remove", Some(fp)) => format!("Poolhouse - remove the device {} from the pool {pool}. It stops working with every device at once.", device(fp)),
        ("admit", _) => format!("Poolhouse - add a new device to the pool {pool}."),
        ("delegate", Some(fp)) => format!("Poolhouse - let the device {} admit devices to the pool {pool} for 30 days.", device(fp)),
        (kind, _) => format!("Poolhouse - change who governs the pool {pool} ({}).", kind.replace('_', " ")),
    }
}

/// What a drafted change says of a card when the session that drafted it is not the person's own: only that session is asked at the prompt.
pub(crate) const NO_CARD_FOR_AN_AGENT: &str = "Only the person's own session answers a change at the computer's prompt, so a draft made for any other session carries no card.";
const OVERSTATED_KEY: &str = "That charter says a key is held in a way this device did not record for it, so I will not make that pool.";
const OTHER_FIRST: &str = "That charter puts another computer in the pool first, and a pool is made on the computer it names: draft it again here.";

fn reply(g: &GovPool, id: &str, kept: Ingest) -> Result<Value> {
    if let Ingest::Refused(why) = kept {
        return Err(declined(&why));
    }
    let (status, have, need, why) = match g.status(id) {
        ActStatus::Effective => ("effective", 0, 0, String::new()),
        ActStatus::Pending => ("pending", 0, 0, "it takes effect when its hold has run".into()),
        ActStatus::Short(h, n) => ("needs-signers", h, n, format!("it needs {n} signers and has {h}")),
        ActStatus::Void(why) => ("void", 0, 0, why),
        ActStatus::Stale => ("stale", 0, 0, "another act has taken the place it followed".into()),
        ActStatus::Unknown => ("waiting", 0, 0, "it waits for the acts it follows".into()),
    };
    Ok(json!({"act": id, "status": status, "have": have, "need": need, "why": why}))
}

/// Make ``act`` by ``kind`` and ``body``, sign it with the keys ``signer`` holds that count, and hand it to the pool.
fn propose(g: &mut GovPool, signer: Option<&Arc<dyn Signer>>, kind: &str, body: Value, wall: u64) -> Result<Value> {
    let class = class_of(kind)?;
    let mut act = g.new_act(kind, body, wall)?;
    let signer = signer.ok_or_else(no_signer)?;
    let charter = g.state().chain.state_for(&act).ok_or_else(unknown_epoch)?.charter.clone();
    let named = if kind == "veto" { g.acts().get(act.body["act"].as_str().unwrap_or("")).and_then(|a| a.body["key"].as_str().map(str::to_string)) } else { None };
    let mut keys = keys_for(signer.as_ref(), &charter, floor_class(kind), class.map_or(1, |c| charter.needed(c)), &[]);
    if let Some(key) = named {
        keys = signer.keys().into_iter().filter(|k| k.public == key).collect();
    }
    if keys.is_empty() && kind == "cancel" {
        keys = signer.keys().into_iter().filter(|k| charter.admin(&k.public).is_some_and(|l| l.role == Role::Recovery)).take(1).collect();
    }
    if keys.is_empty() {
        return Err(not_admin());
    }
    let summary = describe(&act, g);
    sign_with(&mut act, signer.as_ref(), &keys, &summary)?;
    let id = act.id();
    let kept = g.ingest(act, wall);
    reply(g, &id, kept)
}

impl Node {
    /// The claim a charter this device drafts makes for ``public``: what this device's person keys record for it, and for a key not
    /// enrolled yet what the way this device asks a person would record when the person says yes for that key.
    pub fn key_claim(&self, public: &str) -> Claim {
        self.persons.claim_of(public).unwrap_or_else(|| self.firsts.pool_key_claim())
    }

    /// The first device a charter this device makes names: this device, called what the person called it.
    fn first_device(&self) -> First {
        First::of(&self.cert.der, &self.own_name())
    }

    /// A charter of ``admins`` that this device drafts. Where a key above a typed yes is listed the floors are `Computer` and the first computer
    /// may admit devices for thirty days without asking; where none is, and this computer can make none (it raises no prompt of its own, or the
    /// key cannot be kept in its keystore: ``sealed`` false), the pool is approved by a typed yes at every floor and its first computer gets no
    /// such power. A computer that can make a key above a typed yes never drafts the second.
    fn drafted_charter(&self, name: &str, policy: Policy, project: &str, admins: Vec<AdminKey>, sealed: bool, at_ms: u64) -> Charter {
        let counting = admins.iter().any(|k| k.role == Role::Admin && k.level() > Level::Weak);
        let typed = !counting && (!sealed || !self.firsts.can_hold_counting_key());
        let mut charter = Charter::new(name, policy, project, admins, self.first_device(), at_ms);
        if typed {
            charter.floors = Floors::typed();
        } else {
            charter.first = charter.first.admission_signer_enabled();
        }
        charter
    }

    /// The claim of a key this device makes for a pool: through the operating system's prompt and the keystore when this computer can, else a
    /// typed yes (the keystore without the prompt) or a file.
    fn made_claim(&self, sealed: bool) -> Claim {
        match (self.firsts.can_hold_counting_key(), sealed) {
            (true, true) => Claim::keystore_prompt(),
            (false, true) => Claim::keystore_typed(),
            (_, false) => Claim::file(),
        }
    }

    /// The founding act in ``act`` and its charter, when every key it lists that counts says it is held the way this device recorded it
    /// (a key that counts for nothing needs no record) and at least one is an admin key above `Weak`: without one nobody could admit a
    /// device. The first device it names is this one, so a charter copied to another device makes no pool there.
    fn founding_of(&self, act: &Value, enrolling: Option<&(String, Claim)>) -> Result<(Act, Charter)> {
        let (found, charter) = charter_of(act)?;
        // a key is held the way this device recorded it, or the way it is about to record it for the key the person's yes made for this charter
        let recorded = |key: &str| self.persons.claim_of(key).or_else(|| enrolling.filter(|(public, _)| public == key).map(|(_, claim)| *claim));
        let overstated = |k: &AdminKey| k.claim.is_some_and(|c| c.counted() > Level::Weak && Some(c) != recorded(&k.key));
        if charter.admins.iter().any(overstated) {
            return Err(declined(OVERSTATED_KEY));
        }
        if charter.counting(Class::Sensitive).next().is_none() {
            return Err(declined(NO_COUNTING_KEY));
        }
        if charter.first.cert != hex(&self.cert.der) {
            return Err(declined(OTHER_FIRST));
        }
        Ok((found, charter))
    }

    /// Connect the signer that answers for a person.
    pub fn set_signer(&mut self, signer: Arc<dyn Signer>) {
        self.signer = Some(signer);
    }

    /// A rig's stand-in for a device key the operating system's keystore holds: only such a key may belong to an admission signer.
    pub fn rig_bind_device_key(&mut self) {
        self.custody = Custody::Keystore;
    }

    /// Whether the key of this device is kept by the operating system's keystore, which hands it only to the process that starts the node:
    /// a copy of the state directory holds no such key, so only this device's key may sign an admission signer's admit.
    fn keystore_keyed(&self) -> bool {
        self.custody == Custody::Keystore
    }

    /// Run ``f`` on the governed pool, then bring this device's record of the members up to date, write what changed and note each
    /// member added, removed or left on the pool board.
    pub fn with_gov<T>(&mut self, f: impl FnOnce(&mut GovPool, u64) -> Result<T>) -> Result<T> {
        let before: BTreeMap<String, Status> = self.members.devices().into_iter().map(|d| (d.fingerprint, d.status)).collect();
        let gov = self.members.gov_mut().ok_or_else(no_pool)?;
        let out = f(gov, wall_ms());
        gov.save()?;
        self.members.refresh();
        self.apply_log_cuts("")?;
        self.note_roster(&before)?;
        out
    }

    fn note_roster(&mut self, before: &BTreeMap<String, Status>) -> Result<()> {
        let now: Vec<(Device, String)> = self.members.devices().into_iter().map(|d| {
            let by = self.members.gov().and_then(|g| g.state().roster.signed_by.get(&d.fingerprint).cloned()).unwrap_or_default();
            (d, by)
        }).collect();
        for (d, by) in now.into_iter().filter(|(d, _)| before.get(&d.fingerprint) != Some(&d.status)) {
            let event = match d.status {
                Status::Active if by.starts_with("delegate") || by.starts_with("window") => "admission_signer_admit",
                Status::Active => "member_added",
                Status::Revoked => "member_removed",
                Status::Left => "member_left",
            };
            self.record_event(event, &d.fingerprint, &format!("by {}", if by.is_empty() { d.by.clone() } else { by }))?;
        }
        Ok(())
    }

    /// Refold the pool as it stands now, so a hold that has run takes effect; true when the members changed.
    pub fn gov_tick(&mut self) -> Result<bool> {
        let Some(held) = self.members.gov() else { return Ok(false) };
        let before: BTreeMap<String, Status> = if held.due() { self.members.devices().into_iter().map(|d| (d.fingerprint, d.status)).collect() } else { BTreeMap::new() };
        let Some(gov) = self.members.gov_mut() else { return Ok(false) };
        let due = gov.tick();
        if gov.checkpoint_due() {
            gov.save()?;
        }
        if due {
            self.members.refresh();
            self.apply_log_cuts("")?;
            self.note_roster(&before)?;
        }
        Ok(due)
    }

    /// Whether this device may sign the admit of the one device that proves the code of a window the person's yes opened (``window``): the window is open, and
    /// this device's key is one only this process can use (the keystore's) or the pool is one a typed yes approves, where a copy of the state directory
    /// can approve anything already.
    fn window_signs(&self, g: &GovPool, window: bool) -> bool {
        window && g.state().roster.open_now.contains(&self.cert.fingerprint()) && (self.keystore_keyed() || g.state().chain.latest().charter.floors.sensitive == Level::Weak)
    }

    /// Whether this device can admit a device now: only in a pool, and then with a signer whose key is an admin, as a live admission signer, or by the window the
    /// person's yes opened (``window``).
    pub fn can_admit(&self, window: bool) -> Result<()> {
        let g = self.members.gov().ok_or_else(no_pool)?;
        let me = self.cert.fingerprint();
        if self.members.is_guest(&me) {
            return Err(declined("This computer is a guest of this pool and adds no device to it."));
        }
        let device_founder = g.state().chain.epochs.first().is_some_and(|e| e.charter.device_founder.is_some() && e.charter.first.cert == hex(&self.cert.der));
        if self.window_signs(g, window) || ((self.keystore_keyed() || device_founder) && g.state().roster.admission_signers.contains_key(&me)) {
            return Ok(());
        }
        let charter = &g.state().chain.latest().charter;
        match &self.signer {
            None if charter.first.cert != hex(&self.cert.der) => Err(made_elsewhere(&charter.first.name)),
            None => Err(no_signer()),
            Some(s) if keys_for(s.as_ref(), charter, floor_class("admit"), 1, &[]).is_empty() => Err(not_admin()),
            Some(_) => Ok(()),
        }
    }

    /// Found a pool with this device as admission signer. The committed owner key is
    /// selected from previously enrolled local keys; its holder must separately
    /// accept and sign any future owner-enrollment act.
    pub fn pool_create_device(&mut self, name: &str, policy: Policy, project: &str) -> Result<Value> {
        if !self.members.is_unfounded() {
            return Err(declined("This device already runs a pool; leave it before making another."));
        }
        let device_public = hex(self.key.verifying_key().as_bytes());
        // The charter commits to an enrolled owner key only when exactly one counting key besides this device's is enrolled and it is one this computer can sign with
        // (a keystore or typed-yes claim, not a phone's: no shipped path has a phone sign the owner's enrolment). Otherwise the claimer provisions a key bound to the
        // pool, which always works, so a charter that can never be claimed is never made: the charter is immutable.
        let mut counting = self.persons.all().values().filter(|key| key.claim.counted() > Level::Weak && key.public != device_public);
        let owner_public = match (counting.next(), counting.next()) {
            (Some(only), None) if only.claim.method != super::keys::Method::PhoneKeystore => only.public.clone(),
            _ => String::new(),
        };
        let mut charter = Charter::new(name, policy, project, Vec::new(), self.first_device().admission_signer_enabled(), wall_ms());
        charter.device_founder = Some(super::charter::DeviceFounder { owner_public, nonce: crate::fsutil::random_hex(16)?, signature: String::new() });
        let signature = hex(&self.key.sign(&charter.device_founder_message()).to_bytes());
        charter.device_founder.as_mut().expect("device founder was set").signature = signature;
        let id = self.start_pool(charter.found_act())?;
        self.record_event("pool_created", &id, &format!("{} ({})", name.chars().take(40).collect::<String>(), policy.name()))?;
        Ok(json!({"pool": id, "name": name, "policy": policy.name(), "epoch": 1}))
    }

    /// Found a pool of this device: the charter names the keys the signer holds, each accepting it, and this device as the pool's
    /// first member, so the one acceptance is the whole of founding. A device in no pool yet may.
    pub fn pool_create(&mut self, name: &str, policy: Policy, project: &str) -> Result<Value> {
        if !self.members.is_unfounded() {
            return Err(declined("This device already runs a pool; leave it before making another."));
        }
        let signer = self.signer.clone().ok_or_else(no_signer)?;
        let now = wall_ms();
        let held = signer.keys();
        let admins: Vec<AdminKey> = held.iter().map(|k| AdminKey { key: k.public.clone(), alg: Alg::of_public(&k.public).unwrap_or(Alg::Ed25519), role: Role::Admin, claim: Some(self.key_claim(&k.public)), person: k.person.clone(), since: 1, acceptance: String::new(), label: k.label.clone() }).collect();
        if admins.is_empty() {
            return Err(no_signer());
        }
        if !admins.iter().any(|k| k.level() > Level::Weak) && self.firsts.can_hold_counting_key() {
            return Err(declined(NO_COUNTING_KEY));
        }
        let mut charter = self.drafted_charter(name, policy, project, admins, true, now);
        let (anchor, summary) = (charter.anchor(), founding_line(&charter));
        for key in charter.admins.iter_mut() {
            key.acceptance = signer.sign(&key.key, &key.acceptance_message(&anchor, ""), &summary)?;
        }
        charter.check_founding().map_err(|e| declined(&e.to_string()))?;
        let id = self.start_pool(charter.found_act())?;
        self.record_event("pool_created", &id, &format!("{} ({})", name.chars().take(40).collect::<String>(), policy.name()))?;
        Ok(json!({"pool": id, "name": name, "policy": policy.name(), "epoch": 1}))
    }

    /// Admit the device with certificate ``der``: by an admin's signature, or by this device's own where it may (an open pool's
    /// member that checked the device is on its segment, `how` = `open`; a live admission signer).
    pub fn gov_admit(&mut self, der: &[u8], name: &str, how: &str, window: bool, owner: bool) -> Result<Device> {
        let fp = cert_fingerprint(der);
        match self.members.get(&fp) {
            Some(d) if d.status == Status::Active => return Ok(d.clone()),
            Some(d) if d.status == Status::Revoked => return Err(declined(&format!("{} was removed from this pool and does not come back; it needs a new certificate.", quoted(&d.name)))),
            _ => {}
        }
        let (signer, keyed, key, me) = (self.signer.clone(), self.keystore_keyed(), self.key.clone(), self.cert.fingerprint());
        let by_window = match self.members.gov() {
            Some(g) => self.window_signs(g, window),
            None => false,
        };
        let name: String = name.chars().filter(|c| !c.is_control()).take(80).collect();
        let person = if owner { self.members.id.clone() } else { crate::fsutil::random_hex(16)? };
        let body = json!({"cert": hex(der), "name": name, "how": how, "via": if how == "open" { "segment" } else { "" }, "person": person});
        let admit = move |n: &mut Node| n.with_gov(|g, wall| {
            let mut act = g.new_act("admit", body, wall)?;
            let (charter, roster) = (g.state().chain.latest().charter.clone(), &g.state().roster);
            let live = roster.devices.get(&me).is_some_and(|d| d.status == Status::Active);
            let device_founder = how == "join-code" && g.state().chain.epochs.first().is_some_and(|e| e.charter.device_founder.is_some() && e.charter.first.device().is_some_and(|(_, fp)| fp == me));
            let admission_signer = live && (((keyed || device_founder) && roster.admission_signers.contains_key(&me)) || by_window);
            if how == "open" {
                if charter.policy != Policy::Open || !live {
                    return Err(declined("This pool takes a device only when a person approves it."));
                }
                device_sign(&mut act, &key, &me);
            } else if admission_signer {
                device_sign(&mut act, &key, &me);
            } else {
                let signer = signer.as_ref().ok_or_else(no_signer)?;
                let keys = keys_for(signer.as_ref(), &charter, floor_class("admit"), 1, &[]);
                if keys.is_empty() {
                    return Err(not_admin());
                }
                let summary = describe(&act, g);
                sign_with(&mut act, signer.as_ref(), &keys, &summary)?;
            }
            let id = act.id();
            let kept = g.ingest(act, wall);
            reply(g, &id, kept).map(|_| ())
        });
        admit(self)?;
        match self.members.get(&fp) {
            Some(d) if d.status == Status::Active => Ok(d.clone()),
            _ => Err(declined("That device was not admitted: the pool's rules did not allow it.")),
        }
    }

    /// Remove a member: a signed act of the pool's admins, sticky.
    pub fn gov_remove(&mut self, fingerprint: &str) -> Result<Device> {
        if !valid_fingerprint(fingerprint) {
            return Err(Error::Invalid("a device is removed by its fingerprint, 64 hex digits".into()));
        }
        if let Some(done) = self.members.get(fingerprint).filter(|d| d.status == Status::Revoked) {
            return Ok(done.clone());
        }
        let (signer, body) = (self.signer.clone(), self.with_cut("remove", json!({"fingerprint": fingerprint})));
        self.with_gov(|g, wall| propose(g, signer.as_ref(), "remove", body, wall).map(|_| ()))?;
        match self.members.get(fingerprint) {
            Some(d) if d.status == Status::Revoked => Ok(d.clone()),
            _ => Err(declined("That removal needs more signatures before it takes effect.")),
        }
    }

    /// This device leaves the pool by its own signature.
    pub fn pool_leave(&mut self) -> Result<Value> {
        let (key, me) = (self.key.clone(), self.cert.fingerprint());
        self.with_gov(|g, wall| {
            let mut act = g.new_act("leave", json!({"fingerprint": me}), wall)?;
            device_sign(&mut act, &key, &me);
            let id = act.id();
            let kept = g.ingest(act, wall);
            reply(g, &id, kept)
        })
    }

    /// Make an act of ``kind`` for the pool and sign it with the keys this device's signer holds that count.
    pub fn pool_propose(&mut self, kind: &str, body: Value) -> Result<Value> {
        let signer = self.signer.clone();
        let body = self.with_cut(kind, body);
        self.with_gov(|g, wall| propose(g, signer.as_ref(), kind, body, wall))
    }

    /// Add this device's signer's signatures to the act ``id`` the pool holds.
    pub fn pool_cosign(&mut self, id: &str) -> Result<Value> {
        let signer = self.signer.clone().ok_or_else(no_signer)?;
        self.with_gov(|g, wall| {
            let mut act = g.acts().get(id).cloned().ok_or_else(|| Error::Invalid("this device holds no such act".into()))?;
            let charter = g.state().chain.state_for(&act).ok_or_else(unknown_epoch)?.charter.clone();
            let class = class_of(&act.kind)?;
            let signed = act.admin_keys().into_iter().map(str::to_string).collect::<Vec<_>>();
            let keys = keys_for(signer.as_ref(), &charter, floor_class(&act.kind), class.map_or(1, |c| charter.needed(c)), &signed.iter().map(String::as_str).collect::<Vec<_>>());
            if keys.is_empty() {
                return Err(not_admin());
            }
            let summary = describe(&act, g);
            sign_with(&mut act, signer.as_ref(), &keys, &summary)?;
            let kept = g.ingest(act, wall);
            reply(g, id, kept)
        })
    }

    /// Hand the pool an act a person's key signed elsewhere (the typed-yes path, a phone, another device's signer).
    pub fn pool_submit(&mut self, act: &Value) -> Result<Value> {
        let act: Act = serde_json::from_value(act.clone()).map_err(|e| Error::Invalid(format!("that is not an act: {}", e.to_string().chars().take(80).collect::<String>())))?;
        let id = act.id();
        self.with_gov(|g, wall| {
            let kept = g.ingest(act, wall);
            reply(g, &id, kept)
        })
    }

    /// Take acts a member sent (``settled``: inside a join this device made), and how each was received.
    pub fn gov_ingest_many(&mut self, acts: Vec<Act>, settled: bool) -> Result<Vec<(String, Ingest)>> {
        self.with_gov(|g, wall| Ok(g.ingest_many(acts, wall, settled)))
    }

    /// Become a member of the governed pool ``found`` founded, which the device that admitted this one described: the admin-set acts
    /// in effect there (``settled``), the acts of the admission signers that are live there (their holds ran before this device arrived, so they
    /// are taken as held, and run thirty days from the join) and the rest that stand. This device must be in it, and must not be in a pool of its own.
    pub fn adopt_governed(&mut self, found: Act, settled: Vec<Act>, admission_signers: Vec<Act>, rest: Vec<Act>) -> Result<()> {
        if !self.members.can_join_other() {
            return Err(Error::Denied("a device that is in a pool does not change pool".into()));
        }
        let wall = wall_ms();
        let mut pool = GovPool::create(&self.dir, found)?;
        pool.ingest_many(settled, wall, true);
        pool.ingest_many(admission_signers, wall, true);
        pool.ingest_many(rest, wall, true);
        if !pool.devices().get(&self.cert.fingerprint()).is_some_and(|d| d.status == Status::Active) {
            let dir = pool.dir().to_path_buf();
            drop(pool);
            let _ = std::fs::remove_dir_all(dir);
            return Err(Error::Denied("the pool does not list this device".into()));
        }
        pool.save()?;
        self.members = Pool::governed(pool);
        Ok(())
    }

    /// Start the governed pool of the founding act ``found``, which this device may do while it is in no pool.
    fn start_pool(&mut self, found: Act) -> Result<String> {
        if !self.members.is_unfounded() {
            return Err(declined("This device already runs a pool; leave it before making another."));
        }
        let wall = wall_ms();
        if found.at_ms > wall.saturating_add(SKEW_MS) || found.not_after.saturating_add(SKEW_MS) < wall {
            return Err(Error::say("denied", "That charter was signed too long ago or is dated ahead: draft it again and ask your person to sign it again.", "approval", "retry"));
        }
        let pool = GovPool::create(&self.dir, found)?;
        let id = pool.id.clone();
        self.members = Pool::governed(pool);
        Ok(id)
    }

    /// Found the pool of an act a person's keys signed elsewhere (each key's acceptance is inside its charter). The charter names
    /// this device, which is the pool's first member.
    pub fn pool_found(&mut self, act: &Value) -> Result<Value> {
        self.pool_found_with(act, None)
    }

    /// Like `pool_found`, enrolling ``enrolling`` (the public half and claim of the key the person's yes made for this charter) in the person keys once the
    /// pool is founded: a founding that fails leaves no key behind.
    pub fn pool_found_with(&mut self, act: &Value, enrolling: Option<&(String, Claim)>) -> Result<Value> {
        let (found, charter) = self.founding_of(act, enrolling)?;
        let id = self.start_pool(found)?;
        if let Some((public, claim)) = enrolling {
            self.persons.add_claimed_key(crate::grants::person::ED25519, public, "this computer's key for a pool", wall_ms(), *claim)?;
        }
        self.record_event("pool_created", &id, &format!("{} ({})", charter.name.chars().take(40).collect::<String>(), charter.policy.name()))?;
        Ok(json!({"pool": id, "name": charter.name, "policy": charter.policy.name(), "epoch": 1}))
    }

    /// The charter of a pool of ``keys`` (each `{key, person, label}`, an admin, with the claim this device derives for it) with every
    /// acceptance blank, and the bytes each key signs to accept it: for keys that sign elsewhere, which hand the accepted charter back
    /// through `pool_found`.
    pub fn pool_draft_found(&mut self, by: Option<&str>, name: &str, policy: Policy, project: &str, keys: &Value) -> Result<Value> {
        if !shown_whole(name) {
            return Err(Error::Invalid(UNSHOWABLE_NAME.into()));
        }
        let listed = keys.as_array().filter(|k| !k.is_empty() && k.len() <= super::MAX_ADMINS).ok_or_else(|| Error::Invalid("a pool names one to sixteen admin keys".into()))?;
        let text = |k: &Value, field: &str| k[field].as_str().unwrap_or("").to_string();
        let (mut admins, mut generated, mut sealed) = (Vec::new(), None::<Generated>, true);
        for k in listed {
            if !k.as_object().is_some_and(|o| o.keys().all(|f| matches!(f.as_str(), "key" | "person" | "label" | "computer" | "sealed"))) {
                return Err(Error::Invalid("a key is named by its key, person and label, or asked for with `computer`; how it is held, this device says".into()));
            }
            if k["computer"] == Value::Bool(true) {
                // A key is enrolled only if this node made it for this very card: the caller never supplies the key a yes enrols.
                if by.is_none() {
                    return Err(Error::Denied("Only the person's own session has a key made for this computer; an agent asks the person to run the command.".into()));
                }
                if generated.is_some() || !text(k, "key").is_empty() {
                    return Err(Error::Invalid("a card makes one key for this computer, and a key the node makes is not named".into()));
                }
                sealed = k["sealed"] != Value::Bool(false);
                let made = self.make_pool_key(self.made_claim(sealed))?;
                admins.push(AdminKey { alg: Alg::Ed25519, claim: Some(made.claim), key: made.public.clone(), role: Role::Admin, person: text(k, "person"), since: 1, acceptance: String::new(), label: text(k, "label") });
                generated = Some(made);
                continue;
            }
            let key = text(k, "key");
            admins.push(AdminKey { alg: Alg::of_public(&key).unwrap_or(Alg::Ed25519), claim: Some(self.key_claim(&key)), key, role: Role::Admin, person: text(k, "person"), since: 1, acceptance: String::new(), label: text(k, "label") });
        }
        if let Some(bad) = admins.iter().find(|k| !super::keys::valid_public(&k.key)) {
            return Err(Error::Invalid(format!("{} is not a public key", bad.key.chars().take(16).collect::<String>())));
        }
        let charter = self.drafted_charter(name, policy, project, admins, sealed, wall_ms());
        let anchor = charter.anchor();
        let accept: Vec<Value> = charter.admins.iter().map(|k| json!({"key": k.key, "alg": k.alg, "sign_bytes": hex(&k.acceptance_message(&anchor, ""))})).collect();
        let payloads: Vec<Vec<u8>> = charter.admins.iter().map(|k| k.acceptance_message(&anchor, "")).collect();
        let sentence = founding_prompt(&charter);
        let card = match by {
            Some(by) => self.firsts.cards.add(by, Draft { sentence: &sentence, payloads: &payloads, founding: Some(anchor.clone()), generated }, wall_ms()),
            None => Err(NO_CARD_FOR_AN_AGENT),
        };
        let (card_id, card_why) = match card {
            Ok(id) => (Value::String(id), Value::Null),
            Err(why) => (Value::Null, Value::String(why.into())),
        };
        let counting = charter.counting(Class::Sensitive).next().is_some();
        Ok(json!({"charter": charter.body(), "anchor": anchor, "accept": accept, "summary": founding_line(&charter), "counting": counting, "typed": charter.floors.any_typed(),
                  "approved": charter.floors.sensitive.approval(), "card": card_id, "card_why": card_why}))
    }

    /// A key for a pool, made here: its public half and the seed the person's session is given once, when the person says yes for the card it is in.
    fn make_pool_key(&self, claim: Claim) -> Result<Generated> {
        let mut seed = [0u8; 32];
        getrandom::fill(&mut seed).map_err(|e| Error::Denied(format!("this computer could not make a key: {e}")))?;
        Ok(Generated { public: hex(SigningKey::from_bytes(&seed).verifying_key().as_bytes()), seed, claim })
    }

    /// Enroll the already sealed owner key for this exact device-founded charter.
    pub fn owner_provision(&mut self, token: &str, pool: &str, charter: &str, public: &str, proof: &str, sealed: bool) -> Result<Value> {
        self.claim_person(token)?;
        let g = self.members.gov().ok_or_else(no_pool)?;
        let current = g.state().chain.latest();
        if !sealed || !self.firsts.can_hold_counting_key() || g.id != pool || current.hash != charter || current.n != 1 || !current.charter.admins.is_empty()
            || !current.charter.device_founder.as_ref().is_some_and(|founder| founder.owner_public.is_empty())
            || current.charter.first.cert != hex(&self.cert.der)
            || g.acts().iter().any(|(id, act)| act.kind == "owner_enroll" && matches!(g.status(id), super::pool::ActStatus::Pending | super::pool::ActStatus::Effective)) {
            return Err(declined("This device is not awaiting a keystore-backed owner key for that pool and charter."));
        }
        let message = format!("poolhouse/owner-provision/v1:{pool}:{charter}:{public}");
        if !crate::grants::person::verifies(public, message.as_bytes(), proof) {
            return Err(declined("The owner key must sign this exact pool and charter."));
        }
        self.persons.add_claimed_key(crate::grants::person::ED25519, public, "this device's owner key", wall_ms(), self.made_claim(true))?;
        self.record_event("pool_owner_key", pool, "enrolled for the local person's keystore")?;
        Ok(json!({"public": public}))
    }

    /// Prepare the first owner's listing for independent signing. No private key is read.
    pub fn owner_enrollment_draft(&self, person: &str, label: &str) -> Result<Value> {
        let g = self.members.gov().ok_or_else(no_pool)?;
        let current = g.state().chain.latest();
        let founder = current.charter.device_founder.as_ref().filter(|_| current.n == 1 && current.charter.admins.is_empty())
            .ok_or_else(|| declined("This pool is not awaiting its first owner."))?;
        let key = self.persons.all().values().find(|key| key.public == founder.owner_public)
            .ok_or_else(|| declined("The committed owner key is no longer enrolled on this device."))?;
        let entry = AdminKey { key: key.public.clone(), alg: Alg::of_public(&key.public).ok_or_else(|| declined("The committed owner key is invalid."))?,
            role: Role::Admin, claim: Some(key.claim), person: person.into(), since: 2, acceptance: String::new(), label: label.into() };
        let bytes = entry.acceptance_message(&g.id, &current.hash);
        Ok(json!({"entry": entry, "acceptance_bytes": hex(&bytes), "pool": g.id, "charter": current.hash}))
    }

    /// Check an owner's signed listing and prepare the exact act for a separate signature.
    pub fn owner_enrollment_act(&mut self, by: Option<&str>, entry: Value) -> Result<Value> {
        let entry: AdminKey = serde_json::from_value(entry).map_err(|e| Error::Invalid(e.to_string()))?;
        entry.check()?;
        let g = self.members.gov().ok_or_else(no_pool)?;
        let current = g.state().chain.latest();
        let founder = current.charter.device_founder.as_ref().filter(|_| current.n == 1 && current.charter.admins.is_empty())
            .ok_or_else(|| declined("This pool is not awaiting its first owner."))?;
        let recorded = self.persons.claim_of(&entry.key);
        if recorded.is_none() || entry.key != founder.owner_public || entry.role != Role::Admin || entry.since != 2 || entry.claim != recorded
            || !entry.accepted(&g.id, &current.hash) {
            return Err(declined("The committed owner must accept this exact listing and charter with its recorded key claim."));
        }
        self.pool_draft(by, "owner_enroll", json!({"entry": entry}))
    }

    /// The act of ``kind`` this device's pool would take next, with the bytes a person's key signs and what the person is shown: for
    /// a key that signs elsewhere and hands the act back through `pool_submit`.
    pub fn pool_draft(&mut self, by: Option<&str>, kind: &str, body: Value) -> Result<Value> {
        let body = self.with_cut(kind, body);
        let g = self.members.gov().ok_or_else(no_pool)?;
        let act = g.new_act(kind, body, wall_ms())?;
        super::body::parse(&act).map_err(|e| declined(&e.to_string()))?;
        let (summary, prompt) = (describe(&act, g), act_prompt(&act, g));
        let card = match by {
            Some(by) => self.firsts.cards.add(by, Draft { sentence: &prompt, payloads: &[act.sign_bytes()], founding: None, generated: None }, wall_ms()),
            None => Err(NO_CARD_FOR_AN_AGENT),
        };
        let (card_id, card_why) = match card {
            Ok(id) => (Value::String(id), Value::Null),
            Err(why) => (Value::Null, Value::String(why.into())),
        };
        Ok(json!({"act": act, "sign_bytes": hex(&act.sign_bytes()), "summary": summary, "card": card_id, "card_why": card_why}))
    }

    /// An `admin_remove` keeps every act of that key this device holds, whatever the caller names: a cut the caller chose would strike what the person was never shown. A `remove` names the logs of the device that
    /// this device holds, whatever the caller says.
    fn with_cut(&self, kind: &str, mut body: Value) -> Value {
        if kind == "remove" {
            body["cut"] = json!(self.logs_of(body["fingerprint"].as_str().unwrap_or("")));
        }
        if kind == "admin_remove" {
            let key = body["key"].as_str().unwrap_or("").to_string();
            let cut: Vec<String> = self.members.gov().map(|g| g.acts().iter().filter(|(_, a)| a.admin_keys().contains(&key.as_str())).map(|(id, _)| id.clone()).collect()).unwrap_or_default();
            body["cut"] = json!(cut);
        }
        body
    }

    /// How this device's pool is governed, as `pool_status` shows it.
    pub fn gov_view(&self) -> Value {
        let Some(g) = self.members.gov() else {
            return json!({"mode": "unfounded", "say": "This device is a pool of one with no admins; ask me to make a pool when you want others to join it."});
        };
        let (s, now) = (g.state(), g.clock.now_ms());
        let latest = s.chain.latest();
        let c = &latest.charter;
        let admins: Vec<Value> = c.admins.iter().map(|k| json!({"fingerprint": k.fingerprint(), "role": k.role, "claim": k.claim, "counted": k.level(), "person": k.person, "label": k.label, "since": k.since})).collect();
        let secs = |at: i64| (at.saturating_sub(now) / 1000).max(0);
        let pending = s.chain.pending.as_ref().map(|p| json!({"acts": p.acts, "takes_effect_in_s": secs(p.effective_ms)}));
        let dispute = s.chain.dispute.as_ref().map(|d| json!({"contested": d.contested, "why": d.why, "ends_in_s": secs(d.ends_ms), "say": format!("Two admins disagree about {}. Changes to who runs this pool are paused.", quoted(&c.name))}));
        let waiting: Vec<Value> = s.chain.short.iter().chain(s.roster.short.iter()).take(MOST_REPLIES).map(|(id, (have, need, why))| json!({"act": id, "have": have, "need": need, "why": why})).collect();
        let admission_signers: Vec<&String> = s.roster.admission_signers.keys().collect();
        let claim_pending = g.acts().iter().any(|(id, act)| act.kind == "owner_enroll" && matches!(g.status(id), super::pool::ActStatus::Pending | super::pool::ActStatus::Effective));
        let owner_claim = c.device_founder.as_ref().filter(|_| !claim_pending && latest.n == 1 && c.admins.is_empty() && c.first.cert == hex(&self.cert.der))
            .map(|founder| if founder.owner_public.is_empty() { "unanchored" } else { "anchored" }).unwrap_or("");
        json!({
            "mode": "governed", "name": c.name, "epoch": latest.n, "charter_hash": latest.hash, "admins": admins, "floors": c.floors, "approved_from": c.floors.sensitive.shown(), "approved": c.floors.sensitive.approval(),
            "thresholds": c.thresholds, "holds": c.holds, "owner_claim": owner_claim, "pending": pending, "dispute": dispute, "waiting_for_signers": waiting, "admission_signers": admission_signers,
            "refused": g.refusals().iter().rev().take(MOST_REPLIES).collect::<Vec<_>>(),
        })
    }
}
