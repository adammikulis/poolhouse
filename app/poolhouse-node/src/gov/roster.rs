//! The members of a pool, folded from the acts: who was admitted, removed or left, and which devices are admission signers.
//!
//! The roster is a view. It is built from scratch from the acts held and the chain (`chain`), so no row of it is ever believed on
//! the word of the member that sent it. The first device is admitted by the charter itself (`how: found`), ahead of every act. A removal is a union and is never undone; an admit of a removed certificate is refused;
//! a `leave` is undone by a later `admit`. An admission signer's admits and an open pool's member admits are counted by the order this
//! device first saw them, and those past the rate are refused.

use std::collections::{BTreeMap, BTreeSet};

use crate::fsutil::hex;
use crate::membership::{Device, Policy, Status};

use super::act::Act;
use super::body::{self, Admit, Body, Open};
use super::chain::{Chain, Seen};
use super::charter::Class;
use super::{COMPUTER_HOLD_MS, DAY_MS, ADMISSION_SIGNER_DAYS, ADMISSION_SIGNER_PER_DAY, ADMISSION_SIGNER_PER_HOUR, HOUR_MS, OPEN_PER_HOUR, OPEN_POOL_PER_HOUR, SETTLED};

/// A device an admin act lets sign `admit`.
#[derive(Clone, Debug)]
pub struct AdmissionSigner {
    pub device: String,
    pub ends_ms: i64,
}

#[derive(Default, Debug)]
pub struct Roster {
    pub devices: BTreeMap<String, Device>,
    /// Live admission signers by device fingerprint.
    pub admission_signers: BTreeMap<String, AdmissionSigner>,
    /// For each device, the spans of awake time (first sight of the act that made it an admission signer until it ended or ran out) in which
    /// an admit it signed counts.
    windows: BTreeMap<String, Vec<(i64, i64)>>,
    /// For each device, the spans of awake time, each with the id of the window act the person's yes made, in which that act lets it admit one device;
    /// a window of a history taken in at a join is a span that is over.
    opened: BTreeMap<String, Vec<(i64, i64, String)>>,
    /// The devices whose window is open now.
    pub open_now: BTreeSet<String>,
    /// For each device, who signed its admit: `admin KEY`, `admission signer FINGERPRINT` or `member FINGERPRINT`.
    pub signed_by: BTreeMap<String, String>,
    /// For each device, the id of the act that admitted it.
    pub admitted_by: BTreeMap<String, String>,
    pub void: BTreeMap<String, String>,
    pub short: BTreeMap<String, (usize, usize, String)>,
    /// The ids of the admits that stand.
    pub standing: BTreeSet<String>,
    /// The ids of the admission signer acts that carry all their signatures now and whose moment of completion the pool has not yet recorded.
    pub validated: BTreeSet<String>,
    /// For each log (board and origin) of a removed device that a removal names, how many of its entries stand: the least any
    /// removal says.
    pub log_cuts: BTreeMap<(String, String), (u64, String)>,
}

impl Roster {
    /// Whether ``device`` has held a window, open or over: its admit is taken in, and whether it stands is for the time this device first saw it.
    pub fn held_a_window(&self, device: &str) -> bool {
        self.opened.contains_key(device)
    }

    /// The first awake moment after ``now`` at which a window ends, so the pool is folded again then.
    pub fn next_window_end(&self, now: i64) -> Option<i64> {
        self.opened.values().flatten().map(|(_, until, _)| *until).filter(|until| *until > now).min()
    }

    /// The first awake moment after ``now`` at which an admission signer's window begins: an admission signer act is held, and the pool is folded again when
    /// the hold has run so that the device may admit.
    pub fn next_admission_signer_start(&self, now: i64) -> Option<i64> {
        self.windows.values().flatten().map(|(from, _)| *from).filter(|from| *from > now).min()
    }
}

pub enum Verdict {
    Ok,
    Short(usize, usize, String),
    Void(String),
}

fn refs(v: &[String]) -> Vec<&str> {
    v.iter().map(String::as_str).collect()
}

/// Whether ``act`` carries the admin signatures its class needs (one key at the sensitive floor when ``class`` is None) against the
/// charter it names, and against the charter now. ``weak_ok``: any listed admin key counts, whatever its level.
pub fn verdict(id: &str, act: &Act, class: Option<Class>, chain: &Chain, weak_ok: bool) -> Verdict {
    let Some(e) = chain.state_for(act) else { return Verdict::Void("it names a charter this pool never had".into()) };
    let floor = class.unwrap_or(Class::Sensitive);
    let held: Vec<String> = chain.signers(id, act).into_iter().filter(|k| if weak_ok { e.charter.admin(k).is_some_and(|x| x.role == super::keys::Role::Admin) } else { e.charter.counts_key(k, floor) }).collect();
    let count = |c: &super::charter::Charter, keys: &[String]| if weak_ok { c.count_any(&refs(keys)) } else { c.count(floor, &refs(keys)) };
    let need = class.map_or(1, |c| e.charter.needed(c));
    if count(&e.charter, &held) < need {
        return Verdict::Short(count(&e.charter, &held), need, format!("it needs {need} signers and has {}", count(&e.charter, &held)));
    }
    let latest = chain.latest();
    if e.n < latest.n {
        let still: Vec<String> = held.iter().filter(|k| latest.charter.counts_key(k, floor) || chain.cuts.contains_key(*k) || (weak_ok && latest.charter.admin(k).is_some())).cloned().collect();
        let need_now = class.map_or(1, |c| latest.charter.needed(c));
        if count(&e.charter, &still) < need_now {
            return Verdict::Short(count(&e.charter, &still), need_now, "the pool's charter has moved on and its signers no longer meet it".into());
        }
    }
    Verdict::Ok
}

fn clean(name: &str) -> String {
    crate::membership::shown_name(name, 40)
}

struct Candidate {
    id: String,
    admit: Admit,
    fingerprint: String,
    der: Vec<u8>,
    at_ms: u64,
    /// The devices that signed it, by fingerprint.
    signers: Vec<String>,
}

fn removals(chain: &Chain, acts: &BTreeMap<String, Act>, out: &mut Roster) -> BTreeMap<String, String> {
    let mut removed = BTreeMap::new();
    for (id, a) in acts.iter().filter(|(_, a)| a.kind == "remove") {
        let Ok(Body::Remove(d)) = body::parse(a) else { continue };
        match verdict(id, a, Some(Class::Sensitive), chain, false) {
            Verdict::Ok => {
                for c in d.cut {
                    let tip = (c.seq, c.hash);
                    out.log_cuts.entry((c.board, c.origin)).and_modify(|s| *s = (*s).clone().min(tip.clone())).or_insert(tip);
                }
                removed.entry(d.fingerprint).or_insert_with(|| id.clone());
            }
            Verdict::Short(h, n, why) => drop(out.short.insert(id.clone(), (h, n, why))),
            Verdict::Void(why) => drop(out.void.insert(id.clone(), why)),
        }
    }
    removed
}

/// How long a `admission signer` act waits before the device may admit: seven days, because every key that counts is a `computer` key.
fn admission_signer_hold(_chain: &Chain, _id: &str, _act: &Act) -> i64 {
    COMPUTER_HOLD_MS
}

/// The span of awake time in which the admission signer act first seen at ``at`` counts: from the end of its hold for thirty days, and for a
/// settled act (taken inside this device's join, its hold over) from the start for thirty days after ``joined``.
fn admission_signer_span(chain: &Chain, id: &str, act: &Act, at: i64, joined: i64) -> (i64, i64) {
    if at == SETTLED {
        return (SETTLED, joined.saturating_add(ADMISSION_SIGNER_DAYS * DAY_MS));
    }
    let from = at.saturating_add(admission_signer_hold(chain, id, act));
    (from, from.saturating_add(ADMISSION_SIGNER_DAYS * DAY_MS))
}

/// The span of awake time in which the window act ``id``, first seen at ``at``, lets its device admit: the length the act says from that first sight (a
/// window of a history taken in at a join is a span that is over). The pool takes a window act in only while it is no older than its length when it is
/// first seen (`GovPool::take`), so this span is the window and not a fresh one.
fn window_span(w: &Open, id: &str, at: i64) -> (i64, i64, String) {
    if at == SETTLED { (SETTLED, SETTLED, id.to_string()) } else { (at, at.saturating_add(w.lasts_ms()), id.to_string()) }
}

/// The admission signers: an admission signer act waits its hold from the moment it was *complete* on this device (``ready``: its last needed signature arrived),
/// as every other held act does, and not from the first sight of its first signature.
fn admission_signers(chain: &Chain, acts: &BTreeMap<String, Act>, ready: &Seen, now: i64, joined: i64, out: &mut Roster) {
    // A device-founded signer remains active until ended; earlier person-founded charters retain their thirty-day term.
    if let Some(epoch) = chain.epochs.first().filter(|e| e.charter.first.admission_signer) {
        if let Some((_, fingerprint)) = epoch.charter.first.device() {
            let until = if epoch.charter.device_founder.is_some() { i64::MAX } else { joined.saturating_add(ADMISSION_SIGNER_DAYS * DAY_MS) };
            out.windows.entry(fingerprint).or_default().push((SETTLED, until));
        }
    }
    let mut ops: Vec<(i64, u64, &String, &Act)> = acts.iter().filter(|(_, a)| matches!(a.kind.as_str(), "delegate" | "delegate_end" | "window")).map(|(id, a)| (ready.get(id).copied().unwrap_or(now), a.at_ms, id, a)).collect();
    ops.sort_by_key(|(first, at, id, _)| (*first, *at, (*id).clone()));
    for (at, _, id, a) in ops {
        // An act that carries all its signatures now is ready now: the pool records that moment (`validated`) so that the next fold keeps it.
        let complete = |out: &mut Roster| {
            if !ready.contains_key(id) {
                out.validated.insert(id.clone());
            }
        };
        match (body::parse(a), a.kind.as_str()) {
            (Ok(Body::AdmissionSigner(d)), _) => match verdict(id, a, Some(Class::Governance), chain, false) {
                Verdict::Ok => {
                    complete(out);
                    out.windows.entry(d.fingerprint).or_default().push(admission_signer_span(chain, id, a, at, joined));
                }
                Verdict::Short(h, n, why) => drop(out.short.insert(id.clone(), (h, n, why))),
                Verdict::Void(why) => drop(out.void.insert(id.clone(), why)),
            },
            (Ok(Body::Window(w)), _) => match verdict(id, a, Some(Class::Sensitive), chain, false) {
                Verdict::Ok => {
                    complete(out);
                    out.opened.entry(w.fingerprint.clone()).or_default().push(window_span(&w, id, at));
                }
                Verdict::Short(h, n, why) => drop(out.short.insert(id.clone(), (h, n, why))),
                Verdict::Void(why) => drop(out.void.insert(id.clone(), why)),
            },
            (Ok(Body::AdmissionSignerEnd(d)), _) => match verdict(id, a, Some(Class::Routine), chain, true) {
                Verdict::Ok => {
                    complete(out);
                    out.windows.entry(d.fingerprint).or_default().iter_mut().for_each(|w| w.1 = w.1.min(at));
                }
                Verdict::Short(h, n, why) => drop(out.short.insert(id.clone(), (h, n, why))),
                Verdict::Void(why) => drop(out.void.insert(id.clone(), why)),
            },
            _ => {}
        }
    }
    for (device, spans) in &out.windows {
        if let Some((_, ends)) = spans.iter().filter(|(from, until)| *from <= now && now < *until).max_by_key(|(_, until)| *until) {
            out.admission_signers.insert(device.clone(), AdmissionSigner { device: device.clone(), ends_ms: *ends });
        }
    }
    let open: Vec<String> = out.opened.iter().filter(|(_, spans)| spans.iter().any(|(from, until, _)| *from <= now && now < *until)).map(|(device, _)| device.clone()).collect();
    out.open_now.extend(open);
}

fn candidates(acts: &BTreeMap<String, Act>) -> Vec<Candidate> {
    acts.iter().filter(|(_, a)| a.kind == "admit").filter_map(|(id, a)| {
        let Ok(Body::Admit(admit)) = body::parse(a) else { return None };
        let (der, fingerprint) = body::cert_of(&admit).ok()?;
        Some(Candidate { id: id.clone(), admit, fingerprint, der, at_ms: a.at_ms, signers: a.device_keys().iter().map(|s| s.to_string()).collect() })
    }).collect()
}

/// The admit the charter makes of its first device: the keys that accepted the charter named it, so it stands before any act and is
/// named by the hash of the founding charter, which no act has.
fn founding(chain: &Chain) -> Option<Candidate> {
    let genesis = chain.epochs.first()?;
    let (der, fingerprint) = genesis.charter.first.device()?;
    let (cert, name) = (genesis.charter.first.cert.clone(), genesis.charter.first.name.clone());
    let person = genesis.charter.pool_id();
    Some(Candidate { id: genesis.hash.clone(), admit: Admit { cert, name, how: "found".into(), via: String::new(), person }, fingerprint, der, at_ms: genesis.charter.at_ms, signers: Vec::new() })
}

/// The admits that stand, given the device that has already been let in: an admin's, then those of a live admission signer or (in an open
/// pool) of a member, each of which needs its signer to be let in first.
fn standing<'a>(cands: &'a [Candidate], cx: &Facts, gone: &BTreeSet<String>, limited: &BTreeSet<String>) -> (Vec<&'a Candidate>, BTreeMap<String, String>) {
    let mut ok: Vec<&Candidate> = Vec::new();
    let mut by: BTreeMap<String, String> = BTreeMap::new();
    // each device let in so far, and whose it is
    let mut active: BTreeMap<String, String> = BTreeMap::new();
    let mut waiting: Vec<&Candidate> = Vec::new();
    for c in cands.iter().filter(|c| !gone.contains(&c.fingerprint) && !limited.contains(&c.id)) {
        if c.id == cx.device_found || cx.admin_ok.contains(&c.id) {
            let signer = if c.id == cx.device_found { "found".into() } else { format!("admin {}", cx.admin_of.get(&c.id).cloned().unwrap_or_default()) };
            by.insert(c.id.clone(), signer);
            active.insert(c.fingerprint.clone(), c.admit.person.clone());
            ok.push(c);
        } else {
            waiting.push(c);
        }
    }
    let mut progress = true;
    while progress {
        progress = false;
        waiting.retain(|c| {
            let Some((signer, kind)) = c.signers.iter().find_map(|s| cx.admits(s, c, &active).map(|kind| (s, kind))) else { return true };
            by.insert(c.id.clone(), format!("{kind} {signer}"));
            active.insert(c.fingerprint.clone(), c.admit.person.clone());
            ok.push(c);
            progress = true;
            false
        });
    }
    (ok, by)
}

/// The per-signer facts the admits are judged by.
struct Facts {
    open: bool,
    /// The person id of the pool's owner.
    owner: String,
    /// For each device, its admits and leaves by the order this device first saw them, then by the time signed, then a leave after an
    /// admit (each is that sight, that time and whether it is a leave): whether it was a member at a given point of that order.
    life: BTreeMap<String, Vec<(i64, u64, bool)>>,
    windows: BTreeMap<String, Vec<(i64, i64)>>,
    opened: BTreeMap<String, Vec<(i64, i64, String)>>,
    /// For each admit a window lets in: the device that signed it and the window act it spends, so that a second yes inside the span of the first admits the
    /// next device and not the one the first already admitted.
    window_of: BTreeMap<String, (String, String)>,
    seen: BTreeMap<String, i64>,
    device_found: String,
    admin_ok: BTreeSet<String>,
    admin_of: BTreeMap<String, String>,
}

impl Facts {
    /// Whether ``device`` was a member when this device first saw the admit ``c``, by the last of its own admits and leaves seen by
    /// then; a device with neither is.
    fn member_at(&self, device: &str, c: &Candidate) -> bool {
        let key = (self.seen.get(&c.id).copied().unwrap_or(0), c.at_ms);
        self.life.get(device).and_then(|events| events.iter().rev().find(|(s, t, _)| (*s, *t) <= key)).is_none_or(|(_, _, left)| !*left)
    }

    /// How the device ``signer``, taken in as ``active`` has it, may sign the admit ``c``: `member` in an open pool, `admission signer`, or `window ACT` by the
    /// window act the person's yes made, which lets it admit one device.
    fn admits(&self, signer: &str, c: &Candidate, active: &BTreeMap<String, String>) -> Option<String> {
        if !active.contains_key(signer) || !self.member_at(signer, c) {
            return None;
        }
        if self.open && c.admit.via == "segment" {
            // a member of an open pool lets a device in as a guest only
            (c.admit.person != self.owner).then(|| "member".into())
        } else if c.admit.via.is_empty() && active.get(signer) == Some(&self.owner) {
            self.admission_signer_at(signer, &c.id).or_else(|| self.window_at(signer, &c.id))
        } else {
            None
        }
    }

    /// Whether ``device`` was an admission signer when this device first saw the admit ``id``.
    fn admission_signer_at(&self, device: &str, id: &str) -> Option<String> {
        let at = self.seen.get(id).copied().unwrap_or(0);
        (at == SETTLED || self.windows.get(device).is_some_and(|w| w.iter().any(|(from, until)| *from <= at && at < *until))).then(|| "delegate".into())
    }

    /// The window act the admit ``id`` signed by ``device`` spends (`window_acts`).
    fn window_at(&self, device: &str, id: &str) -> Option<String> {
        self.window_of.get(id).filter(|(signer, _)| signer == device).map(|(_, act)| format!("window {act}"))
    }

    /// Which window act each admit a device signed spends: in the order this device first saw the admits, each takes the earliest window of its device that
    /// held that moment and no admit has spent yet. An admit the device's admission signer time covers, or an admin signed, spends none.
    fn window_acts(&mut self, cands: &[Candidate]) {
        let mut spent: BTreeSet<String> = BTreeSet::new();
        let mut order: Vec<(i64, &Candidate)> = cands.iter().filter(|c| c.admit.via.is_empty() && !self.admin_ok.contains(&c.id) && c.id != self.device_found).map(|c| (self.seen.get(&c.id).copied().unwrap_or(0), c)).collect();
        order.sort_by(|a, b| (a.0, &a.1.id).cmp(&(b.0, &b.1.id)));
        for (at, c) in order {
            for signer in &c.signers {
                let covered = at == SETTLED || self.windows.get(signer).is_some_and(|w| w.iter().any(|(from, until)| *from <= at && at < *until));
                let mut spans: Vec<&(i64, i64, String)> = self.opened.get(signer).into_iter().flatten().filter(|(from, until, act)| *from <= at && at < *until && !spent.contains(act)).collect();
                spans.sort();
                if let (false, Some((_, _, act))) = (covered, spans.first()) {
                    spent.insert(act.clone());
                    self.window_of.insert(c.id.clone(), (signer.clone(), act.clone()));
                    break;
                }
            }
        }
    }
}

/// The admits past the rate of their signer, by the order this device first saw them.
fn over_rate(ok: &[&Candidate], by: &BTreeMap<String, String>, seen: &Seen, now: i64) -> BTreeSet<String> {
    let mut per: BTreeMap<String, Vec<(i64, String)>> = BTreeMap::new();
    for c in ok {
        let who = by.get(&c.id).cloned().unwrap_or_default();
        if !who.starts_with("admin") {
            per.entry(who).or_default().push((seen.get(&c.id).copied().unwrap_or(now), c.id.clone()));
        }
    }
    let mut dropped = BTreeSet::new();
    let members: Vec<(i64, String)> = per.iter().filter(|(who, _)| who.starts_with("member")).flat_map(|(_, list)| list.clone()).collect();
    per.insert("members of the pool".into(), members);
    for (who, mut list) in per {
        list.sort();
        let (per_hour, per_day) = match who.as_str() {
            "members of the pool" => (OPEN_POOL_PER_HOUR, usize::MAX),
            // the person's yes opened one window for one device that proves its code: the first admit that stands spends it
            w if w.starts_with("window") => (1, 1),
            w if w.starts_with("delegate") => (ADMISSION_SIGNER_PER_HOUR, ADMISSION_SIGNER_PER_DAY),
            _ => (OPEN_PER_HOUR, usize::MAX),
        };
        let mut kept: Vec<i64> = Vec::new();
        for (at, id) in list.into_iter().filter(|(at, _)| *at != SETTLED) {
            let within = |span: i64| kept.iter().filter(|k| at.saturating_sub(**k) < span).count();
            if within(HOUR_MS) >= per_hour || within(DAY_MS) >= per_day {
                dropped.insert(id);
            } else {
                kept.push(at);
            }
        }
    }
    dropped
}

fn leaves(chain_ok: &BTreeSet<String>, acts: &BTreeMap<String, Act>) -> Vec<(String, u64, String)> {
    acts.iter().filter(|(_, a)| a.kind == "leave").filter_map(|(id, a)| {
        let Ok(Body::Leave(d)) = body::parse(a) else { return None };
        (chain_ok.contains(&d.fingerprint) && a.device_keys().contains(&d.fingerprint.as_str())).then(|| (d.fingerprint, a.at_ms, id.clone()))
    }).collect()
}

/// Build the roster from the chain and the acts held, as they stand ``now`` on a device that took the history of the pool at ``joined``.
pub fn build(chain: &Chain, acts: &BTreeMap<String, Act>, (seen, ready): (&Seen, &Seen), now: i64, joined: i64) -> Roster {
    let mut out = Roster::default();
    let removed = removals(chain, acts, &mut out);
    admission_signers(chain, acts, ready, now, joined, &mut out);
    let mut cands = candidates(acts);
    let found = founding(chain);
    let found_id = found.as_ref().map(|c| c.id.clone()).unwrap_or_default();
    cands.extend(found);
    let first = |id: &String| if *id == found_id { SETTLED } else { seen.get(id).copied().unwrap_or(now) };
    let seen_of: BTreeMap<String, i64> = cands.iter().map(|c| (c.id.clone(), first(&c.id))).collect();
    let mut life: BTreeMap<String, Vec<(i64, u64, bool)>> = BTreeMap::new();
    for c in &cands {
        life.entry(c.fingerprint.clone()).or_default().push((first(&c.id), c.at_ms, false));
    }
    for (fp, at, id) in leaves(&cands.iter().map(|c| c.fingerprint.clone()).collect(), acts) {
        life.entry(fp).or_default().push((first(&id), at, true));
    }
    life.values_mut().for_each(|events| events.sort_unstable());
    let owner = chain.epochs.first().map(|e| e.charter.pool_id()).unwrap_or_default();
    let mut facts = Facts { open: chain.latest().charter.policy == Policy::Open, owner, life, windows: out.windows.clone(), opened: out.opened.clone(), window_of: BTreeMap::new(), seen: seen_of, device_found: String::new(), admin_ok: BTreeSet::new(), admin_of: BTreeMap::new() };
    if let Some(admin) = chain.epochs.first().and_then(|e| e.charter.admins.first()).filter(|_| !found_id.is_empty()) {
        facts.admin_ok.insert(found_id.clone());
        facts.admin_of.insert(found_id.clone(), admin.fingerprint());
    }
    if !found_id.is_empty() && chain.epochs.first().is_some_and(|e| e.charter.device_founder.is_some()) {
        facts.device_found = found_id.clone();
    }
    for c in &cands {
        if let Some(a) = acts.get(&c.id).filter(|a| !chain.signers(&c.id, a).is_empty()) {
            match verdict(&c.id, a, None, chain, false) {
                Verdict::Ok => {
                    facts.admin_ok.insert(c.id.clone());
                    facts.admin_of.insert(c.id.clone(), chain.signers(&c.id, a).first().map(|k| crate::gov::keys::fingerprint_of(k)).unwrap_or_default());
                }
                Verdict::Short(h, n, why) => drop(out.short.insert(c.id.clone(), (h, n, why))),
                Verdict::Void(why) => drop(out.void.insert(c.id.clone(), why)),
            }
        }
    }
    facts.window_acts(&cands);
    let gone: BTreeSet<String> = removed.keys().cloned().collect();
    let mut limited = BTreeSet::new();
    let (mut ok, mut by) = standing(&cands, &facts, &gone, &limited);
    for _ in 0..8 {
        let more = over_rate(&ok, &by, seen, now);
        if more.is_empty() {
            break;
        }
        limited.extend(more);
        (ok, by) = standing(&cands, &facts, &gone, &limited);
    }
    for c in cands.iter().filter(|c| c.id != found_id) {
        if limited.contains(&c.id) {
            out.void.insert(c.id.clone(), "it is past the rate an admission signer or a member may admit devices, or the one device a window lets in".into());
        } else if gone.contains(&c.fingerprint) {
            out.void.insert(c.id.clone(), "that certificate was removed and does not come back".into());
        } else if !ok.iter().any(|k| k.id == c.id) && !out.short.contains_key(&c.id) && !out.void.contains_key(&c.id) {
            out.void.insert(c.id.clone(), "nobody who may admit a device signed it".into());
        }
    }
    out.standing = ok.iter().map(|c| c.id.clone()).collect();
    // each event is its time signed and whether it is a leave, so a leave stands against the admit of the same millisecond
    let mut events: BTreeMap<String, Vec<(u64, bool)>> = BTreeMap::new();
    for c in &ok {
        events.entry(c.fingerprint.clone()).or_default().push((c.at_ms, false));
    }
    let admitted: BTreeSet<String> = ok.iter().map(|c| c.fingerprint.clone()).collect();
    for (fp, at, _) in leaves(&admitted, acts) {
        events.entry(fp).or_default().push((at, true));
    }
    for (fp, mut list) in events {
        list.sort_unstable();
        let Some((at, left)) = list.last().copied() else { continue };
        let admits = || ok.iter().filter(|c| c.fingerprint == fp);
        let Some(c) = admits().max_by_key(|c| (c.at_ms, c.id.clone())) else { continue };
        // `by` is `open` only where nobody vouched for the certificate (`sharing`): one standing admit that no member signed for a device on
        // its segment vouches for it, whatever is signed later; but only an admit since the device's last leave counts, so a device that left and
        // came back through `open` is not vouched for by the admit of its first stay
        let last_leave = list.iter().filter(|(_, left)| *left).map(|(at, _)| *at).max();
        let vouched = admits().filter(|c| c.admit.via != "segment" && last_leave.is_none_or(|left| c.at_ms > left)).max_by_key(|c| (c.at_ms, c.id.clone()));
        let came = vouched.map_or_else(|| "open".into(), |v| v.admit.how.clone());
        let status = if gone.contains(&fp) { Status::Revoked } else if left { Status::Left } else { Status::Active };
        out.signed_by.insert(fp.clone(), by.get(&c.id).cloned().unwrap_or_default());
        out.admitted_by.insert(fp.clone(), c.id.clone());
        out.devices.insert(fp.clone(), Device { fingerprint: fp.clone(), cert: hex(&c.der), name: clean(&c.admit.name), status, at, by: came, person: vouched.unwrap_or(c).admit.person.clone() });
    }
    for (fp, id) in &removed {
        let known = cands.iter().find(|c| &c.fingerprint == fp);
        let at = acts.get(id).map_or(0, |a| a.at_ms);
        out.devices.insert(fp.clone(), Device { fingerprint: fp.clone(), cert: known.map(|c| hex(&c.der)).unwrap_or_default(), name: known.map(|c| clean(&c.admit.name)).unwrap_or_default(), status: Status::Revoked, at, by: "removed".into(), person: known.map(|c| c.admit.person.clone()).unwrap_or_default() });
    }
    out
}
