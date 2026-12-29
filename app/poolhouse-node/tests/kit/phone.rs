//! An admin key held away from the node, for tests: a P-256 key that signs, enrolled on a node as a phone's keystore key is, whose
//! decisions go to the node's own `decide`. Nothing here is a switch in the node: the key and its signatures are all there is.

use std::sync::Mutex;

use poolhouse_node::approvals::challenge;
use poolhouse_node::approvals::decide::{decide, view, Decision};
use poolhouse_node::fsutil::{hex, sha256_hex};
use poolhouse_node::gov::keys::{AdminKey, Alg, Claim, Role};
use poolhouse_node::node::Node;
use ring::rand::SystemRandom;
use ring::signature::{EcdsaKeyPair, KeyPair, ECDSA_P256_SHA256_ASN1_SIGNING};
use serde_json::{json, Value};
use tempfile::TempDir;

pub struct FakePhone {
    signing: EcdsaKeyPair,
    pub public: String,
    pub name: String,
}

impl FakePhone {
    pub fn new(name: &str) -> FakePhone {
        let rng = SystemRandom::new();
        let pkcs8 = EcdsaKeyPair::generate_pkcs8(&ECDSA_P256_SHA256_ASN1_SIGNING, &rng).unwrap();
        let signing = EcdsaKeyPair::from_pkcs8(&ECDSA_P256_SHA256_ASN1_SIGNING, pkcs8.as_ref(), &rng).unwrap();
        let public = hex(signing.public_key().as_ref());
        FakePhone { signing, public, name: name.into() }
    }

    pub fn fingerprint(&self) -> String {
        sha256_hex(key_bytes(&self.public).as_slice())
    }

    /// The signature (hex, DER) of this phone's key over ``bytes``.
    pub fn sign(&self, bytes: &[u8]) -> String {
        hex(self.signing.sign(&SystemRandom::new(), bytes).unwrap().as_ref())
    }

    /// A signature over ``bytes`` in the canonical low-`s` form that a charter's acceptance needs.
    pub fn sign_low(&self, bytes: &[u8]) -> String {
        loop {
            let sig = self.sign(bytes);
            if poolhouse_node::gov::keys::Alg::P256.sig_shape(&sig) {
                return sig;
            }
        }
    }

    /// A signature over ``bytes`` in the high-`s` form, which the curve accepts and a charter does not.
    pub fn sign_high(&self, bytes: &[u8]) -> String {
        loop {
            let sig = self.sign(bytes);
            if !poolhouse_node::gov::keys::Alg::P256.sig_shape(&sig) {
                return sig;
            }
        }
    }

    /// The decision for the request ``view`` (as `get` gives it): the signature over its challenge.
    pub fn decision(&self, view: &Value, decision: &str) -> Value {
        let bytes = challenge::bytes(&view["challenge"], decision, &self.fingerprint());
        json!({"id": view["id"], "decision": decision, "key": self.fingerprint(), "sig": self.sign(&bytes), "text_sha256": sha256_hex(view["text"].as_str().unwrap().as_bytes())})
    }

    /// Its acceptance of being listed under the ``terms`` (`pool`, `prev`, `since`, `person`), in the canonical low-`s` form.
    pub fn accept(&self, terms: &Value) -> String {
        let entry = AdminKey { key: self.public.clone(), alg: Alg::P256, role: Role::Admin, claim: Some(Claim::phone_keystore()), person: terms["person"].as_str().unwrap().into(),
                               since: terms["since"].as_u64().unwrap(), acceptance: String::new(), label: self.name.clone() };
        self.sign_low(&entry.acceptance_message(terms["pool"].as_str().unwrap(), terms["prev"].as_str().unwrap()))
    }

}

fn key_bytes(public: &str) -> Vec<u8> {
    poolhouse_node::fsutil::unhex(public).unwrap()
}

pub fn now() -> u64 {
    super::grants::now_ms()
}

/// A node in a temporary directory, and the keys and sessions of a test.
pub struct Rig {
    pub node: Mutex<Node>,
    pub dir: TempDir,
}

impl Rig {
    pub fn new() -> Rig {
        let dir = super::short_dir();
        let node = super::node(dir.path());
        Rig { node: Mutex::new(node), dir }
    }

    /// A call of the local API.
    pub fn call(&self, method: &str, board: &str, token: &str, params: Value) -> Value {
        super::req(&mut self.node.lock().unwrap(), method, board, token, params)
    }

    /// Hand the node the decision ``body``, in the reply form of the local API. A decision that names no number carries the one the
    /// agent showed, as a person who looked at the agent's screen would choose it; a test of a wrong choice names its own.
    pub fn decide(&self, mut body: Value) -> Value {
        if body.get("pick").is_none() {
            body["pick"] = json!(self.shown(body["id"].as_str().unwrap_or("")));
        }
        let text = |k: &str| body[k].as_str().unwrap_or("").to_string();
        let (id, decision, key, sig, hash, pick) = (text("id"), text("decision"), text("key"), text("sig"), text("text_sha256"), text("pick"));
        let mut node = self.node.lock().unwrap();
        match node.gov_tick().and_then(|_| decide(&mut node, &Decision { id: &id, decision: &decision, key: &key, sig: &sig, text_sha256: &hash, pick: &pick })) {
            Ok(v) => json!({"ok": true, "result": v}),
            Err(e) => json!({"ok": false, "error": {"code": e.code(), "message": e.to_string()}}),
        }
    }

    /// The number the agent showed for the request ``id``, empty when none had to be matched.
    pub fn shown(&self, id: &str) -> String {
        self.node.lock().unwrap().approvals.get(id).map(|a| a.pick_code.clone()).unwrap_or_default()
    }

    pub fn device(&self) -> String {
        self.node.lock().unwrap().cert.fingerprint()
    }

    /// Enrol ``phone``'s key on the node as a key a phone's keystore holds.
    pub fn add(&self, phone: &FakePhone) {
        self.node.lock().unwrap().persons.add_claimed_key(poolhouse_node::grants::person::P256, &phone.public, &phone.name, now(), Claim::phone_keystore()).unwrap();
    }

    /// Register a session; its name and token.
    pub fn session(&self, board: &str, id: &str) -> (String, String) {
        super::session(&mut self.node.lock().unwrap(), board, id)
    }

    /// The request ``id`` as the key that decides it reads it.
    pub fn get(&self, id: &str) -> Value {
        let node = self.node.lock().unwrap();
        view(&node, node.approvals.get(id).expect("a request with that id"))
    }

    /// Ask for ``asks`` as the session ``token`` of ``board``; the reply of the node.
    pub fn ask(&self, board: &str, token: &str, asks: Value, extra: Value) -> Value {
        let mut params = json!({"asks": asks});
        for (k, v) in extra.as_object().cloned().unwrap_or_default() {
            params[k] = v;
        }
        self.call("approval_request", board, token, params)
    }
}

/// One ask for ``action`` on ``resource`` for ten minutes, once.
pub fn ask(action: &str, resource: &str) -> Value {
    json!({"action": action, "resource": resource, "lasts_ms": 600_000, "uses": 1})
}
