//! The connections kept with members: the one this device keeps open to a member so the member can reach it (it may be behind NAT),
//! the one a member keeps open to this device, and what closes them when a member is removed.

use std::collections::BTreeSet;
use std::net::SocketAddr;
use std::sync::{Arc, Mutex, Weak};

use serde_json::json;

use super::{activity_error, locked, tracked_node, Net};
use crate::error::Result;
use crate::node::update_activity::{AdmittedEffect, EffectFlow, Source};
use crate::peer::PeerClient;

/// Cleanup follows the owned setup even through unwind, without counting an idle connection as work.
pub(super) struct AttachCleanup<'a> { pub(super) net: &'a Net, pub(super) fingerprint: &'a str }
impl Drop for AttachCleanup<'_> {
    fn drop(&mut self) {
        let Ok(_cleanup)=self.net.activity.maintenance(Source::Network) else { return };
        if let Ok(mut kept)=locked(&self.net.attaching) { kept.remove(self.fingerprint); }
    }
}

impl Net {
    /// Keep one connection open to ``fp`` for it to send this device requests down, unless one is already kept: this device may be behind
    /// NAT, where the member cannot dial it but this device can dial the member. Returns the thread that keeps it, None when one is kept.
    pub fn attach(&self, fp: &str, addr: SocketAddr) -> Option<std::thread::JoinHandle<()>> {
        let net = self.this.get().and_then(Weak::upgrade)?;
        let admitted = self.activity.admit_effect(Source::Network,EffectFlow::Attach).ok()?;
        let mut kept = locked(&self.attaching).ok()?;
        if kept.contains_key(fp) {
            return None;
        }
        kept.insert(fp.to_string(), None);
        drop(kept);
        let owned = fp.to_string();
        let started = std::thread::Builder::new().name("peer-attach".into()).spawn(move || {
            let _ = net.attach_run(&owned, addr, admitted);
        });
        if started.is_err() {
            locked(&self.attaching).ok()?.remove(fp);
        }
        started.ok()
    }

    pub(super) fn attach_run(&self, fp: &str, addr: SocketAddr, admitted: AdmittedEffect) -> Result<()> {
        let setup=self.activity.continue_effect(&admitted,Source::Network,EffectFlow::Attach).map_err(activity_error)?;
        let _cleanup=AttachCleanup { net:self, fingerprint:fp };
        if !self.is_member(fp) {
            return Ok(());
        }
        let mut c = PeerClient::connect_long(&self.me, addr, Some(fp))?;
        self.vouch_member(fp, addr.ip());
        if let Some(slot) = locked(&self.attaching)?.get_mut(fp) {
            *slot = c.closer();
        }
        c.call(&json!({"op": "attach"}))?;
        self.session_opened(fp);
        drop(setup);
        drop(admitted);
        let ended = c.serve(self, addr.ip());
        self.session_closed(fp);
        ended.map(|_| ())
    }

    pub(crate) fn is_member(&self, fp: &str) -> bool {
        tracked_node(&self.node, Source::Network).is_ok_and(|n| n.members.is_active(fp))
    }

    /// Close the connections kept with devices this one no longer lists as active members, the ones it keeps open to a member (`attach`)
    /// and the ones a member opened to it, and forget the addresses only such devices were at.
    pub fn drop_removed(&self) {
        let Ok(_activity) = self.activity.maintenance(Source::Network) else { return };
        let mut held: BTreeSet<String> = self.attaching.lock().map(|m| m.keys().cloned().collect()).unwrap_or_default();
        held.extend(self.reverse.lock().map(|m| m.keys().cloned().collect::<Vec<_>>()).unwrap_or_default());
        let Ok(node) = tracked_node(&self.node, Source::Network) else { return };
        let gone: Vec<String> = held.into_iter().filter(|fp| !node.members.is_active(fp)).collect();
        self.places.forget_unless(|fp| node.members.is_active(fp));
        self.relays.hang_up_unless(|fp| node.members.is_active(fp));
        drop(node);
        for fp in gone {
            if let Ok(kept) = self.attaching.lock() {
                if let Some(Some(stream)) = kept.get(&fp) {
                    let _ = crate::sys::hang_up(stream);
                }
            }
            let link = self.reverse.lock().ok().and_then(|m| m.get(&fp).cloned());
            if let Some(link) = link {
                self.drop_reverse(&fp, &link);
            }
        }
    }

    /// Hold the connection ``client`` (a member's, opened to this device) as the way to send that member requests; one from a device that is
    /// not an active member is closed.
    pub fn register_reverse(&self, client: PeerClient) {
        let Ok(_activity) = self.activity.maintenance(Source::Network) else { return };
        let fp = client.fingerprint.clone();
        if !self.is_member(&fp) {
            self.session_closed(&fp);
            return;
        }
        let replaced = self.reverse.lock().ok().and_then(|mut m| m.insert(fp.clone(), Arc::new(Mutex::new(client))));
        if replaced.is_some() {
            self.session_closed(&fp);
        }
        self.mark_channel(&fp, true);
    }

    /// Record in the peer's facts whether it keeps a connection open to this device (`pool_status` says `channel`).
    fn mark_channel(&self, fp: &str, open: bool) {
        let Ok(_activity) = self.activity.maintenance(Source::Network) else { return };
        if let Ok(mut n) = tracked_node(&self.node, Source::Network) {
            n.facts.peer(fp).channel = open;
        }
    }

    pub(super) fn drop_reverse(&self, fp: &str, link: &Arc<Mutex<PeerClient>>) {
        let Ok(_activity) = self.activity.maintenance(Source::Network) else { return };
        let removed = self.reverse.lock().ok().is_some_and(|mut m| m.get(fp).is_some_and(|l| Arc::ptr_eq(l, link)) && m.remove(fp).is_some());
        if removed {
            self.session_closed(fp);
            self.mark_channel(fp, false);
        }
    }

    /// Whether ``fp`` keeps a connection open to this device for requests to go down (it cannot be dialed).
    pub(crate) fn reaches_over_its_connection(&self, fp: &str) -> bool {
        self.reverse.lock().is_ok_and(|m| m.contains_key(fp))
    }
}
