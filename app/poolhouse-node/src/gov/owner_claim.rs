//! A first owner claim is authorized by the founding device's local person session.
//! Peers trust that device's assertion of local session authentication; the
//! signature itself cannot prove that the requester was a person.
use ed25519_dalek::Signer;
use serde_json::{json, Value};
use crate::error::{Error, Result};
use crate::fsutil::hex;
use crate::node::Node;
use super::act::{Act, ActSig, SigKind};
use super::keys::{AdminKey, Alg, Role};

impl Node {
    pub(crate) fn claim_person(&mut self, token: &str) -> Result<crate::identity::Holder> {
        let holder = self.tokens.resolve(token).cloned().ok_or_else(|| Error::Denied("A registered person session is needed.".into()))?;
        if self.asking.token != crate::identity::Tokens::key(token)
            || (crate::lineage::ENFORCED && !self.tokens.lineage_of(token).is_some_and(|bound| crate::lineage::shares(bound, &self.asking.peer.lineage()))) {
            return Err(Error::Denied("The person session token is not bound to this requesting process.".into()));
        }
        if !crate::presence::person_session(self, &holder) || !self.host(&holder.board).ok().and_then(|host| host.names.get(&holder.name).map(|ident| !ident.retired)).unwrap_or(false) {
            return Err(Error::Denied("Only the authenticated local person session may claim this pool.".into()));
        }
        Ok(holder)
    }

    /// Prepare a listing for an already enrolled public key; no private key is read.
    pub fn owner_claim_draft(&mut self, token: &str, public: &str, person: &str, label: &str) -> Result<Value> {
        self.claim_person(token)?;
        let key = self.persons.all().values().find(|key| key.public == public && key.claim.counted() >= super::keys::Level::Computer)
            .ok_or_else(|| Error::Denied("An enrolled owner key is required.".into()))?;
        let g = self.members.gov().ok_or_else(|| Error::Denied("This device has no pool.".into()))?;
        let current = g.state().chain.latest();
        if !current.charter.device_founder.as_ref().is_some_and(|f| f.owner_public.is_empty()) || current.n != 1 || !current.charter.admins.is_empty() || current.charter.first.cert != hex(&self.cert.der) || public == hex(self.key.verifying_key().as_bytes()) {
            return Err(Error::Denied("This device is not awaiting an owner claim.".into()));
        }
        let entry = AdminKey { key: public.into(), alg: Alg::of_public(public).ok_or_else(|| Error::Invalid("Invalid owner key.".into()))?, role: Role::Admin, claim: Some(key.claim), person: person.into(), since: 2, acceptance: String::new(), label: label.into() };
        let bytes = entry.acceptance_message(&g.id, &current.hash);
        Ok(json!({"entry": entry, "acceptance_bytes": hex(&bytes), "pool": g.id, "charter": current.hash}))
    }

    /// Verify the independently signed listing and prepare the act for owner signing.
    pub fn owner_claim_act(&mut self, token: &str, entry: Value) -> Result<Value> {
        let holder = self.claim_person(token)?;
        let entry: AdminKey = serde_json::from_value(entry).map_err(|e| Error::Invalid(e.to_string()))?;
        entry.check()?;
        let expected = self.owner_claim_draft(token, &entry.key, &entry.person, &entry.label)?;
        let mut bare = entry.clone();
        bare.acceptance.clear();
        if serde_json::to_value(&bare)? != expected["entry"] || !entry.accepted(expected["pool"].as_str().unwrap_or(""), expected["charter"].as_str().unwrap_or("")) {
            return Err(Error::Denied("The enrolled owner must accept this pool and charter.".into()));
        }
        self.pool_draft(Some(&format!("{}/{}", holder.board, holder.name)), "owner_enroll", json!({"entry": entry}))
    }

    /// Co-sign an owner-signed claim from a local authenticated person session.
    pub fn owner_claim(&mut self, token: &str, input: &Value) -> Result<Value> {
        let holder = self.claim_person(token)?;
        let mut act: Act = serde_json::from_value(input.clone()).map_err(|e| Error::Invalid(e.to_string()))?;
        act.check_shape()?;
        let g = self.members.gov().ok_or_else(|| Error::Denied("This device has no pool.".into()))?;
        let current = g.state().chain.latest();
        let founder = current.charter.device_founder.as_ref().filter(|f| f.owner_public.is_empty() && current.n == 1 && current.charter.admins.is_empty())
            .ok_or_else(|| Error::Denied("This pool is not awaiting an unanchored owner claim.".into()))?;
        let _ = founder;
        if current.charter.first.cert != hex(&self.cert.der) || act.kind != "owner_enroll" || act.pool != g.id || act.epoch != current.n || act.prev != current.hash {
            return Err(Error::Denied("The claim must name this founding device and current pool charter.".into()));
        }
        if g.acts().iter().any(|(id, a)| a.kind == "owner_enroll" && matches!(g.status(id), super::pool::ActStatus::Pending | super::pool::ActStatus::Effective)) {
            return Err(Error::Denied("An owner claim is already recorded for this pool.".into()));
        }
        let super::body::Body::OwnerEnroll(add) = super::body::parse(&act)? else { return Err(Error::Invalid("Expected an owner enrollment.".into())) };
        let entry = &add.entry;
        let recorded = self.persons.claim_of(&entry.key);
        if entry.role != Role::Admin || entry.since != 2 || recorded.is_none_or(|claim| claim.counted() < current.charter.floors.governance) || entry.claim != recorded || !entry.accepted(&g.id, &current.hash)
            || act.signatures.len() != 1 || act.signatures[0].kind != SigKind::Admin || act.signatures[0].key != entry.key || !act.verifies(&act.signatures[0], None)
            || entry.key == hex(self.key.verifying_key().as_bytes()) {
            return Err(Error::Denied("An enrolled owner must accept and sign this exact pool claim.".into()));
        }
        let fingerprint = self.cert.fingerprint();
        act.add_signature(ActSig { kind: SigKind::Device, key: fingerprint, sig: hex(&self.key.sign(&act.sign_bytes()).to_bytes()) });
        self.record_event("pool_owner_claim", &act.id(), &format!("{}/{}", holder.board, holder.name))?;
        let out = self.pool_submit(&serde_json::to_value(&act)?)?;
        Ok(json!({"act": act, "result": out}))
    }
}
