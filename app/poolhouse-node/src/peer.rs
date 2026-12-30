//! The peer protocol over a TLS 1.3 connection: length-prefixed JSON requests, one reply each,
//! any number on one connection.
//!
//! Who is asking is the certificate shown in the handshake and nothing in the request. Every
//! request is checked against the pool record when it arrives, not when the connection was made,
//! so a device put out is refused at its next request on a connection it already holds.
//!
//! | op | who | what |
//! |---|---|---|
//! | `hello` | anyone not revoked | pool id, join policy, fingerprints, build and wire version, how the device is attached to the network (`network`); to a member, the boards shared with it |
//! | `join_open` | anyone, under policy `open`; a member gets the record again | enrol the caller; reply with the pool record |
//! | `join_exchange`, `join_confirm` | anyone, while a join code is open | SPAKE2 (`join_code`) |
//! | `members` | members | swap the builds members report; no row and no policy in it is read |
//! | `acts` | members | swap the signed acts of a governed pool, in pages (`gov::wire`) |
//! | `boards`, `vector`, `pull`, `push` | members, for the boards this device shares with the caller (`sharing`) | board sync (`netsync`) |
//! | `shard_caps`, `shard_put`, `shard_start`, `shard_status`, `shard_cancel` | members | test shards (`shard`) |

use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::net::{IpAddr, SocketAddr, TcpStream};
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use crate::board::Tip;
use crate::cert::{board_fingerprint, cert_fingerprint, Identity};
use crate::error::{Error, Result};
use crate::gate::Permit;
use crate::membership::{Policy, Standing};
use crate::net::Net;
use crate::node::Node;
use crate::row::{valid_origin, valid_name, Row};
use crate::sync::{rows_since, seqs, take_from, Report};
use crate::tls::{self, Secured};
use crate::wire::{read_frame_max, write_frame_max, MAX_PEER_FRAME};

pub const IO_TIMEOUT: Duration = Duration::from_secs(30);
/// The longest one request to a peer and its reply may take together: one that sends a byte every few seconds is cut off all the same.
pub const CALL_FOR: Duration = Duration::from_secs(60);
/// How long the connection of a device the pool does not list lasts: it says `hello` or joins and goes, and gets for all of it
/// what one read of a member's gets.
pub const STRANGER_FOR: Duration = IO_TIMEOUT;

fn text<'a>(req: &'a Value, key: &str) -> Result<&'a str> {
    req.get(key).and_then(Value::as_str).ok_or_else(|| Error::Invalid(format!("{key} is text")))
}

fn vector_of(req: &Value, key: &str) -> Result<BTreeMap<String, Tip>> {
    serde_json::from_value(req.get(key).cloned().unwrap_or(json!({}))).map_err(|_| Error::Invalid(format!("{key} maps origins to tips")))
}

fn reply_of(result: Result<Value>) -> Value {
    match result {
        Ok(v) => json!({"ok": true, "result": v}),
        Err(e) => json!({"ok": false, "error": {"code": e.code(), "message": e.to_string()}}),
    }
}

fn hello(node: &Node, fp: &str, standing: Standing) -> Value {
    let boards = node.boards_shared_with(fp);
    let mut out = json!({"pool": node.members.id, "policy": node.members.policy.name(), "fingerprint": node.cert.fingerprint(), "project": node.members.project,
           "board_fingerprint": crate::device::fingerprint(&node.key), "member": standing == Standing::Active, "boards": boards, "network": node.network});
    out.as_object_mut().expect("an object").extend(node.build.json().as_object().cloned().unwrap_or_default());
    out
}

/// The hello a device sends: its own build, so the peer learns it too.
pub fn hello_request(node: &Node) -> Value {
    let mut out = json!({"op": "hello", "network": node.network});
    out.as_object_mut().expect("an object").extend(node.build.json().as_object().cloned().unwrap_or_default());
    out
}

/// The most bytes of acts a joining device is handed with its admit; the rest it takes in its first exchange.
const JOIN_BYTES: usize = 256 * 1024;

/// What a device that has just joined (``joiner``, by its certificate's fingerprint) is handed: the pool's founding act and the acts
/// that stand; an error when this device is in no pool, or the pool's history is too long to hand over in one message.
pub fn record_json(node: &Node, joiner: &str) -> Result<Value> {
    let g = node.members.gov().ok_or_else(|| Error::Denied("this device is not in a pool yet".into()))?;
    let p = g.join_payload(JOIN_BYTES, joiner)?;
    Ok(json!({"pool": g.id, "found": p.found, "settled": p.settled, "admission_signers": p.admission_signers, "acts": p.acts}))
}

/// How many devices one address, and the whole pool, may ask to join without a code in ten minutes. The member that admits them signs
/// by its own key and asks no person, so a flood of them takes nothing from the person's own approvals; these limits keep it from taking
/// the pool's admits either.
const OPEN_JOINS_PER_SOURCE: usize = 5;
const OPEN_JOINS_PER_POOL: usize = 10;
const OPEN_JOIN_WINDOW: std::time::Duration = std::time::Duration::from_secs(600);

/// What is done just before the device on a connection that holds ``place`` is admitted: the connection keeps its place from here
/// on, so that no later one ends it between the admit and the reply. One that was hung up already admits nobody, so a code is left
/// to use and the device asks again. A connection this device dialed holds no place.
pub(crate) fn hold(place: Option<&Permit>) -> Result<()> {
    if place.is_some_and(|p| !p.keep()) {
        return Err(Error::Denied("this connection gave up its place to a later one: ask again".into()));
    }
    Ok(())
}

fn open_join_allowed(node: &mut Node, ip: IpAddr, place: Option<&Permit>) -> Result<()> {
    let source = format!("open-join {ip}");
    if !node.rates.permits(&source, OPEN_JOINS_PER_SOURCE, OPEN_JOIN_WINDOW) || !node.rates.permits("open-join", OPEN_JOINS_PER_POOL, OPEN_JOIN_WINDOW) {
        return Err(crate::limits::floor("this pool is taking open joins as fast as it may: try again in a few minutes"));
    }
    // Only an ask that may be admitted keeps its connection, and one whose connection is gone is not counted.
    hold(place)?;
    node.rates.record(&source, OPEN_JOIN_WINDOW);
    node.rates.record("open-join", OPEN_JOIN_WINDOW);
    Ok(())
}

/// A device that asks to join under `open`: it is enrolled and handed the pool's record. A device that is a member already is handed
/// the record again and nothing else changes.
fn join_open(net: &Net, node: &mut Node, der: &[u8], req: &Value, ip: IpAddr, standing: Standing, place: Option<&Permit>) -> Result<Value> {
    if standing == Standing::Active {
        return record_json(node, &cert_fingerprint(der));
    }
    if node.members.policy != Policy::Open {
        return Err(Error::Denied("this pool takes a device only through a join code".into()));
    }
    if !net.on_my_network(ip) {
        return Err(Error::Denied("this pool takes a device without a code only from its own network".into()));
    }
    let name = req.get("name").and_then(Value::as_str).unwrap_or("");
    open_join_allowed(node, ip, place)?;
    record_json(node, "")?;
    node.enrol_device(der, name, "open", false, false)?;
    record_json(node, &cert_fingerprint(der))
}

/// The builds members report. The rows and the policy a member sends here are not read: who is in the pool and how it is joined are
/// changed by this device's own API and by the joins it takes part in, and by nothing a member says.
fn members(node: &mut Node, fp: &str, req: &Value) -> Result<Value> {
    if req.get("pool").and_then(Value::as_str) != Some(node.members.id.as_str()) {
        return Err(Error::Denied("this is not the same pool".into()));
    }
    if let Some(builds) = req.get("builds") {
        node.take_builds(fp, builds);
    }
    node.take_service_binding(fp, req.get("service").unwrap_or(&Value::Null))?;
    Ok(json!({"pool": node.members.id, "builds": node.builds_known(), "service": node.own_service_binding()}))
}

/// The board a request names, for the member ``fp`` that asks: one this device does not share with it answers as one it does not hold.
fn hosted<'a>(node: &'a mut Node, req: &Value, fp: &str, bfp: &str) -> Result<&'a mut crate::node::Hosted> {
    let (id, origin) = (text(req, "board")?, text(req, "origin")?);
    if !valid_name(id) || !valid_origin(origin) {
        return Err(Error::Invalid("a board and an origin are named".into()));
    }
    let shared = node.shares(id, fp);
    let h = node.boards.get_mut(id).filter(|_| shared).ok_or_else(|| Error::Denied("this device does not hold that board".into()))?;
    if !h.board.peer_agrees(bfp, origin) {
        return Err(Error::Denied(crate::sync::DIFFERENT_LOG.into()));
    }
    Ok(h)
}

fn pull(node: &mut Node, fp: &str, bfp: &str, req: &Value) -> Result<Value> {
    let vector = vector_of(req, "vector")?;
    let h = hosted(node, req, fp, bfp)?;
    h.board.acknowledge(bfp, &vector)?;
    h.board.seal()?;
    let logs = rows_since(&h.board, &seqs(&vector));
    if logs.values().any(|rows| !rows.is_empty()) && !h.board.has_peer(bfp) {
        h.board.bind_peer(bfp, text(req, "origin")?)?;
    }
    Ok(json!({"origin": h.board.origin(), "trusted_vector": h.board.trusted_vector(), "logs": logs}))
}

fn vector(node: &mut Node, fp: &str, bfp: &str, req: &Value) -> Result<Value> {
    let h = hosted(node, req, fp, bfp)?;
    Ok(json!({"origin": h.board.origin(), "vector": h.board.vector()}))
}

fn push(node: &mut Node, fp: &str, bfp: &str, req: &Value) -> Result<Value> {
    let logs: BTreeMap<String, Vec<Row>> = serde_json::from_value(req.get("logs").cloned().unwrap_or(json!({}))).map_err(|_| Error::Invalid("logs map origins to rows".into()))?;
    let trusted = vector_of(req, "trusted_vector")?;
    if node.members.is_guest(fp) {
        if node.rates.permits(&format!("guest-push {fp}"), 1, Duration::from_secs(60)) {
            node.rates.record(&format!("guest-push {fp}"), Duration::from_secs(60));
            node.record_event("guest_refused", fp, &format!("push to the board {}", text(req, "board")?.chars().take(64).collect::<String>()))?;
        }
        return Err(Error::Denied("a guest reads the boards it is given and posts nothing".into()));
    }
    let h = hosted(node, req, fp, bfp)?;
    let mut report = Report::default();
    let stored = take_from(&mut h.board, &logs, bfp, text(req, "origin")?, &mut report)?;
    h.board.acknowledge(bfp, &trusted)?;
    Ok(json!({"stored": stored, "refused": report.refused}))
}

/// Answer one request from the device with certificate ``der``, on a connection that holds ``place`` when this device accepted it.
/// The pool record is read here, under the node's lock, so the check and the work see the same record.
fn dispatch(net: &Net, node: &mut Node, der: &[u8], ip: IpAddr, req: &Value, place: Option<&Permit>) -> Result<Value> {
    let _activity = if matches!(req["op"].as_str(), Some("join_open" | "join_exchange" | "shard_put" | "shard_start")) {
        net.activity.new_effect(crate::node::update_activity::Source::Peer)
    } else { net.activity.maintenance(crate::node::update_activity::Source::Peer) }.map_err(crate::net::activity_error)?;
    let fp = cert_fingerprint(der);
    let result = answer(net, node, der, ip, req, place)?;
    // A device that has just joined says which port it listens on; its address is where it called from.
    if matches!(req["op"].as_str(), Some("join_open" | "join_confirm")) {
        if let Some(port) = req["port"].as_u64().and_then(|p| u16::try_from(p).ok()).filter(|p| *p > 0) {
            node.facts.set_addr(&fp, &SocketAddr::new(ip, port).to_string())?;
        }
    }
    Ok(result)
}

fn answer(net: &Net, node: &mut Node, der: &[u8], ip: IpAddr, req: &Value, place: Option<&Permit>) -> Result<Value> {
    let fp = cert_fingerprint(der);
    node.gov_tick()?;
    let standing = node.members.standing(&fp);
    if standing == Standing::Revoked {
        return Err(Error::Denied("this device was put out of the pool".into()));
    }
    let bfp = board_fingerprint(der)?;
    let op = text(req, "op")?;
    match (op, standing) {
        ("hello", _) => {
            node.observe_build(&fp, req);
            let mut out = hello(node, &fp, standing);
            if standing == Standing::Active {
                net.overlay_learn(node, &fp, req);
                if !node.members.is_guest(&fp) {
                    out["tails"] = net.overlay_known(node);
                    out["tail"] = json!(net.overlay_own());
                }
            }
            Ok(out)
        }
        ("join_open", _) => join_open(net, node, der, req, ip, standing, place),
        // a device whose admit was signed before it dialed (`add_device` with `presigned`) is a member already, and proves it holds the
        // code like any other: it is handed the record again and nothing else changes
        ("join_exchange" | "join_confirm", _) => net.join_code_step(node, der, op, req, place),
        (_, Standing::Unknown) => Err(Error::Denied("this device is not a member of the pool".into())),
        ("tail_key", _) => Ok(net.overlay_key(node, &fp)),
        ("members", _) => members(node, &fp, req),
        ("service_binding", _) => crate::services::peer_binding(node, req),
        ("acts", _) => crate::gov::wire::serve(node, req),
        ("boards", _) => Ok(json!({"boards": boards(node, &fp, req)})),
        ("vector", _) => vector(node, &fp, &bfp, req),
        ("pull" | "push", _) => {
            let done = if op == "pull" { pull(node, &fp, &bfp, req) } else { push(node, &fp, &bfp, req) }?;
            node.facts.peer(&fp).boards.insert(text(req, "board")?.to_string(), crate::poolops::wall_ms());
            Ok(done)
        }
        (op, _) if crate::shard::OPS.contains(&op) => {
            if matches!(op, "shard_put" | "shard_start") {
                node.work_gate()?;
            }
            net.shards.handle(node, &fp, op, req)
        }
        _ => Err(Error::Invalid("unknown op".into())),
    }
}

/// The boards this device gives ``fp``. The request names those the peer gives this one, so what the two have in common is known here too, before
/// any row moves: a board either side stopped giving is forgotten at once, and having none in common is remembered as such.
fn boards(node: &mut Node, fp: &str, req: &Value) -> Vec<String> {
    let given = node.boards_shared_with(fp);
    if let Some(theirs) = req.get("mine").and_then(Value::as_array) {
        let common: Vec<&str> = given.iter().map(String::as_str).filter(|board| theirs.iter().any(|t| t.as_str() == Some(board))).collect();
        let facts = node.facts.peer(fp);
        facts.boards.retain(|board, _| common.contains(&board.as_str()));
        facts.none_in_common_ms = if common.is_empty() { crate::poolops::wall_ms() } else { 0 };
    }
    given
}

/// How a served connection ended.
pub enum Ended {
    Closed,
    /// The peer asked to be reached over this connection (`attach`): it cannot be dialed, so the requests now go the other way.
    Attached,
}

/// Serve one accepted connection, which holds ``place`` on the listener, until the peer closes it or is refused; a member that sends
/// `attach` hands the connection over to `Net::register_reverse`, which uses it to send that member requests. A member's address
/// is vouched for, its connection keeps its place and each of its reads may take `IO_TIMEOUT`; the whole connection of any other
/// device has `STRANGER_FOR`, and keeps its place only from when its device is about to be admitted on it (`hold`).
pub fn serve(net: &Net, tcp: Arc<TcpStream>, place: Permit, ip: IpAddr) -> Result<()> {
    let handshake=net.activity.maintenance(crate::node::update_activity::Source::Peer).map_err(crate::net::activity_error)?;
    let mut s = match tls::accept(net.server_config.clone(), tcp) {
        Ok(s) => s,
        Err(unfinished) => {
            drop(handshake); // A refused connection being drained is neither a handshake nor work.
            if let Some(tcp) = unfinished.alerted {
                if let Some(_lingering) = net.lingering.enter(ip) {
                    tls::close_after_alert(tcp);
                }
            }
            return Err(unfinished.why);
        }
    };
    let der = s.peer.clone();
    let fp = cert_fingerprint(&der);
    if net.vouch_member(&fp, ip) {
        place.keep();
        s.stream.sock.disarm(IO_TIMEOUT)?;
    } else {
        s.stream.sock.arm(STRANGER_FOR);
    }
    net.session_opened(&fp);
    drop(handshake); // A waiting connection is not an in-flight handshake or storage writer.
    let result = serve_requests(net, &mut s, &der, ip, true, Some(&place));
    // A channel has no deadline, also when the device became a member while this connection was a stranger's.
    if matches!(result, Ok(Ended::Attached)) && s.stream.sock.disarm(IO_TIMEOUT).is_ok() {
        place.keep();
        net.register_reverse(PeerClient::accepted(s, place)?);
        return Ok(());
    }
    net.session_closed(&fp);
    result.map(|_| ())
}

/// Answer requests on ``s`` from the device with certificate ``der`` until it closes. ``allow_attach`` is false on a connection this
/// device dialed: only the device that was dialed may be asked to hand the connection over. ``place`` is the one an accepted
/// connection holds on the listener.
pub fn serve_requests<S: Read + Write>(net: &Net, s: &mut S, der: &[u8], ip: IpAddr, allow_attach: bool, place: Option<&Permit>) -> Result<Ended> {
    while let Some(req) = read_frame_max(s, MAX_PEER_FRAME)? {
        // Retain activity through reply I/O and postdispatch cleanup, outside the Node mutex.
        let _request=net.activity.maintenance(crate::node::update_activity::Source::Peer).map_err(crate::net::activity_error)?;
        if allow_attach && req["op"] == "attach" {
            let active = crate::net::tracked_node(&net.node, crate::node::update_activity::Source::Peer)?.members.is_active(&cert_fingerprint(der));
            let reply = if active { reply_of(Ok(json!({"attached": true}))) } else { reply_of(Err(Error::Denied("only a member can be reached over its connection".into()))) };
            write_frame_max(s, &reply, MAX_PEER_FRAME)?;
            if active {
                return Ok(Ended::Attached);
            }
            continue;
        }
        let (result, revoked) = {
            let mut node = crate::net::tracked_node(&net.node, crate::node::update_activity::Source::Peer)?;
            let result = dispatch(net, &mut node, der, ip, &req, place);
            (result, node.members.standing(&cert_fingerprint(der)) == Standing::Revoked)
        };
        write_frame_max(s, &reply_of(result), MAX_PEER_FRAME)?;
        if matches!(req["op"].as_str(), Some("members" | "acts")) {
            net.drop_removed();
        }
        if revoked {
            return Ok(Ended::Closed);
        }
    }
    Ok(Ended::Closed)
}

/// What a connection is written to and read from, under a deadline while a request is out.
pub trait Link: Read + Write + Send {
    /// The reads and writes from now on are done within ``span`` together.
    fn arm(&mut self, span: Duration);
    /// End that deadline: each read may take ``read`` (any time at all when None) and each write `IO_TIMEOUT`.
    fn rest(&mut self, read: Option<Duration>) -> std::io::Result<()>;
}

impl<C> Link for Secured<C> where C: Send, Secured<C>: Read + Write {
    fn arm(&mut self, span: Duration) {
        self.stream.sock.arm(span);
    }

    fn rest(&mut self, read: Option<Duration>) -> std::io::Result<()> {
        self.stream.sock.rest(read, IO_TIMEOUT)
    }
}

/// A connection to a peer, authenticated both ways.
pub struct PeerClient {
    link: Box<dyn Link>,
    /// How long a read may take while no request is out.
    idle_read: Option<Duration>,
    /// When every request on this connection is to be done, if a whole exchange has a deadline.
    ends: Option<Instant>,
    pub fingerprint: String,
    pub board_fingerprint: String,
    pub der: Vec<u8>,
    closer: Option<TcpStream>,
    /// The place on the listener an accepted connection holds until it is dropped.
    _place: Option<Permit>,
}

impl PeerClient {
    /// Connect to ``addr`` showing ``me``; with ``expect`` the peer must show exactly that
    /// certificate (its fingerprint), without it any certificate is taken and the caller must
    /// authenticate it (a join code).
    pub fn connect(me: &Identity, addr: SocketAddr, expect: Option<&str>) -> Result<PeerClient> {
        PeerClient::connect_as(me, addr, expect, false)
    }

    /// `connect`, or `connect_long` when `long`.
    pub(crate) fn connect_as(me: &Identity, addr: SocketAddr, expect: Option<&str>, long: bool) -> Result<PeerClient> {
        let tcp = TcpStream::connect_timeout(&addr, Duration::from_secs(5))?;
        tcp.set_nodelay(true)?;
        PeerClient::over_tcp(me, tcp, expect, long)
    }

    /// The client of a connected socket; a `long` one stays open for hours.
    pub(crate) fn over_tcp(me: &Identity, tcp: TcpStream, expect: Option<&str>, long: bool) -> Result<PeerClient> {
        if !long {
            let secured = tls::connect(tls::client_config(me, expect)?, tcp)?;
            return PeerClient::over(secured, Some(IO_TIMEOUT), None, None);
        }
        socket2::SockRef::from(&tcp).set_tcp_keepalive(&socket2::TcpKeepalive::new().with_time(Duration::from_secs(30)).with_interval(Duration::from_secs(10)))?;
        let closer = tcp.try_clone().ok();
        let secured = tls::connect(tls::client_config(me, expect)?, tcp)?;
        PeerClient::over(secured, None, closer, None)
    }

    /// A client of the finished handshake ``secured``, whose reads may take ``idle_read`` between requests.
    fn over<C>(mut secured: Secured<C>, idle_read: Option<Duration>, closer: Option<TcpStream>, place: Option<Permit>) -> Result<PeerClient>
    where C: Send + 'static, Secured<C>: Read + Write {
        secured.rest(idle_read)?;
        let der = secured.peer.clone();
        Ok(PeerClient { fingerprint: cert_fingerprint(&der), board_fingerprint: board_fingerprint(&der)?, der, link: Box::new(secured), idle_read, ends: None, closer, _place: place })
    }

    /// Every request from now on is done within ``span``, all of them together: past it each one fails, however steadily its bytes come.
    pub fn done_within(&mut self, span: Duration) {
        self.ends = Some(Instant::now() + span);
    }

    /// Like `connect`, for a connection that stays open for hours: no read timeout (the other end speaks when it has something) and TCP
    /// keepalives, so a path that died is noticed.
    pub fn connect_long(me: &Identity, addr: SocketAddr, expect: Option<&str>) -> Result<PeerClient> {
        PeerClient::connect_as(me, addr, expect, true)
    }

    /// A second handle on the socket of a connection made with `connect_long`: `sys::hang_up` on it from another thread ends the
    /// connection.
    pub fn closer(&self) -> Option<TcpStream> {
        self.closer.as_ref().and_then(|t| t.try_clone().ok())
    }

    /// A connection a member opened to this device, to send that member requests over it; it keeps its ``place`` on the listener.
    pub fn accepted(secured: Secured<rustls::ServerConnection>, place: Permit) -> Result<PeerClient> {
        PeerClient::over(secured, Some(IO_TIMEOUT), None, Some(place))
    }

    /// Answer the requests that come down this connection (the other end holds the channel), until it closes.
    pub fn serve(mut self, net: &Net, ip: IpAddr) -> Result<Ended> {
        let der = self.der.clone();
        serve_requests(net, &mut self.link, &der, ip, false, None)
    }

    /// Send one request, which with its reply takes `CALL_FOR` at most (less when the exchange has less left, `done_within`); a refusal
    /// comes back as the matching error.
    pub fn call(&mut self, request: &Value) -> Result<Value> {
        let span = self.ends.map_or(CALL_FOR, |end| end.saturating_duration_since(Instant::now()).min(CALL_FOR));
        self.link.arm(span);
        let reply = write_frame_max(&mut self.link, request, MAX_PEER_FRAME).and_then(|()| read_frame_max(&mut self.link, MAX_PEER_FRAME));
        let rested = self.link.rest(self.idle_read);
        let reply = reply?.ok_or_else(|| Error::Denied("the peer closed the connection".into()))?;
        rested?;
        if reply["ok"] == true {
            return Ok(reply["result"].clone());
        }
        let message = reply["error"]["message"].as_str().unwrap_or("refused").to_string();
        Err(match reply["error"]["code"].as_str() {
            Some("denied") => Error::Denied(message),
            Some("quota") => crate::limits::relayed(message),
            Some("damaged") => Error::Damaged(message),
            Some("gap") => Error::Gap(message),
            _ => Error::Invalid(message),
        })
    }
}
