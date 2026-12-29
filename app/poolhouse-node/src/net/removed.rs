//! A removal reaches the device it removes. A removed device is never synced with again and its certificate is refused at every
//! member's handshake, so it hears of its removal from nobody unless a member that holds the act hands it over.

use std::sync::{Arc, Mutex};

use super::{locked, tracked_node, Net, Out};
use crate::membership::Status;
use crate::node::update_activity::{EffectFlow, Source};
use crate::peer::PeerClient;
use crate::poolops::wall_ms;

/// How long after its removal a device is still looked for to be told.
const TELL_FOR_MS: u64 = 30 * 24 * 3_600_000;

impl Net {
    /// Hand each removed device that has not had it its removal, each on a thread of its own, and none for a device one is still out
    /// for. A device that could not be reached is tried again after its backoff, unless ``force``, until `TELL_FOR_MS` after its removal.
    /// Who has been told is not kept across a restart: such a device is asked once more, and has nothing to take.
    pub(super) fn tell_removed(&self, force: bool) {
        for (fp, addr) in self.untold(force) {
            self.tell(fp, addr, None);
        }
    }

    fn untold(&self, force: bool) -> Vec<(String, Option<String>)> {
        let Ok(mut n) = tracked_node(&self.node, Source::Network) else { return Vec::new() };
        let me = self.me.fingerprint();
        if !n.members.is_active(&me) {
            return Vec::new();
        }
        let now = wall_ms();
        let mut out = Vec::new();
        for device in n.members.devices() {
            let fp = device.fingerprint;
            let facts = n.facts.peers.get(&fp);
            if device.status != Status::Revoked {
                // one let back in is told again if it is removed again
                if facts.is_some_and(|f| f.told_removed) {
                    n.facts.peer(&fp).told_removed = false;
                }
                continue;
            }
            if now.saturating_sub(device.at) > TELL_FOR_MS {
                continue;
            }
            let Some(facts) = facts.filter(|f| !f.told_removed && (force || f.retry_at_ms <= now)) else { continue };
            let addr = facts.addr.clone();
            if addr.is_some() || self.overlay_address(&fp).is_some() {
                out.push((fp, addr));
            }
        }
        out
    }

    /// Tell ``fp`` over ``kept``, the connection it opened to this device, else by dialing it.
    pub(super) fn tell(&self, fp: String, addr: Option<String>, kept: Option<Arc<Mutex<PeerClient>>>) {
        let Some(net) = self.this.get().and_then(std::sync::Weak::upgrade) else { return };
        let Ok(admitted) = self.activity.admit_effect(Source::Sync, EffectFlow::Sync) else { return };
        // One dial at a time to each place a device is recorded at: one still out to where it was holds up none to where it is now.
        // A device reached over its own connection is told whether or not a dial is out.
        let dialed = kept.is_none();
        let dial = format!("{fp} {}", addr.as_deref().unwrap_or(""));
        if dialed && !locked(&self.syncing).is_ok_and(|mut s| s.insert(dial.clone())) {
            return;
        }
        let out = dialed.then(|| Out { net: net.clone(), fingerprint: dial });
        let _ = std::thread::Builder::new().name("peer-removal".into()).spawn(move || {
            let _held = (out, admitted);
            let told = match kept {
                Some(link) => locked(&link).and_then(|mut c| crate::gov::wire::send_removal(&net.node, &mut c)),
                None => net.reach(&fp, addr.and_then(|a| a.parse().ok()), false).and_then(|(mut c, _)| crate::gov::wire::send_removal(&net.node, &mut c)),
            };
            if let Ok(mut n) = tracked_node(&net.node, Source::Network) {
                let facts = n.facts.peer(&fp);
                if matches!(told, Ok(true)) {
                    facts.told_removed = true;
                } else if dialed {
                    facts.fails = facts.fails.saturating_add(1);
                    facts.retry_at_ms = wall_ms() + (1000u64 << facts.fails.min(10)).min(600_000);
                }
            }
        });
    }
}
