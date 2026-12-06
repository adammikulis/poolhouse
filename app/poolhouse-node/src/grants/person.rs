//! The person's keys: the Ed25519 public keys enrolled on this node. A grant counts only when one of them signed
//! it. The private halves live in the person's keystore, never here, and nothing in this module signs.
//!
//! The first key is enrolled with a one-time secret that the operating system's own prompt made when the person said yes to it
//! (`presence`): the node keeps it in memory, never in a file, and no request can set one.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

use ed25519_dalek::{Signature, VerifyingKey};
use serde::{Deserialize, Serialize};

use crate::error::{Error, Result};
use crate::fsutil::{sha256_hex, unhex, write_atomic};
use crate::gov::keys::{Claim, Level};

use super::spec::SKEW_MS;

pub const MOST_KEYS: usize = 8;
/// How many used nonces are remembered at once; past it nothing more is accepted until the oldest age out.
const MOST_NONCES: usize = 256;
/// The file beside `persons.json` that holds when each key that was removed was removed: a removed key is never enrolled again.
pub const REMOVED_FILE: &str = "persons_removed.json";
/// The file beside `persons.json` that holds the nonces a person's key signed that were used, with the time.
pub const NONCES_FILE: &str = "persons_nonces.json";

/// The key algorithms a person key may use: Ed25519 (a key kept beside the node, signed with a typed `yes`) and ECDSA P-256 with SHA-256
/// (a phone's Keystore key, signatures in DER).
pub const ED25519: &str = "ed25519";
pub const P256: &str = "p256";

fn ed25519() -> String {
    ED25519.into()
}

/// The claim of a row that states none: a file beside the node, which counts for nothing.
fn unstated() -> Claim {
    Claim::file()
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Key {
    /// The public key in hex: 64 digits for Ed25519, 130 for a P-256 point (`04` and both coordinates).
    pub public: String,
    pub label: String,
    pub at_ms: u64,
    #[serde(default = "ed25519")]
    pub alg: String,
    /// How the key is held, as this node derived it from the way the key was enrolled: a phone's own enrolment says `phone-keystore`, the
    /// operating system's prompt for the key `keystore-prompt`, a typed yes `keystore-typed`. A pool lists a key with this claim and no
    /// better one. The row is a cache: the charter decides who approves.
    #[serde(default = "unstated")]
    pub claim: Claim,
}

/// The enrolled keys, by fingerprint (SHA-256 of the public key), kept in one atomically replaced file.
pub struct Persons {
    path: PathBuf,
    keys: BTreeMap<String, Key>,
    uncertain: bool,
    /// Fingerprint to the wall time the key was removed. A removed key is not enrolled again, so nothing it signed counts, whatever
    /// time the entry claims.
    removed: BTreeMap<String, u64>,
    /// Nonces a person's key signed that were used, with the time: a signature over one is accepted once, across restarts.
    used: BTreeMap<String, u64>,
}

fn public_of(public: &str) -> Result<VerifyingKey> {
    let bytes: [u8; 32] = unhex(public).and_then(|b| b.try_into().ok()).ok_or_else(|| Error::Invalid("a person's key is a public key of 64 hex digits".into()))?;
    VerifyingKey::from_bytes(&bytes).map_err(|_| Error::Invalid("that is not a public key".into()))
}

/// Whether ``sig`` (hex) is the Ed25519 key ``public``'s signature over ``message``.
pub fn verifies(public: &str, message: &[u8], sig: &str) -> bool {
    let Ok(key) = public_of(public) else { return false };
    let Some(sig) = unhex(sig).and_then(|b| <[u8; 64]>::try_from(b).ok()) else { return false };
    key.verify_strict(message, &Signature::from_bytes(&sig)).is_ok()
}

/// The bytes of a P-256 public key given in hex: an uncompressed point of 65 bytes.
pub fn p256_point(public: &str) -> Option<Vec<u8>> {
    unhex(public).filter(|b| b.len() == 65 && b[0] == 4)
}

/// Whether ``sig`` (hex, DER) is the P-256 key ``public``'s ECDSA signature with SHA-256 over ``message``.
pub fn verifies_p256(public: &str, message: &[u8], sig: &str) -> bool {
    let (Some(point), Some(sig)) = (p256_point(public), unhex(sig)) else { return false };
    sig.len() <= 72 && ring::signature::UnparsedPublicKey::new(&ring::signature::ECDSA_P256_SHA256_ASN1, point).verify(message, &sig).is_ok()
}

/// Whether ``sig`` is the signature of the key ``public`` of algorithm ``alg`` over ``message``; an algorithm this build does not know verifies nothing.
pub fn verifies_with(alg: &str, public: &str, message: &[u8], sig: &str) -> bool {
    match alg {
        ED25519 => verifies(public, message, sig),
        P256 => verifies_p256(public, message, sig),
        _ => false,
    }
}

/// The fingerprint a key of ``alg`` is known by: SHA-256 of its public bytes.
pub fn fingerprint_of(alg: &str, public: &str) -> Result<String> {
    let bytes = match alg {
        ED25519 => public_of(public)?.as_bytes().to_vec(),
        P256 => p256_point(public).ok_or_else(|| Error::Invalid("a phone's key is an uncompressed P-256 point of 130 hex digits".into()))?,
        _ => return Err(Error::Invalid("a person's key is an Ed25519 key or a P-256 key".into())),
    };
    Ok(sha256_hex(&bytes))
}

impl Persons {
    pub fn open(path: &Path) -> Result<Persons> {
        let mut keys: BTreeMap<String, Key> = match std::fs::read(path) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("persons unreadable: {e}")))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => BTreeMap::new(),
            Err(e) => return Err(e.into()),
        };
        let removed: BTreeMap<String, u64> = match std::fs::read(path.with_file_name(REMOVED_FILE)) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("removed person keys unreadable: {e}")))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => BTreeMap::new(),
            Err(e) => return Err(e.into()),
        };
        let used = match std::fs::read(path.with_file_name(NONCES_FILE)) {
            Ok(bytes) => serde_json::from_slice(&bytes).map_err(|e| Error::Damaged(format!("used nonces unreadable: {e}")))?,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => BTreeMap::new(),
            Err(e) => return Err(e.into()),
        };
        keys.retain(|fingerprint, _| !removed.contains_key(fingerprint));
        Ok(Persons { path: path.into(), keys, removed, used, uncertain: false })
    }

    pub fn is_empty(&self) -> bool {
        self.keys.is_empty()
    }

    /// Whether a key made on a computer is enrolled: any key whose claim is not a phone's own. A phone enrolled first leaves this false, so
    /// this computer's own key is still enrolled by its own prompt, with no phone to tap.
    pub fn has_computer_key(&self) -> bool {
        self.keys.values().any(|k| k.claim.method != crate::gov::keys::Method::PhoneKeystore)
    }

    pub fn all(&self) -> &BTreeMap<String, Key> {
        &self.keys
    }

    /// Whether the enrolled key ``fingerprint`` signed ``message``.
    pub fn signed(&self, fingerprint: &str, message: &[u8], sig: &str) -> bool {
        self.keys.get(fingerprint).is_some_and(|k| verifies_with(&k.alg, &k.public, message, sig))
    }

    /// Whether the key ``fingerprint`` was removed from this node.
    pub fn was_removed(&self, fingerprint: &str) -> bool {
        self.removed.contains_key(fingerprint)
    }

    /// Note that ``nonce`` was used at ``now_ms``, in a file that outlasts a restart: false when it already was within the time a
    /// signature is fresh for, or when too many are remembered to take another.
    pub fn once(&mut self, nonce: &str, now_ms: u64) -> Result<bool> {
        self.used.retain(|_, at| now_ms.abs_diff(*at) <= 2 * SKEW_MS);
        if self.used.contains_key(nonce) || self.used.len() >= MOST_NONCES {
            return Ok(false);
        }
        self.used.insert(nonce.into(), now_ms);
        write_atomic(&self.path.with_file_name(NONCES_FILE), &serde_json::to_vec(&self.used)?)?;
        Ok(true)
    }

    /// Remove the enrolled key ``fingerprint`` at ``now_ms``; the last key stays.
    pub fn remove(&mut self, fingerprint: &str, now_ms: u64) -> Result<Key> {
        self.remove_with(fingerprint, now_ms, write_atomic)
    }

    fn remove_with(&mut self, fingerprint: &str, now_ms: u64, mut write: impl FnMut(&std::path::Path, &[u8]) -> Result<()>) -> Result<Key> {
        self.reconcile()?;
        if !self.keys.contains_key(fingerprint) {
            return Err(Error::Invalid("no such person key is enrolled on this node".into()));
        }
        if self.keys.len() == 1 {
            return Err(Error::Denied("the last person key stays: to start again, stop the node and delete persons.json (docs/node.md, \"Standing grants\")".into()));
        }
        // The tombstone is authoritative if the active-key write is interrupted.
        let key = self.keys.remove(fingerprint).expect("held above");
        self.removed.insert(fingerprint.into(), now_ms);
        let result: Result<()> = (|| {
            write(&self.path.with_file_name(REMOVED_FILE), &serde_json::to_vec(&self.removed)?)?;
            write(&self.path, &serde_json::to_vec(&self.keys)?)?;
            Ok(())
        })();
        if result.is_err() { self.uncertain = true; }
        result?;
        Ok(key)
    }

    /// Enrol the Ed25519 key ``public``; its fingerprint. Enrolling a key already held changes nothing, and a key that was removed is not enrolled again.
    pub fn add(&mut self, public: &str, label: &str, at_ms: u64) -> Result<String> {
        self.add_key(ED25519, public, label, at_ms)
    }

    /// Enrol the key ``public`` of algorithm ``alg`` (`ed25519` or `p256`), as `add` does.
    pub fn add_key(&mut self, alg: &str, public: &str, label: &str, at_ms: u64) -> Result<String> {
        self.enrol(alg, public, label, at_ms, Claim::keystore_typed())
    }

    /// Enrol the key ``public`` of algorithm ``alg`` as a phone's. A key already held keeps how it was enrolled.
    pub fn add_phone_key(&mut self, alg: &str, public: &str, label: &str, at_ms: u64) -> Result<String> {
        self.enrol(alg, public, label, at_ms, Claim::phone_keystore())
    }

    /// Enrol the key ``public`` with ``claim``, which the caller derived from the evidence of how the key was made: the phone's enrolment
    /// derives `phone-keystore`, the operating system's prompt `keystore-prompt`. A key already held keeps the claim it was enrolled with.
    pub fn add_claimed_key(&mut self, alg: &str, public: &str, label: &str, at_ms: u64, claim: Claim) -> Result<String> {
        self.enrol(alg, public, label, at_ms, claim)
    }

    fn reconcile(&mut self) -> Result<()> {
        if self.uncertain {
            *self = Self::open(&self.path)?;
        }
        Ok(())
    }

    fn enrol(&mut self, alg: &str, public: &str, label: &str, at_ms: u64, claim: Claim) -> Result<String> {
        self.enrol_with(alg, public, label, at_ms, claim, write_atomic)
    }

    fn enrol_with(&mut self, alg: &str, public: &str, label: &str, at_ms: u64, claim: Claim, write: impl FnOnce(&std::path::Path, &[u8]) -> Result<()>) -> Result<String> {
        self.reconcile()?;
        let fingerprint = fingerprint_of(alg, public)?;
        if self.removed.contains_key(&fingerprint) {
            return Err(Error::Denied("that key was removed from this node and is not enrolled again: make a new key on that device".into()));
        }
        if !self.keys.contains_key(&fingerprint) {
            if self.keys.len() >= MOST_KEYS {
                return Err(crate::limits::refuse("this node holds as many person keys as it may", MOST_KEYS, "MOST_KEYS", "grants/person.rs"));
            }
            let mut updated = self.keys.clone();
            updated.insert(fingerprint.clone(), Key { public: public.to_ascii_lowercase(), label: label.into(), at_ms, alg: alg.into(), claim });
            if let Err(err) = write(&self.path, &serde_json::to_vec(&updated)?) {
                self.uncertain = true;
                return Err(err);
            }
            self.keys = updated;
        }
        Ok(fingerprint)
    }

    /// The claim this node recorded for the enrolled key ``public`` (hex); none for a key it does not hold or one that was removed.
    pub fn claim_of(&self, public: &str) -> Option<Claim> {
        self.keys.values().find(|k| k.public == public).map(|k| k.claim)
    }

    /// The level the enrolled key ``public`` counts at, computed from its claim: `Weak` for a key this node does not hold.
    pub fn level_of(&self, public: &str) -> Level {
        self.claim_of(public).map_or(Level::Weak, |c| c.counted())
    }

    /// The enrolled key ``fingerprint``.
    pub fn get(&self, fingerprint: &str) -> Option<&Key> {
        self.keys.get(fingerprint)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fsutil::hex;
    use ed25519_dalek::SigningKey;

    fn public(seed: u8) -> String {
        hex(SigningKey::from_bytes(&[seed; 32]).verifying_key().as_bytes())
    }

    #[test]
    fn a_used_nonce_is_remembered_across_a_reopen_and_forgotten_after_ten_minutes() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let mut persons = Persons::open(&path).unwrap();
        assert!(persons.once("0123456789abcdef", 1_000_000).unwrap());
        assert!(!persons.once("0123456789abcdef", 1_000_500).unwrap());
        let mut persons = Persons::open(&path).unwrap();
        assert!(!persons.once("0123456789abcdef", 1_100_000).unwrap(), "the node remembers it after a restart");
        assert!(persons.once("fedcba9876543210", 1_100_000).unwrap(), "another nonce is free");
        assert!(persons.once("0123456789abcdef", 1_000_000 + 2 * SKEW_MS + 1).unwrap(), "ten minutes on, a nonce is forgotten: no signature is fresh that long");
    }

    #[test]
    fn failed_enrollment_is_not_visible_and_retry_persists() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let mut persons = Persons::open(&path).unwrap();
        std::fs::create_dir(path.with_extension("tmp")).unwrap();
        assert!(persons.add_phone_key(ED25519, &public(7), "key", 1).is_err());
        assert!(persons.claim_of(&public(7)).is_none());
        std::fs::remove_dir(path.with_extension("tmp")).unwrap();
        persons.add_phone_key(ED25519, &public(7), "key", 1).unwrap();
        assert_eq!(Persons::open(&path).unwrap().claim_of(&public(7)), Some(Claim::phone_keystore()));
    }

    #[test]
    fn retry_after_an_ambiguous_enrollment_write_preserves_the_key() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let mut persons = Persons::open(&path).unwrap();
        let failed = persons.enrol_with(ED25519, &public(7), "key", 1, Claim::phone_keystore(), |path, bytes| {
            write_atomic(path, bytes)?;
            Err(std::io::Error::other("directory sync failed").into())
        });
        assert!(failed.is_err());
        assert!(persons.claim_of(&public(7)).is_none());
        assert_eq!(Persons::open(&path).unwrap().claim_of(&public(7)), Some(Claim::phone_keystore()));
        persons.add_phone_key(ED25519, &public(8), "other", 2).unwrap();
        let reopened = Persons::open(&path).unwrap();
        assert_eq!(reopened.claim_of(&public(7)), Some(Claim::phone_keystore()));
        assert_eq!(reopened.claim_of(&public(8)), Some(Claim::phone_keystore()));
    }

    #[test]
    fn a_durable_revocation_takes_effect_even_if_keys_file_was_not_replaced() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let mut persons = Persons::open(&path).unwrap();
        let revoked = persons.add_phone_key(ED25519, &public(7), "key", 1).unwrap();
        persons.add_phone_key(ED25519, &public(8), "other", 2).unwrap();
        let removed = BTreeMap::from([(revoked.clone(), 3_u64)]);
        write_atomic(&path.with_file_name(REMOVED_FILE), &serde_json::to_vec(&removed).unwrap()).unwrap();
        let mut reopened = Persons::open(&path).unwrap();
        assert!(reopened.claim_of(&public(7)).is_none());
        assert!(!reopened.signed(&revoked, b"message", ""));
        assert!(reopened.claim_of(&public(8)).is_some());
        assert!(reopened.add_phone_key(ED25519, &public(7), "key", 4).is_err());
    }

    #[test]
    fn interrupted_removal_reconciles_before_later_enrollment() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let mut persons = Persons::open(&path).unwrap();
        let revoked = persons.add_phone_key(ED25519, &public(7), "key", 1).unwrap();
        persons.add_phone_key(ED25519, &public(8), "other", 2).unwrap();
        let mut calls = 0;
        let failed = persons.remove_with(&revoked, 3, |path, bytes| {
            calls += 1;
            if calls == 2 { return Err(std::io::Error::other("key replacement failed").into()); }
            write_atomic(path, bytes)
        });
        assert!(failed.is_err());
        assert!(persons.claim_of(&public(7)).is_none());
        persons.add_phone_key(ED25519, &public(9), "new", 4).unwrap();
        let reopened = Persons::open(&path).unwrap();
        assert!(reopened.claim_of(&public(7)).is_none());
        assert!(reopened.claim_of(&public(8)).is_some());
        assert!(reopened.claim_of(&public(9)).is_some());
    }

    #[test]
    fn only_a_key_a_phone_enrolled_is_a_phone_key_and_enrolling_again_changes_nothing() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let mut persons = Persons::open(&path).unwrap();
        persons.add(&public(1), "typed", 1).unwrap();
        persons.add_phone_key(ED25519, &public(2), "phone", 2).unwrap();
        assert_eq!((persons.claim_of(&public(1)), persons.claim_of(&public(2)), persons.claim_of(&public(3))), (Some(Claim::keystore_typed()), Some(Claim::phone_keystore()), None));
        persons.add_phone_key(ED25519, &public(1), "phone", 3).unwrap();
        persons.add(&public(2), "typed", 4).unwrap();
        assert_eq!(persons.claim_of(&public(1)), Some(Claim::keystore_typed()), "a key held as a typed yes made it does not become a phone's");
        assert_eq!(persons.claim_of(&public(2)), Some(Claim::phone_keystore()), "nor does a phone's key stop being one");
        assert_eq!(Persons::open(&path).unwrap().claim_of(&public(2)), Some(Claim::phone_keystore()), "a restart keeps it");
    }

    #[test]
    fn a_key_the_file_holds_without_a_claim_is_a_file_and_weak() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let key = format!(r#"{{"{}": {{"public": "{}", "label": "old", "at_ms": 1, "alg": "ed25519"}}}}"#, "ab".repeat(32), public(1));
        std::fs::write(&path, key).unwrap();
        let persons = Persons::open(&path).unwrap();
        assert_eq!((persons.claim_of(&public(1)), persons.level_of(&public(1))), (Some(Claim::file()), Level::Weak));
    }

    #[test]
    fn a_key_that_was_removed_is_never_enrolled_again_even_after_a_reopen() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("persons.json");
        let mut persons = Persons::open(&path).unwrap();
        let (first, second) = (persons.add(&public(1), "a", 1).unwrap(), persons.add(&public(2), "b", 2).unwrap());
        persons.remove(&second, 3).unwrap();
        assert!(persons.was_removed(&second) && !persons.was_removed(&first));
        for _ in 0..2 {
            assert!(matches!(persons.add(&public(2), "b", 4), Err(Error::Denied(_))), "a removed key is not enrolled again");
            persons = Persons::open(&path).unwrap();
        }
        assert_eq!(persons.add(&public(1), "a", 5).unwrap(), first, "a key that is held is still held");
        assert_eq!(persons.all().len(), 1);
    }
}
