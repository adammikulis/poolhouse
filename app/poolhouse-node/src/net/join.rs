//! Joining a pool: the open join, the join code on both ends, and the window that takes a code.

use std::net::SocketAddr;

use serde_json::{json, Value};

use super::{join_hint, locked, tracked_node, Net};
use crate::error::{Error, Result};
use crate::fsutil::unhex;
use crate::gate::Permit;
use crate::join_code::{context_for, new_code, Session, Window};
use crate::node::update_activity::{AdmittedEffect, EffectFlow, Source};
use crate::node::Node;
use crate::peer::{self, PeerClient};
use crate::poolops::wall_ms;
use super::activity_error;

impl Net {
    // -- joining ----------------------------------------------------------
    /// Join the pool of the device at ``addr`` whose certificate has fingerprint ``expect``,
    /// under its policy `open`; the device is enrolled here and this one there. Only `join` asks for it.
    fn join_open(&self, addr: SocketAddr, expect: &str, effect: &AdmittedEffect) -> Result<()> {
        let _child=self.activity.continue_effect(effect,Source::Network,EffectFlow::Join).map_err(activity_error)?;
        if !crate::netif::on_segment(addr.ip()) {
            return Err(Error::Denied(format!("{} is not on a network this device is on; a device joins without a code only from the same network, so use a join code", addr.ip())));
        }
        let mut c = PeerClient::connect(&self.me, addr, Some(expect))?;
        let name = tracked_node(&self.node, Source::Network)?.own_name();
        let ask = peer::hello_request(&*tracked_node(&self.node, Source::Network)?);
        let hello = c.call(&ask)?;
        tracked_node(&self.node, Source::Network)?.observe_build(&c.fingerprint, &hello);
        if hello["project"].as_str().unwrap_or("") != tracked_node(&self.node, Source::Network)?.members.project {
            return Err(Error::Denied("that pool belongs to another project".into()));
        }
        if hello["policy"] != "open" {
            return Err(Error::Denied("that pool does not take a device without a code".into()));
        }
        let reply = c.call(&json!({"op": "join_open", "name": name, "port": self.port}))?;
        self.adopt(&c, &reply, addr)
    }

    /// Take the pool a device's reply describes, when this device has joined it: this device becomes a member of it (a device in no
    /// pool yet), or takes the acts the reply holds into the pool it is already in.
    fn adopt(&self, c: &PeerClient, reply: &Value, addr: SocketAddr) -> Result<()> {
        let read = |key: &str| -> Result<Vec<crate::gov::act::Act>> { serde_json::from_value(reply[key].clone()).map_err(|_| Error::Invalid(format!("{key} is a list of acts"))) };
        let found: crate::gov::act::Act = serde_json::from_value(reply["found"].clone()).map_err(|_| Error::Invalid("found is an act".into()))?;
        let (settled, admission_signers, rest) = (read("settled")?, read("admission_signers")?, read("acts")?);
        let mut node = tracked_node(&self.node, Source::Network)?;
        if reply["pool"].as_str() != Some(found.pool.as_str()) {
            return Err(Error::Denied("the pool the device named is not the pool its founding act makes".into()));
        }
        if node.members.gov().is_some_and(|g| g.id == found.pool) {
            node.gov_ingest_many(admission_signers.into_iter().chain(rest).collect(), false)?;
        } else {
            node.adopt_governed(found, settled, admission_signers, rest)?;
        }
        node.facts.set_addr(&c.fingerprint, &addr.to_string())?;
        node.facts.peer(&c.fingerprint).last_seen_ms = wall_ms();
        self.vouch_under(&node, &c.fingerprint, addr.ip());
        Ok(())
    }

    // -- join code ----------------------------------------------------------
    /// The server half of the join-code exchange, run under the node lock by `peer::dispatch`; ``place`` is the one the asking
    /// connection holds on the listener.
    pub fn join_code_step(&self, node: &mut Node, der: &[u8], op: &str, req: &Value, place: Option<&Permit>) -> Result<Value> {
        let fp = crate::cert::cert_fingerprint(der);
        let mut window = locked(&self.window)?;
        let w = window.as_mut().filter(|w| w.open(wall_ms())).ok_or_else(|| Error::Denied("this device is not accepting a join code".into()))?;
        if op == "join_exchange" {
            let nonce = req.get("nonce").and_then(Value::as_str).filter(|n| n.len() <= 64).ok_or_else(|| Error::Invalid("a nonce is sent".into()))?;
            let name = req.get("name").and_then(Value::as_str).unwrap_or("").to_string();
            let mut s = Session::start(false, &w.code, &context_for(nonce), &node.cert.fingerprint(), &fp);
            if let Err(e) = s.receive(req.get("message").and_then(Value::as_str).unwrap_or("")) {
                w.failed();
                return Err(e);
            }
            let message = s.message();
            w.session = Some((fp, name, s));
            return Ok(json!({"message": message}));
        }
        let Some((_, name, session)) = w.session.take().filter(|(who, _, _)| *who == fp) else {
            return Err(Error::Denied("no exchange is open for this device".into()));
        };
        if !session.check(req.get("confirmation").and_then(Value::as_str).unwrap_or("")) {
            let left = w.failed();
            if !left {
                *window = None;
                node.facts.join_code_until_ms = 0;
            }
            return Err(Error::Denied(if left { "wrong code".into() } else { "wrong code; the join-code window is closed".into() }));
        }
        peer::record_json(node, "")?;
        peer::hold(place)?;
        node.enrol_device(der, &name, "join-code", w.by_yes, w.owner)?;
        let mut grant = peer::record_json(node, &fp)?;
        grant["v"] = json!(1);
        self.overlay_admitted(node, &fp, &mut grant);
        let grant = grant.to_string().into_bytes();
        *window = None;
        node.facts.join_code_until_ms = 0;
        Ok(json!({"confirmation": session.confirmation()?, "grant": crate::fsutil::hex(&grant), "tag": session.seal(&grant)?}))
    }

    /// Open a join-code window: returns the code (``passphrase`` when given) and seconds it lasts. ``presigned``: the admit of the
    /// device that will use the window was signed (and submitted here) before, so this device needs no signer to open it; the window
    /// still admits nothing a person's key did not sign for. ``by_yes``: the call carried the person's ticket and the window act their
    /// key signed under it, so this device may sign the admit of the one device that proves the code.
    pub(super) fn open_window(&self, passphrase: &str, ttl_s: u64, presigned: bool, by_yes: bool, owner: bool, effect: &AdmittedEffect) -> Result<Value> {
        let _child=self.activity.continue_effect(effect,Source::Network,EffectFlow::AddDevice).map_err(activity_error)?;
        let code = if passphrase.is_empty() { new_code()? } else { passphrase.to_string() };
        if code.len() < 6 || code.len() > 200 {
            return Err(Error::Invalid("a passphrase is 6 to 200 characters".into()));
        }
        let until = wall_ms() + ttl_s.clamp(1, 600) * 1000;
        let mut node = tracked_node(&self.node, Source::Network)?;
        if !presigned {
            node.can_admit(by_yes)?;
        }
        let window = Window::new(&code, until).for_owner(owner);
        *locked(&self.window)? = Some(if by_yes { window.by_yes() } else { window });
        node.facts.join_code_until_ms = until;
        Ok(json!({"code": code, "expires_in_s": ttl_s.clamp(1, 600), "port": self.port, "fingerprint": self.me.fingerprint(), "role": if owner { "owner" } else { "guest" }}))
    }

    /// Join the device at ``addr`` using its code (without one, join its pool under policy
    /// `open`, which needs its certificate fingerprint); this device must be alone in its pool.
    pub fn join_pool(&self, addr: SocketAddr, passphrase: &str, fingerprint: &str) -> Result<Value> {
        self.admitted(Source::Network, EffectFlow::Join, |op| self.join(addr, passphrase, fingerprint, op))
    }
    pub(super) fn join(&self, addr: SocketAddr, passphrase: &str, fingerprint: &str, effect: &AdmittedEffect) -> Result<Value> {
        let _child=self.activity.continue_effect(effect,Source::Network,EffectFlow::Join).map_err(activity_error)?;
        let (alone, name) = {
            let n = tracked_node(&self.node, Source::Network)?;
            (n.members.can_join_other(), n.own_name())
        };
        if !alone {
            return Err(Error::Denied("a device that is in a pool does not change pool".into()));
        }
        if passphrase.is_empty() {
            if !crate::cert::valid_fingerprint(fingerprint) {
                return Err(Error::Invalid("without a passphrase the device is named by its fingerprint".into()));
            }
            self.join_open(addr, fingerprint, effect).map_err(join_hint)?;
            return Ok(json!({"pool": tracked_node(&self.node, Source::Network)?.members.id, "peer": fingerprint, "approved": self.approved_words()?}));
        }
        let mut c = PeerClient::connect(&self.me, addr, None)?;
        let nonce = crate::fsutil::random_hex(16)?;
        let mut s = Session::start(true, passphrase, &context_for(&nonce), &self.me.fingerprint(), &c.fingerprint);
        let reply = c.call(&json!({"op": "join_exchange", "message": s.message(), "nonce": nonce, "name": name}))?;
        s.receive(reply["message"].as_str().unwrap_or(""))?;
        let reply = c.call(&json!({"op": "join_confirm", "confirmation": s.confirmation()?, "port": self.port}))?;
        if !s.check(reply["confirmation"].as_str().unwrap_or("")) {
            return Err(Error::Denied("the device did not prove it knew the code".into()));
        }
        let grant = reply["grant"].as_str().and_then(unhex).ok_or_else(|| Error::Invalid("the grant is hex".into()))?;
        if !s.open(&grant, reply["tag"].as_str().unwrap_or("")) {
            return Err(Error::Denied("the grant does not carry the exchange's tag".into()));
        }
        let grant: Value = serde_json::from_slice(&grant)?;
        self.adopt(&c, &grant, addr)?;
        self.overlay_ask(&c.fingerprint, addr, &grant);
        let ask = peer::hello_request(&*tracked_node(&self.node, Source::Network)?);
        if let Ok(hello) = c.call(&ask) {
            tracked_node(&self.node, Source::Network)?.observe_build(&c.fingerprint, &hello);
        }
        Ok(json!({"pool": grant["pool"], "peer": c.fingerprint, "approved": self.approved_words()?, "tailnet": grant["tailnet"] == true}))
    }

    /// How the pool this device is in approves a change, in the words the joiner's screen shows (a pool approved by a typed yes says so plainly).
    fn approved_words(&self) -> Result<Value> {
        let node = tracked_node(&self.node, Source::Network)?;
        Ok(node.members.gov().map_or(Value::Null, |g| json!(g.state().chain.latest().charter.floors.sensitive.approval())))
    }
}
