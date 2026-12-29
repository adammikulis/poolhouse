//! The lease table: held and queued leases, who is next, what is free. Pure state; time and
//! the pool's view of other devices come in as arguments so every rule can be tested.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use super::live;
use super::slots::Served;
use super::policy::{capped, default_estimate, sort_key};
use super::types::{Config, Lease, Request, Resource, State, MAX_RESOURCES, MAX_TAG};
use crate::error::{Error, Result};
use crate::node::update_activity::GrantReservation;

/// Pool-wide claims other devices hold, from the board: (board, resource key) to holder.
pub type Foreign = BTreeMap<(String, String), String>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Why {
    Released,
    Expired,
    DeadHolder,
    /// A queued request nobody polled for any more.
    Abandoned,
    /// A pool-wide claim another device's board shows was acquired first: the pool holds it for that device.
    Lost,
}

impl Why {
    pub fn word(self) -> &'static str {
        match self {
            Why::Released => "release",
            Why::Expired => "expire",
            Why::DeadHolder => "dead",
            Why::Abandoned => "abandon",
            Why::Lost => "lost",
        }
    }
}

/// What happened to the table, for the board to be told.
#[derive(Clone, Debug)]
pub enum Event {
    Granted(Lease),
    Ended(Lease, Why),
    /// ``to`` was granted resources ``from`` held until it expired or its process died.
    Takeover { from: Box<Lease>, why: Why, to: Box<Lease> },
}

#[derive(Serialize, Deserialize, Default, Debug)]
pub struct Table {
    pub leases: Vec<Lease>,
    pub next_seq: u64,
    /// Recovery projection only; ledger is authoritative. Unknown capacity is not
    /// inferred from default memory configuration or a resource DTO.
    #[serde(skip)]
    pub(crate) local_allocations_unresolved:std::sync::Arc<std::sync::atomic::AtomicBool>,
}

fn capacity(cfg: &Config, served: &Served, r: &Resource) -> Option<u64> {
    match r {
        Resource::ModelSlot { model, .. } if !r.exclusive() => Some(served.slots(model)),
        Resource::CpuSlots { .. } => Some(u64::from(cfg.cpu_slots)),
        Resource::MemoryMb { .. } if cfg.memory_mb > 0 => Some(cfg.memory_mb),
        _ => None,
    }
}

/// The most seconds one renewal may keep a lease: what the configuration allows, and for a quiet lease that no process stands behind
/// (nothing ends it when its holder is gone) no more than the default time.
fn longest(cfg: &Config, quiet_unbound: bool) -> u64 {
    let allowed = cfg.max_ttl_s.max(1);
    if quiet_unbound { allowed.min(cfg.default_ttl_s.max(1)) } else { allowed }
}

fn over_capacity(r: &Resource, cap: u64) -> Error {
    let what = format!("{} asks for {} and this device allows less", r.word(), r.amount());
    match r {
        Resource::CpuSlots { .. } => crate::limits::refuse(&what, cap, "cpu_slots", "lease-config.json"),
        _ => crate::limits::refuse(&what, cap, "memory_mb", "lease-config.json"),
    }
}

fn same_resources(a: &[Resource], b: &[Resource]) -> bool {
    a.len() == b.len() && a.iter().all(|r| b.contains(r))
}

impl Table {
    pub fn find(&self, id: &str) -> Option<&Lease> {
        self.leases.iter().find(|l| l.id == id)
    }

    /// Queued leases in grant order.
    pub fn queue(&self, cfg: &Config, now: u64) -> Vec<&Lease> {
        let mut queued: Vec<&Lease> = self.leases.iter().filter(|l| l.state == State::Queued).collect();
        queued.sort_by_key(|l| sort_key(l, cfg, now));
        queued
    }

    /// Drop held leases whose time ran out or whose process is gone, and queued requests
    /// whose requester went away or stopped asking.
    pub fn sweep(&mut self, now: u64) -> Vec<(Lease, Why)> {
        let mut ended = Vec::new();
        self.leases.retain(|l| {
            let why = if l.expires_ms <= now {
                Some(if l.state == State::Held { Why::Expired } else { Why::Abandoned })
            } else if l.pid != 0 && !live::is_alive(l.pid, l.pid_start) {
                Some(if l.state == State::Held { Why::DeadHolder } else { Why::Abandoned })
            } else {
                None
            };
            if let Some(why) = why {
                ended.push((l.clone(), why));
            }
            why.is_none()
        });
        ended
    }

    /// End the held leases whose pool-wide claim the board gives to another device (its acquire came first), so one device holds it pool-wide.
    pub fn yield_to(&mut self, foreign: &Foreign) -> Vec<(Lease, Why)> {
        let mut ended = Vec::new();
        self.leases.retain(|l| {
            let lost = l.state == State::Held && !l.local && l.resources.iter().any(|r| r.pool_wide() && foreign.contains_key(&(l.board.clone(), r.key())));
            if lost {
                ended.push((l.clone(), Why::Lost));
            }
            !lost
        });
        ended
    }

    /// Add a request to the queue (or hand back the one this holder already has for the same
    /// resources). Refuses what could never be granted.
    pub(super) fn enqueue(&mut self, cfg: &Config, now: u64, req: &Request, (id, tree): (String, usize),
        pid_start: Option<u64>, reservation: &GrantReservation<'_>) -> Result<String> {
        if self.local_allocations_unresolved.load(std::sync::atomic::Ordering::Acquire) && !super::types::claims_only(&req.resources) {
            return Err(Error::say("unavailable","local allocation recovery is unavailable","none","retry"));
        }
        if !reservation.allows_compute() && !super::types::claims_only(&req.resources) {
            return Err(Error::say("update_pending", "new compute admission waits for the node update", "none", "retry"));
        }
        if req.resources.is_empty() || req.resources.len() > MAX_RESOURCES {
            return Err(Error::Invalid(format!("a lease asks for one to {MAX_RESOURCES} resources")));
        }
        for r in &req.resources {
            r.check()?;
            if let Some(cap) = capacity(cfg, &Served::default(), r).filter(|cap| r.amount() > *cap) {
                return Err(over_capacity(r, cap));
            }
        }
        let keys: Vec<String> = req.resources.iter().map(Resource::key).collect();
        if keys.iter().enumerate().any(|(i, k)| keys[..i].contains(k)) {
            return Err(Error::Invalid("a lease names each resource once".into()));
        }
        if req.tag.len() > MAX_TAG || !req.tag.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-' | b':')) {
            return Err(Error::Invalid(format!("a tag is up to {MAX_TAG} letters, digits, dots, dashes, colons and underscores")));
        }
        if req.quiet && !req.resources.iter().all(Resource::may_be_quiet) {
            return Err(Error::Invalid("only the GPU and the request line of a server are taken quietly".into()));
        }
        let holder = format!("{}/{}", req.board, req.name);
        let ttl_s = req.ttl_s.unwrap_or(cfg.default_ttl_s).clamp(1, longest(cfg, req.quiet && req.pid == 0));
        if let Some(mine) = self.leases.iter_mut().find(|l| l.holder == holder && l.tag == req.tag && same_resources(&l.resources, &req.resources)) {
            mine.expires_ms = now + if mine.state == State::Held { ttl_s } else { cfg.queue_patience_s } * 1000;
            return Ok(mine.id.clone());
        }
        self.room_for(cfg, &holder, 1, tree)?;
        let estimate_s = req.estimate_s.unwrap_or_else(|| default_estimate(req.class, cfg));
        self.next_seq += 1;
        self.leases.push(Lease {
            id: id.clone(), holder, board: req.board.clone(), name: req.name.clone(), resources: req.resources.clone(), class: req.class,
            state: State::Queued, estimate_s, seq: self.next_seq, since_ms: now, granted_ms: 0,
            expires_ms: now + cfg.queue_patience_s * 1000, pid: req.pid, pid_start,
            remote: req.remote, local: req.local, ttl_s, tag: req.tag.clone(), quiet: req.quiet,
        });
        Ok(id)
    }

    /// Refuse ``more`` leases for ``holder`` when the table, the holder or the process tree of the holder (which keeps ``tree`` already)
    /// would keep more than the configuration allows.
    pub fn room_for(&self, cfg: &Config, holder: &str, more: usize, tree: usize) -> Result<()> {
        if self.leases.iter().filter(|l| l.holder == holder).count() + more > cfg.max_leases_per_holder {
            return Err(crate::limits::refuse("a session holds as many leases as it may: release one first", cfg.max_leases_per_holder, "max_leases_per_holder", "lease-config.json"));
        }
        if tree + more > cfg.max_leases_per_lineage {
            return Err(crate::limits::refuse("the sessions of this process tree hold as many leases as they may: release one first", cfg.max_leases_per_lineage, "max_leases_per_lineage", "lease-config.json"));
        }
        if self.leases.len() + more > cfg.max_leases {
            return Err(crate::limits::refuse("this device's lease table is full: try again shortly", cfg.max_leases, "max_leases", "lease-config.json"));
        }
        Ok(())
    }

    fn free_for(&self, l: &Lease, ahead: &[Lease], cfg: &Config, now: u64, foreign: &Foreign, served: &Served) -> bool {
        if self.local_allocations_unresolved.load(std::sync::atomic::Ordering::Acquire) && !super::types::claims_only(&l.resources) {return false;}
        if capped(l, &self.leases, cfg, now) {
            return false;
        }
        l.resources.iter().all(|r| {
            if r.pool_wide() && !l.local && foreign.contains_key(&(l.board.clone(), r.key())) {
                return false;
            }
            let held = self.leases.iter().filter(|o| o.state == State::Held && o.id != l.id);
            if held.clone().any(|o| o.party() != l.party() && o.resources.iter().any(|x| r.conflicts(x))) {
                return false;
            }
            if let Some(cap) = capacity(cfg, served, r) {
                let used: u64 = held.flat_map(|o| o.resources.iter()).filter(|x| r.counts_with(x)).map(Resource::amount).sum();
                if used + r.amount() > cap {
                    return false;
                }
            }
            !ahead.iter().any(|o| o.party() != l.party() && o.resources.iter().any(|x| r.contends(x)))
        })
    }

    /// Grant what can be granted, in queue order; a request never overtakes an earlier one
    /// that wants the same resource. ``ended`` are the leases just swept, so a grant onto
    /// resources a dead or expired holder had is recorded as a takeover.
    pub(super) fn schedule(&mut self, cfg: &Config, now: u64, foreign: &Foreign, served: &Served, ended: &[(Lease, Why)],
        reservation: &GrantReservation<'_>) -> Vec<Event> {
        let order: Vec<String> = self.queue(cfg, now).iter().map(|l| l.id.clone()).collect();
        let (mut ahead, mut events) = (Vec::new(), Vec::new());
        for id in order {
            let Some(l) = self.find(&id).cloned() else { continue };
            if (self.local_allocations_unresolved.load(std::sync::atomic::Ordering::Acquire) || !reservation.allows_compute()) &&
                !super::types::claims_only(&l.resources) {continue;}
            if !self.free_for(&l, &ahead, cfg, now, foreign, served) {
                if !capped(&l, &self.leases, cfg, now) {
                    ahead.push(l);
                }
                continue;
            }
            let Some(mine) = self.leases.iter_mut().find(|o| o.id == id) else { continue };
            mine.state = State::Held;
            mine.granted_ms = now;
            mine.expires_ms = now + mine.ttl_s * 1000;
            let granted = mine.clone();
            for (old, why) in ended.iter().filter(|(o, w)| o.state == State::Held && matches!(w, Why::Expired | Why::DeadHolder) && o.party() != granted.party()) {
                if old.resources.iter().any(|x| granted.resources.iter().any(|r| r.contends(x))) {
                    events.push(Event::Takeover { from: Box::new(old.clone()), why: *why, to: Box::new(granted.clone()) });
                }
            }
            events.push(Event::Granted(granted));
        }
        events
    }

    /// Remove a lease its holder gives back (or cancels while queued).
    pub fn release(&mut self, id: &str, holder: &str) -> Result<Lease> {
        let at = self.leases.iter().position(|l| l.id == id).ok_or_else(|| Error::Invalid("no such lease".into()))?;
        if self.leases[at].holder != holder {
            return Err(Error::Denied("that lease is held by another identity".into()));
        }
        Ok(self.leases.remove(at))
    }

    /// Extend a held lease by ``ttl_s`` (its own when 0), or keep a queued request waiting.
    pub fn renew(&mut self, cfg: &Config, now: u64, id: &str, holder: &str, ttl_s: u64) -> Result<&Lease> {
        let l = self.leases.iter_mut().find(|l| l.id == id).ok_or_else(|| Error::Invalid("no such lease".into()))?;
        if l.holder != holder {
            return Err(Error::Denied("that lease is held by another identity".into()));
        }
        if l.state == State::Held {
            if ttl_s != 0 {
                l.ttl_s = ttl_s.clamp(1, longest(cfg, l.quiet && l.pid == 0));
            }
            l.expires_ms = now + l.ttl_s * 1000;
        } else {
            l.expires_ms = now + cfg.queue_patience_s * 1000;
        }
        Ok(&*l)
    }

    /// Bind a lease its holder has to the process ``pid``, which must be running: the lease then ends with that process.
    pub fn bind(&mut self, id: &str, holder: &str, pid: u32) -> Result<&Lease> {
        let start = live::start_of(pid).ok_or_else(|| Error::Invalid("pid is not a running process".into()))?;
        let l = self.leases.iter_mut().find(|l| l.id == id).ok_or_else(|| Error::Invalid("no such lease".into()))?;
        if l.holder != holder {
            return Err(Error::Denied("that lease is held by another identity".into()));
        }
        if l.remote {
            return Err(Error::Invalid("a remote holder has no local pid; its lease lives by expiry".into()));
        }
        l.pid = pid;
        l.pid_start = Some(start);
        Ok(&*l)
    }

    /// A queued lease's place (1 is next; 0 when held) and a rough wait in seconds: what the
    /// holders in its way still estimate to run, plus the estimates of the queued ahead of it
    /// that want the same things.
    pub fn standing(&self, cfg: &Config, now: u64, id: &str) -> (usize, u64) {
        let Some(l) = self.find(id).filter(|l| l.state == State::Queued) else { return (0, 0) };
        let queue = self.queue(cfg, now);
        let place = queue.iter().position(|o| o.id == id).map_or(0, |i| i + 1);
        let overlap = |o: &Lease| o.resources.iter().any(|x| l.resources.iter().any(|r| r.contends(x)));
        let blocking = self.leases.iter().filter(|o| o.state == State::Held && o.party() != l.party() && overlap(o));
        let remaining = blocking.map(|o| (o.granted_ms + o.estimate_s * 1000).saturating_sub(now) / 1000).max().unwrap_or(0);
        let before: u64 = queue[..place.saturating_sub(1)].iter().filter(|o| overlap(o)).map(|o| o.estimate_s).sum();
        (place, remaining + before)
    }
}
