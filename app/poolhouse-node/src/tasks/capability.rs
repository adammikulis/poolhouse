//! Capabilities for an agent run using a pool service.

use ed25519_dalek::{Signature, Signer, Verifier, VerifyingKey};
use serde_json::{json, Map, Value};
use crate::error::{Error, Result};
use crate::node::Node;
use crate::fsutil::{hex, unhex};
use super::fold::{fold, WORKING};

const DOMAIN: &[u8] = b"poolhouse/task-run-capability/v1\n";
const CAPABILITY_MS: u64 = 1_200_000;

fn denied() -> Error { Error::Denied("run capability is invalid or no longer active".into()) }
fn field<'a>(value: &'a Value, key: &str) -> Result<&'a str> {
    value.get(key).and_then(Value::as_str).filter(|s| !s.is_empty()).ok_or_else(denied)
}
fn signed(body: &Value) -> Vec<u8> {
    let mut bytes = DOMAIN.to_vec();
    bytes.extend(crate::row::canonical(body).as_bytes());
    bytes
}
fn agent_key(text: &str) -> Result<VerifyingKey> {
    let bytes: [u8; 32] = unhex(text).and_then(|v| v.try_into().ok()).ok_or_else(denied)?;
    let key = VerifyingKey::from_bytes(&bytes).map_err(|_| denied())?;
    if hex(&bytes) != text || key.is_weak() { return Err(denied()); }
    Ok(key)
}

pub fn issue(node: &mut Node, board: &str, token: &str, p: &Map<String, Value>) -> Result<Value> {
    let actor = super::calls::member(node, token, board)?;
    let task = p.get("task").and_then(Value::as_str).unwrap_or("");
    let run = p.get("run").and_then(Value::as_str).unwrap_or("");
    let (t, allocation) = super::calls::working(node, board, &actor, task)?;
    if t.lease.as_ref().is_none_or(|l| l.id != run) { return Err(denied()); }
    let model = p.get("model").and_then(Value::as_str).filter(|m| *m == allocation.model).ok_or_else(denied)?;
    let context = p.get("context").and_then(Value::as_u64).filter(|n| *n <= 16_777_216).ok_or_else(denied)?;
    let agent_public = p.get("agent_public").and_then(Value::as_str).ok_or_else(denied)?;
    agent_key(agent_public)?;
    let requester = node.service_authorize(p.get("requester").and_then(Value::as_str).unwrap_or(""))?;
    let serving = node.service_authorize(p.get("serving").and_then(Value::as_str).unwrap_or(""))?;
    if requester["device"] != node.cert.fingerprint() || !node.shares(board, serving["device"].as_str().unwrap_or("")) { return Err(denied()); }
    let binding = json!({"serving":serving["fingerprint"], "generation":serving["generation"]});
    if t.run_service.is_null() {
        let mut row = Map::new();
        row.insert("op".into(), json!("run_service"));
        row.insert("task".into(), json!(t.id));
        row.insert("lease".into(), json!(run));
        row.insert("serving".into(), serving["fingerprint"].clone());
        row.insert("serving_generation".into(), serving["generation"].clone());
        super::calls::write(node, board, &actor, row)?;
        let b = fold(node, board)?;
        if b.find(&t.id).is_none_or(|task| task.run_service != binding) { return Err(denied()); }
    } else if t.run_service != binding { return Err(denied()); }
    let now = node.now_ms();
    let body = json!({"version":1, "pool":node.members.id, "board":board, "task":t.id, "run":run,
        "agent":actor, "execution_device":node.cert.fingerprint(), "requester":requester["fingerprint"],
        "requester_generation":requester["generation"], "serving_device":serving["device"], "serving":serving["fingerprint"],
        "serving_generation":serving["generation"], "model":model, "context":context, "action":"inference", "agent_public":agent_public,
        "expires":now.saturating_add(CAPABILITY_MS), "nonce":crate::fsutil::random_hex(16)?});
    Ok(json!({"signature":hex(&node.key.sign(&signed(&body)).to_bytes()), "body":body}))
}

pub fn verify(node: &mut Node, cap: &Value) -> Result<Value> {
    let body = cap.get("body").filter(|v| v.is_object()).ok_or_else(denied)?;
    agent_key(field(body, "agent_public")?)?;
    if cap.as_object().is_none_or(|m| m.len() != 2) || body["version"] != 1 || body["pool"] != node.members.id
        || body["expires"].as_u64().is_none_or(|until| until <= node.now_ms() || until > node.now_ms().saturating_add(CAPABILITY_MS)) { return Err(denied()); }
    let device = field(body, "execution_device")?;
    let member = node.members.get(device).filter(|m| node.members.is_active(device) && m.by != "open").ok_or_else(denied)?;
    let der = member.der().ok_or_else(denied)?;
    let public = VerifyingKey::from_bytes(&crate::cert::device_public(&der)?).map_err(|_| denied())?;
    let bytes: [u8;64] = unhex(field(cap, "signature")?).and_then(|v| v.try_into().ok()).ok_or_else(denied)?;
    public.verify(&signed(body), &Signature::from_bytes(&bytes)).map_err(|_| denied())?;
    Ok(body.clone())
}

pub fn peer_check(node: &mut Node, peer: &str, cap: &Value) -> Result<Value> {
    let body = verify(node, cap)?;
    if field(&body, "execution_device")? != node.cert.fingerprint() || field(&body, "serving_device")? != peer { return Err(denied()); }
    let board = field(&body, "board")?;
    if !node.shares(board, peer) { return Err(denied()); }
    let agent = field(&body, "agent")?;
    if node.host(board)?.names.get(agent).is_none_or(|i| i.retired) { return Err(denied()); }
    let b = fold(node, board)?;
    let t = b.find(field(&body, "task")?).cloned().ok_or_else(denied)?;
    let lease = t.lease.as_ref().ok_or_else(denied)?;
    if t.state != WORKING || t.worker != agent || lease.id != field(&body, "run")? || !lease.active || !b.held.contains(&lease.id) { return Err(denied()); }
    if t.run_service != json!({"serving":body["serving"], "generation":body["serving_generation"]}) { return Err(denied()); }
    if t.limit("max_wall_s").and_then(Value::as_u64).is_some_and(|m| b.now.saturating_sub(t.started_at) > m * 1000) { return Err(denied()); }
    let allocation = super::calls::assignment(&b, &t, &lease.assign).cloned().ok_or_else(denied)?;
    super::calls::grant_live(node, board, agent, &allocation)?;
    let requester = node.service_authorize(field(&body, "requester")?)?;
    let serving = node.service_authorize(field(&body, "serving")?)?;
    if requester["device"] != body["execution_device"] || requester["generation"] != body["requester_generation"]
        || serving["device"] != body["serving_device"] || serving["generation"] != body["serving_generation"] { return Err(denied()); }
    Ok(body)
}

impl crate::net::Net {
    pub(crate) fn authorize_run(&self, params: &Map<String, Value>) -> Result<Value> {
        use crate::net::tracked_node;
        use crate::node::update_activity::Source;
        let cap = params.get("capability").ok_or_else(denied)?;
        let requester = params.get("requester").and_then(Value::as_str).ok_or_else(denied)?;
        let (body, device, address) = {
            let mut node = tracked_node(&self.node, Source::Network)?;
            let body = verify(&mut node, cap)?;
            if field(&body, "requester")? != requester || field(&body, "serving_device")? != node.cert.fingerprint() { return Err(denied()); }
            let target = node.service_authorize_local(field(&body, "serving")?)?;
            if target["generation"] != body["serving_generation"] { return Err(denied()); }
            let device = field(&body, "execution_device")?.to_string();
            let address = node.facts.peers.get(&device).and_then(|f| f.addr.as_deref()).and_then(|a| a.parse().ok());
            (body, device, address)
        };
        let source = self.authorize_service(requester)?;
        if source["device"] != body["execution_device"] || source["generation"] != body["requester_generation"] { return Err(denied()); }
        let checked = self.call_member(&device, address, &json!({"op":"task_capability_check", "capability":cap}))?;
        if checked != body { return Err(denied()); }
        let mut node = tracked_node(&self.node, Source::Network)?;
        if verify(&mut node, cap)? != body || node.service_authorize_local(field(&body, "serving")?)?["generation"] != body["serving_generation"] { return Err(denied()); }
        Ok(body)
    }
}
