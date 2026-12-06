//! An act: one signed change to a pool.
//!
//! `{v, pool, epoch, kind, body, at_ms, not_after, nonce, prev, signatures}`, signed over `poolhouse/pool-act/v2`, a line break and the
//! canonical JSON of everything but the signatures. The id of an act is the hash of those same bytes, so every co-signer of one
//! act signs the same bytes and the signature sets of two copies of it merge. `prev` is the hash of the charter the signer
//! knew; `epoch` is that charter's epoch. The signatures are good until `not_after`: a pool takes a new act, or a new signature on
//! one, from the person's signer only before it, so an act signed and never used cannot be used later.

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::cert::{device_public, valid_fingerprint};
use crate::error::{Error, Result};
use crate::fsutil::{hex, random_hex, sha256_hex, unhex};
use crate::grants::person::verifies;
use crate::row::canonical;

use super::keys::Alg;
use super::{MAX_ACT_BYTES, MAX_SIGNATURES};

const DOMAIN: &str = "poolhouse/pool-act/v2\n";
/// The version of the act this build reads and writes.
pub const VERSION: u32 = 2;
/// How long the signatures of an act a person's key signs are good for: an hour, or a week for an act that needs several people.
pub const WINDOW_MS: u64 = 3_600_000;
pub const LONG_WINDOW_MS: u64 = 7 * 24 * WINDOW_MS;

/// Every kind of act this build knows.
pub const KINDS: [&str; 17] = [
    "found", "owner_enroll", "admit", "remove", "leave", "admin_add", "admin_remove", "veto", "cancel", "set_threshold", "set_holds", "set_mode", "set_floors", "recovery_replace", "delegate",
    "delegate_end", "window",
];
/// The kinds that change the admin set, a threshold, a hold, a floor or the mode: they form one chain, an epoch each.
pub const CHAIN: [&str; 8] = ["owner_enroll", "admin_add", "admin_remove", "set_threshold", "set_holds", "set_mode", "set_floors", "recovery_replace"];

/// Who signed: an admin key (by its public key) or a device (by the fingerprint of its certificate).
#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
#[serde(rename_all = "lowercase")]
pub enum SigKind {
    Admin,
    Device,
}

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
#[serde(deny_unknown_fields)]
pub struct ActSig {
    pub kind: SigKind,
    pub key: String,
    pub sig: String,
}

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Act {
    pub v: u32,
    pub pool: String,
    pub epoch: u64,
    pub kind: String,
    pub body: Value,
    pub at_ms: u64,
    /// The wall time (ms) after which a pool takes no new signature on this act from a person's signer.
    pub not_after: u64,
    pub nonce: String,
    pub prev: String,
    pub signatures: Vec<ActSig>,
}

fn bad<T>(why: &str) -> Result<T> {
    Err(Error::Invalid(why.into()))
}

fn is_hex(text: &str, len: usize) -> bool {
    text.len() == len && text.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

/// Whether ``id`` is the id of an act: 64 hex digits.
pub fn valid_id(id: &str) -> bool {
    is_hex(id, 64)
}

impl Act {
    /// An act with no signature yet, made at ``at_ms`` for the charter ``prev`` of epoch ``epoch``.
    pub fn new(pool: &str, epoch: u64, kind: &str, body: Value, at_ms: u64, prev: &str) -> Result<Act> {
        Ok(Act { v: VERSION, pool: pool.into(), epoch, kind: kind.into(), body, at_ms, not_after: at_ms.saturating_add(WINDOW_MS), nonce: random_hex(16)?, prev: prev.into(), signatures: Vec::new() })
    }

    /// The act without its signatures, as the JSON that is signed.
    pub fn unsigned(&self) -> Value {
        let mut doc = serde_json::to_value(self).unwrap_or(Value::Null);
        if let Value::Object(map) = &mut doc {
            map.remove("signatures");
        }
        doc
    }

    /// The id of the act, which every signature set of it shares.
    pub fn id(&self) -> String {
        sha256_hex(canonical(&self.unsigned()).as_bytes())
    }

    /// The bytes each signer signs.
    pub fn sign_bytes(&self) -> Vec<u8> {
        format!("{DOMAIN}{}", canonical(&self.unsigned())).into_bytes()
    }

    pub fn is_chain(&self) -> bool {
        CHAIN.contains(&self.kind.as_str())
    }

    /// The shape of the act: version, kind, sizes and the form of every field. Whether it is authorised is for the fold.
    pub fn check_shape(&self) -> Result<()> {
        if self.v != VERSION {
            return bad("that act is of another version of Poolhouse");
        }
        if !KINDS.contains(&self.kind.as_str()) {
            return bad("this build does not know that kind of act");
        }
        if self.not_after.checked_sub(self.at_ms).is_none_or(|window| window == 0 || window > LONG_WINDOW_MS) {
            return bad("an act's signatures are good for a time after it is written, at most a week");
        }
        if !is_hex(&self.pool, 32) || !is_hex(&self.nonce, 32) || !(self.prev.is_empty() || valid_id(&self.prev)) || self.epoch == 0 || self.at_ms == 0 {
            return bad("an act names its pool, epoch, time, nonce and the charter it follows");
        }
        if self.signatures.len() > MAX_SIGNATURES || serde_json::to_vec(self).map_or(usize::MAX, |b| b.len()) > MAX_ACT_BYTES {
            return bad("an act is at most 16 KiB with at most eight signatures");
        }
        let mut signers = std::collections::BTreeSet::new();
        for s in &self.signatures {
            if !signers.insert((s.kind, s.key.as_str())) {
                return bad("an act is signed once by each signer");
            }
            let fits = match s.kind {
                SigKind::Admin => Alg::of_public(&s.key).is_some_and(|alg| alg.sig_shape(&s.sig)),
                SigKind::Device => valid_fingerprint(&s.key) && s.sig.len() == 128 && unhex(&s.sig).is_some(),
            };
            if !fits {
                return bad("a signature names its key and is 64 bytes, or a canonical signature of a P-256 key");
            }
        }
        Ok(())
    }

    /// Whether ``sig`` is a signature of these bytes: an admin by the key it names, a device by the certificate ``der`` it names.
    pub fn verifies(&self, sig: &ActSig, der: Option<&[u8]>) -> bool {
        match (sig.kind, der) {
            (SigKind::Admin, _) => Alg::of_public(&sig.key).is_some_and(|alg| alg.verifies(&sig.key, &self.sign_bytes(), &sig.sig)),
            (SigKind::Device, Some(der)) => match device_public(der) {
                Ok(p) if crate::cert::cert_fingerprint(der) == sig.key => verifies(&hex(&p), &self.sign_bytes(), &sig.sig),
                _ => false,
            },
            (SigKind::Device, None) => false,
        }
    }

    /// Add ``sig`` if this act has no signature by that key yet; whether it was added.
    pub fn add_signature(&mut self, sig: ActSig) -> bool {
        if self.signatures.iter().any(|s| s.kind == sig.kind && s.key == sig.key) || self.signatures.len() >= MAX_SIGNATURES {
            return false;
        }
        self.signatures.push(sig);
        self.signatures.sort();
        true
    }

    /// The public keys of the admin signatures.
    pub fn admin_keys(&self) -> Vec<&str> {
        self.signatures.iter().filter(|s| s.kind == SigKind::Admin).map(|s| s.key.as_str()).collect()
    }

    /// The fingerprints of the device signatures.
    pub fn device_keys(&self) -> Vec<&str> {
        self.signatures.iter().filter(|s| s.kind == SigKind::Device).map(|s| s.key.as_str()).collect()
    }
}
