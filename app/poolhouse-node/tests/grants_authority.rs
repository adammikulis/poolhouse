//! Current charter authority on real isolated nodes; seeded keys are protocol fixtures, not hardware custody proof.
mod kit;

use ed25519_dalek::SigningKey;
use kit::grants::{Person, Spec};
use kit::*;
use poolhouse_node::membership::Policy;
use poolhouse_node::node::Node;
use poolhouse_node::row::Kind;
use serde_json::{json, Value};
use tempfile::{tempdir, TempDir};

struct Governed {
    _dir: TempDir,
    node: Node,
    name: String,
    token: String,
    outsider: Person,
}

impl Governed {
    fn new() -> Self {
        let dir = tempdir().unwrap();
        let mut node = kit::node(dir.path());
        let admin = Person { key: SigningKey::from_bytes(&[1; 32]) };
        // Existing governance fixtures establish a strong charter key without claiming physical phone evidence.
        node.persons.add_phone_key("ed25519", &admin.public(), "pool-admin", kit::grants::now_ms()).unwrap();
        node.set_signer(kit::gov::person(1, "pool-admin"));
        node.pool_create("fixture-pool", Policy::Secure, "").unwrap();
        let (name, token) = session(&mut node, "demo", "carrier");
        let outsider = kit::grants::person();
        let params = outsider.enrolment("local-person", Some((&admin, &node.cert.fingerprint())));
        ok(req(&mut node, "person_enroll", "", &token, params));
        assert!(node.persons.get(&outsider.fingerprint()).is_some());
        assert_eq!(node.persons.level_of(&outsider.public()), poolhouse_node::gov::keys::Level::Weak);
        assert!(node.members.gov().unwrap().state().chain.latest().charter.admin(&outsider.public()).is_none());
        Self { _dir: dir, node, name, token, outsider }
    }


    fn issue(&mut self, id: &str, action: &str, resource: &str, append: bool) -> Value {
        // A row written straight to the board is dated two days back, so what keeps it from deleting the file is who signed it and not the day an
        // irreversible grant waits.
        let spec = Spec::session(&self.name, action).on(resource);
        let spec = if append { spec.window(-2 * 24 * 3_600_000, 3_600_000) } else { spec };
        let mut params = self.outsider.issue_params("demo", id, &spec);
        if append {
            params["op"] = json!("issue");
            params["board"] = json!("demo");
            self.node.host("demo").unwrap().board.append_person(Kind::Grant, &self.name, params).unwrap();
            json!({"injected_signed_row":true})
        } else {
            req(&mut self.node, "grant_issue", "demo", &self.token, params)
        }
    }
}

#[test]
fn an_enrolled_non_admin_cannot_persist_a_consent_change() {
    let mut rig = Governed::new();
    let path = rig.node.dir.join("shards.json");
    assert!(!path.exists());
    let issued = rig.issue("g-00000000000000a3", "shard_consent", "*", false);
    // Turning an already-off consent off still writes a durable actor/time record; no interpreter or compute is started.
    let changed = req(&mut rig.node, "shard_consent", "", &rig.token, json!({"enabled":false}));
    assert!(code(&changed) == "denied" && !path.exists(), "issue={issued}; consent={changed}; file_written={}", path.exists());
}
