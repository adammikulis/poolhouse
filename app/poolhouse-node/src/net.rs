//! The network side of the node: the one TLS listener, the beacon, the sync loop, and the local
//! API calls that reach other machines (`add_device`, `join_pool`, `sync_now`).
//!
//! The node's lock is never held across network I/O: a request takes it, decides, and lets go.

use std::collections::{BTreeMap, BTreeSet};
use std::ops::{Deref, DerefMut};
use crate::node::update_activity::{Registry, Source, Writer, AdmittedEffect, EffectFlow};
use std::net::{IpAddr, SocketAddr, TcpListener, TcpStream, ToSocketAddrs};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex, MutexGuard, OnceLock, Weak};
use std::time::Duration;

use rustls::ServerConfig;
use serde_json::{json, Value};

use crate::api::{parse, respond, Call};
use crate::beacon::{self, Advert, Beacon, BeaconConfig, BeaconStats, Hooks};
use crate::cert::{board_fingerprint, Identity};
use crate::error::{Error, Result};
use crate::fsutil::{sha256_hex, unhex};
use crate::gate::{unhurried, Gate, Permit};
use crate::lineage::Peer;
use crate::membership::{Device, Standing};
use crate::netsync::{sync_pool_admitted, sync_shared_admitted};
use crate::nearby::Nearby;
use crate::node::Node;
use crate::join_code::{context_for, new_code, Session, Window};
use crate::peer::{self, PeerClient};
use crate::poolapi::{authorize_from, NETWORK};
use crate::poolops::wall_ms;
use crate::shard::{self, Shards};
use crate::tls::{server_config, StandingFn};

/// How often a node on a network swaps pool records and boards with every member, unless it is started with another interval.
pub const SYNC_EVERY: Duration = Duration::from_secs(20);
/// The longest one exchange with a member takes, however it paces its replies; each request in it has `peer::CALL_FOR`.
const SYNC_FOR: Duration = Duration::from_secs(300);
/// How long a sync round waits for the member it just dialed to hand over the pool's acts before it dials the next: a removal an
/// earlier member carries is then held before the removed device would be dialed, and a slow member holds up the next no longer.
const HEAD_START: Duration = Duration::from_secs(2);
/// The connections the peer listener holds together: half of the 256 descriptors macOS gives a process by default, so that peers
/// leave the node the rest.
const MOST_PEER_CONNECTIONS: usize = 128;
/// The connections one address holds: the devices behind one router each keep one open here and dial a few more.
const MOST_PEER_PER_ADDRESS: usize = 48;
/// The last places, kept for the addresses members are at.
const PEER_RESERVED: usize = 32;
/// The refused connections drained at once (`tls::close_after_alert`); past that a refused connection is closed straight away.
const MOST_LINGERING: usize = 32;

/// How this node reaches other machines.
#[derive(Clone, Debug)]
pub struct NetConfig {
    pub listen: SocketAddr,
    pub beacon: Option<BeaconConfig>,
    /// How often to swap pool records and boards with every member; None for only on request.
    pub sync_every: Option<Duration>,
    /// The project key (`projectid::project_of`) of this device: while it is in no pool it lists the founded pools of that project that
    /// it hears (`pool_status` `nearby`) for the person to choose from. A device never founds or joins a pool by itself; each is asked
    /// for by a call. None leaves the device as it is.
    pub project: Option<String>,
    /// Whether a caller from a loopback address counts as on this device's network, so an `open` pool admits it without a code: only
    /// where the devices of a pool are processes of one machine (a test). Whatever forwards a connection to this listener calls from
    /// loopback, so it is false otherwise.
    pub loopback_is_segment: bool,
    /// The ports tried in turn when another program holds ``listen``'s: a second node on one computer (Windows beside WSL, whose mirrored
    /// networking shares the ports). The beacon advertises the port that was taken.
    pub spare_ports: Vec<u16>,
}

/// A listener on ``listen``, else on the first of ``spare`` ports that is free when another program holds it.
fn listen_on(listen: SocketAddr, spare: &[u16]) -> std::io::Result<TcpListener> {
    let mut found = TcpListener::bind(listen);
    for port in spare {
        match &found {
            Err(e) if matches!(e.kind(), std::io::ErrorKind::AddrInUse | std::io::ErrorKind::PermissionDenied) => {
                found = TcpListener::bind(SocketAddr::new(listen.ip(), *port));
            }
            _ => break,
        }
    }
    found
}

impl NetConfig {
    /// Listen on every interface on ``port`` with the default beacon on ``beacon_port``.
    pub fn standard(port: u16, beacon_port: u16) -> NetConfig {
        NetConfig { listen: SocketAddr::from(([0, 0, 0, 0], port)), beacon: Some(BeaconConfig::multicast(beacon_port)), sync_every: Some(SYNC_EVERY), project: None, loopback_is_segment: false, spare_ports: Vec::new() }
    }
}

pub struct Net {
    pub node: Arc<Mutex<Node>>,
    pub(crate) activity: Registry,
    pub me: Identity,
    pub server_config: Arc<ServerConfig>,
    pub port: u16,
    pub stop: Arc<AtomicBool>,
    pub shards: Arc<Shards>,
    window: Mutex<Option<Window>>,
    /// The pools heard while this device is in none.
    nearby: Nearby,
    /// Members the periodic sync has an exchange out with.
    syncing: Mutex<BTreeSet<String>>,
    beacon_stats: OnceLock<Arc<BeaconStats>>,
    loopback_is_segment: bool,
    /// Members that opened a connection to this device and keep it open for requests to go down (they cannot be dialed: they are behind NAT).
    reverse: Mutex<BTreeMap<String, Arc<Mutex<PeerClient>>>>,
    /// Members this device is keeping such a connection to, so each is attached once, with a handle that closes the connection.
    attaching: Mutex<BTreeMap<String, Option<TcpStream>>>,
    /// Who holds a connection to the listener.
    places: Arc<Gate>,
    /// The refused connections being drained.
    pub(crate) lingering: Arc<Gate>,
    this: OnceLock<Weak<Net>>,
}

/// Cleanup follows the owned setup even through unwind, without counting an idle connection as work.
struct AttachCleanup<'a> { net: &'a Net, fingerprint: &'a str }
impl Drop for AttachCleanup<'_> {
    fn drop(&mut self) {
        let Ok(_cleanup)=self.net.activity.maintenance(Source::Network) else { return };
        if let Ok(mut kept)=locked(&self.net.attaching) { kept.remove(self.fingerprint); }
    }
}

/// A member's place among the exchanges the periodic sync has out (`Net::syncing`), given up however the exchange ends or fails to start.
struct Out { net: Arc<Net>, fingerprint: String }
impl Drop for Out {
    fn drop(&mut self) {
        if let Ok(mut out)=self.net.syncing.lock() { out.remove(&self.fingerprint); }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum PeerOperation { Maintenance, Work(EffectFlow) }
fn peer_operation(request: &Value) -> PeerOperation {
    match request["op"].as_str() {
        Some("shard_caps" | "shard_status" | "shard_cancel" | "hello" | "boards" | "service_binding") => PeerOperation::Maintenance,
        Some("shard_put") => PeerOperation::Work(EffectFlow::ShardPut),
        Some("shard_start") => PeerOperation::Work(EffectFlow::ShardStart),
        // vector/pull and unknown operations can write checkpoints or begin work; never maintenance by default.
        _ => PeerOperation::Work(EffectFlow::PeerCall),
    }
}

fn locked<T>(m: &Mutex<T>) -> Result<MutexGuard<'_, T>> {
    m.lock().map_err(|_| Error::Damaged("node poisoned".into()))
}

/// Node lock first, then the shared phase registry. The phase mutex is released before use.
pub(crate) struct NodeWriteGuard<'a> {
    node: MutexGuard<'a, Node>, // Drops first; writer accounting conservatively outlives the lock.
    _writer: Writer,
}
impl Deref for NodeWriteGuard<'_> { type Target=Node; fn deref(&self) -> &Node { &self.node } }
impl DerefMut for NodeWriteGuard<'_> { fn deref_mut(&mut self) -> &mut Node { &mut self.node } }
pub(crate) fn tracked_node(node: &Mutex<Node>, source: Source) -> Result<NodeWriteGuard<'_>> {
    let node=locked(node)?;
    let writer=node.activity.maintenance(source).map_err(activity_error)?;
    Ok(NodeWriteGuard { node, _writer:writer })
}
pub(crate) fn activity_error(_: crate::node::update_activity::Refusal) -> Error {
    Error::say("update_pending", "network activity waits for the node update", "none", "retry")
}

/// The address to join at: of the ones ``host`` names, an IPv4 one first, because a node on the LAN listens on IPv4 alone and a name often
/// resolves to IPv6 first.
fn addr_of(host: &str, port: u64) -> Result<SocketAddr> {
    let port = u16::try_from(port).ok().filter(|p| *p > 0).ok_or_else(|| Error::Invalid("port is 1 to 65535".into()))?;
    let all: Vec<SocketAddr> = (host, port).to_socket_addrs()?.collect();
    all.iter().find(|a| a.is_ipv4()).or(all.first()).copied().ok_or_else(|| Error::Invalid("host does not resolve".into()))
}

/// ``base`` with the keys of ``more`` added (both are objects).
fn merged(mut base: Value, more: Value) -> Value {
    if let (Some(b), Value::Object(m)) = (base.as_object_mut(), more) {
        b.extend(m);
    }
    base
}

/// A join failure as a person should read it: a connection that never got through says what to do about it.
fn join_hint(e: Error) -> Error {
    let blocked = matches!(&e, Error::Io(io) if matches!(io.kind(), std::io::ErrorKind::TimedOut | std::io::ErrorKind::WouldBlock | std::io::ErrorKind::PermissionDenied | std::io::ErrorKind::ConnectionRefused));
    if blocked {
        return Error::Invalid(format!("{e}: the other device did not accept the connection; allow this program through its firewall on the private network (macOS: Privacy & Security > Local Network)"));
    }
    e
}

/// A dial's failure as the device that made it should read it: a TLS alert at the handshake is how a member refuses a device it put out of
/// the pool (or whose certificate it does not know), and that alert alone says nothing a person can act on.
fn refusal_hint(e: &Error) -> String {
    let text = e.to_string();
    if text.contains("received fatal alert") {
        return format!("{text}: the member refused this device's certificate at the handshake; it may have put this device out of the pool, so ask a member for the pool's list");
    }
    text
}

/// How the network starts one of its threads, by name; a test names one that cannot start.
type Spawn<'a> = &'a dyn Fn(&str, Box<dyn FnOnce() + Send + 'static>) -> std::io::Result<()>;

fn spawn_thread(name: &str, work: Box<dyn FnOnce() + Send + 'static>) -> std::io::Result<()> {
    std::thread::Builder::new().name(name.into()).spawn(work).map(drop)
}

impl Net {
    /// Start listening (and beaconing and syncing, as configured) for ``node``.
    pub fn start(node: Arc<Mutex<Node>>, cfg: NetConfig) -> Result<Arc<Net>> {
        Net::start_with(node, cfg, &spawn_thread)
    }

    fn start_with(node: Arc<Mutex<Node>>, cfg: NetConfig, spawn: Spawn<'_>) -> Result<Arc<Net>> {
        let (me, stop, dir, activity) = {
            let n = tracked_node(&node, Source::Network)?;
            (n.cert.clone(), n.stop.clone(), n.dir.clone(), n.activity.clone())
        };
        let shards = Shards::new(node.clone(), &dir, stop.clone())?;
        let standing_of = node.clone();
        // Asked during a handshake, whose deadline is the peer's: the wait for the node's lock is not counted in it.
        let standing: StandingFn = Arc::new(move |fp| unhurried(|| tracked_node(&standing_of, Source::Peer)).map_or(Standing::Revoked, |n| n.members.standing(fp)));
        let listener = listen_on(cfg.listen, &cfg.spare_ports)?;
        listener.set_nonblocking(true)?;
        let port = listener.local_addr()?.port();
        let net = Arc::new(Net {
            node, activity, server_config: server_config(&me, standing)?, me, port, stop, shards,
            window: Mutex::new(None), nearby: Nearby::default(), syncing: Mutex::new(BTreeSet::new()), beacon_stats: OnceLock::new(), loopback_is_segment: cfg.loopback_is_segment,
            reverse: Mutex::new(BTreeMap::new()), attaching: Mutex::new(BTreeMap::new()),
            places: Gate::new(MOST_PEER_CONNECTIONS, MOST_PEER_PER_ADDRESS, PEER_RESERVED),
            lingering: Gate::new(MOST_LINGERING, MOST_LINGERING, 0), this: OnceLock::new(),
        });
        let _ = net.this.set(Arc::downgrade(&net));
        net.vouch_recorded()?;
        // Starting is all or nothing: a step that fails after the listener runs stops the threads begun and takes back what was recorded,
        // so the caller that reports "the network is off" is right.
        let abort = Arc::new(AtomicBool::new(false));
        if let Err(error) = net.begin(cfg, listener, &abort, spawn) {
            abort.store(true, Ordering::SeqCst);
            if let Ok(mut node) = locked(&net.node) {
                node.facts.listen = None;
                node.facts.beacon = false;
            }
            return Err(error);
        }
        Ok(net)
    }

    /// Record where this node listens and start its threads: the listener, then the sync loop, then the beacon, which advertises the port
    /// and is last because its own two threads are not ended by ``abort``. A thread ends when the node stops or ``abort`` is set.
    fn begin(self: &Arc<Net>, cfg: NetConfig, listener: TcpListener, abort: &Arc<AtomicBool>, spawn: Spawn<'_>) -> Result<()> {
        {
            let mut node = tracked_node(&self.node, Source::Network)?;
            node.facts.listen = Some(listener.local_addr()?.to_string());
            if let Some(project) = cfg.project.as_deref().filter(|_| cfg.beacon.is_some()) {
                node.members.claim_project(project);
            }
        }
        let (n, stopped) = (self.clone(), abort.clone());
        spawn("peer-listener", Box::new(move || n.accept_loop(listener, &stopped)))?;
        if let Some(every) = cfg.sync_every {
            let (n, stopped) = (self.clone(), abort.clone());
            spawn("peer-sync", Box::new(move || n.sync_loop(every, &stopped)))?;
        }
        if let Some(b) = cfg.beacon {
            self.start_beacon(b)?;
        }
        Ok(())
    }

    pub fn shutdown(&self) {
        self.stop.store(true, Ordering::SeqCst);
    }

    /// Vouch for the address ``ip`` when ``fp`` is an active member; whether it is one.
    pub(crate) fn vouch_member(&self, fp: &str, ip: IpAddr) -> bool {
        tracked_node(&self.node, Source::Network).is_ok_and(|node| self.vouch_under(&node, fp, ip))
    }

    /// `vouch_member` under the node lock the caller holds, so that no removal comes between the check and the vouching.
    fn vouch_under(&self, node: &Node, fp: &str, ip: IpAddr) -> bool {
        let active = node.members.is_active(fp);
        if active {
            self.places.vouch(ip, fp);
        }
        active
    }

    /// Vouch for the address each member was last recorded at, which is kept over a restart.
    fn vouch_recorded(&self) -> Result<()> {
        let node = tracked_node(&self.node, Source::Network)?;
        for (fp, peer) in &node.facts.peers {
            if let Some(addr) = peer.addr.as_deref().and_then(|a| a.parse::<SocketAddr>().ok()) {
                self.vouch_under(&node, fp, addr.ip());
            }
        }
        Ok(())
    }

    /// Dial the member ``fp`` at ``addr``; one that answers with its certificate vouches for the address.
    fn dial_member(&self, fp: &str, addr: SocketAddr) -> Result<PeerClient> {
        let c = PeerClient::connect(&self.me, addr, Some(fp))?;
        self.vouch_member(fp, addr.ip());
        Ok(c)
    }

    fn accept_loop(self: Arc<Net>, listener: TcpListener, abort: &AtomicBool) {
        while !self.stop.load(Ordering::SeqCst) && !abort.load(Ordering::SeqCst) {
            match listener.accept() {
                Ok((tcp, from)) => {
                    let tcp = Arc::new(tcp);
                    let Some(place) = self.places.enter_yielding(from.ip(), &tcp) else { continue };
                    let _ = tcp.set_nonblocking(false);
                    let n = self.clone();
                    // A connection no thread can be started for is closed.
                    let _ = std::thread::Builder::new().name("peer".into()).spawn(move || {
                        let _ = peer::serve(&n, tcp, place);
                    });
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => std::thread::sleep(Duration::from_millis(10)),
                Err(_) => std::thread::sleep(Duration::from_millis(100)),
            }
        }
    }

    pub fn session_opened(&self, fp: &str) {
        if let Ok(mut n) = tracked_node(&self.node, Source::Network) {
            if n.members.is_active(fp) {
                let f = n.facts.peer(fp);
                f.sessions += 1;
                f.last_seen_ms = wall_ms();
            }
        }
    }

    pub fn session_closed(&self, fp: &str) {
        if let Ok(mut n) = tracked_node(&self.node, Source::Network) {
            if let Some(f) = n.facts.peers.get_mut(fp) {
                f.sessions = f.sessions.saturating_sub(1);
            }
        }
    }

    // -- beacon -----------------------------------------------------------
    fn start_beacon(self: &Arc<Net>, cfg: BeaconConfig) -> Result<()> {
        let key = tracked_node(&self.node, Source::Network)?.key.clone();
        let (a, b) = (self.clone(), self.clone());
        let hooks = Hooks {
            identity: Box::new(move || {
                tracked_node(&a.node, Source::Beacon).map(|n| Advert {
                    pool: n.members.id.clone(), fingerprint: n.cert.fingerprint(), port: a.port,
                    project: n.members.project.clone(),
                }).unwrap_or_default()
            }),
            on_beacon: Box::new(move |beacon| b.heard(beacon)),
        };
        tracked_node(&self.node, Source::Network)?.facts.beacon = true;
        let stats = beacon::start(cfg, key, hooks, self.stop.clone(), wall_ms)?;
        let _ = self.beacon_stats.set(stats);
        Ok(())
    }

    /// What the beacon has sent and heard, and the pools a device in no pool (``alone``) may choose from.
    fn network_facts(&self, alone: bool) -> Value {
        let count = |f: fn(&BeaconStats) -> &std::sync::atomic::AtomicU64| self.beacon_stats.get().map_or(0, |s| f(s).load(Ordering::Relaxed));
        let text = |f: fn(&BeaconStats) -> &Mutex<String>| self.beacon_stats.get().and_then(|s| f(s).lock().ok().map(|t| t.clone())).unwrap_or_default();
        json!({
            "beacon_sent": count(|s| &s.sent), "beacon_send_errors": count(|s| &s.send_errors), "beacon_heard": count(|s| &s.heard),
            "beacon_own": count(|s| &s.own), "beacon_rejected": count(|s| &s.rejected),
            "beacon_last_send_error": text(|s| &s.last_send_error), "beacon_last_reject": text(|s| &s.last_reject), "beacon_listen_error": text(|s| &s.listen_error),
            "nearby": if alone { self.nearby.list() } else { json!([]) },
        })
    }

    /// A valid beacon was heard. A member's address is remembered. A device in no pool lists the founded pool of its project that a
    /// non-member names, for the person to choose; nothing is dialed and nothing is joined. A device in a pool lists no other.
    fn heard(&self, b: Beacon) {
        let Ok(mut node) = tracked_node(&self.node, Source::Beacon) else { return };
        if b.fingerprint == node.cert.fingerprint() {
            return;
        }
        let addr = SocketAddr::new(b.addr, b.port);
        match node.members.standing(&b.fingerprint) {
            Standing::Revoked => {}
            Standing::Active => {
                let proven = node.members.get(&b.fingerprint).and_then(Device::der).and_then(|d| board_fingerprint(&d).ok()) == Some(sha256_hex(&b.public));
                if proven && b.pool == node.members.id {
                    let _ = node.facts.set_addr(&b.fingerprint, &addr.to_string());
                    node.facts.peer(&b.fingerprint).last_seen_ms = wall_ms();
                }
            }
            Standing::Unknown => {
                if node.members.can_join_other() && b.pool.len() == 32 && b.project == node.members.project && crate::netif::on_segment(b.addr) {
                    self.nearby.heard(&b);
                }
            }
        }
    }

    /// Whether a caller at ``ip`` is on this device's network, for an admit without a code. Loopback is no network: a connection that
    /// something on this device forwards arrives from it.
    pub(crate) fn on_my_network(&self, ip: IpAddr) -> bool {
        if ip.to_canonical().is_loopback() { self.loopback_is_segment } else { crate::netif::on_segment(ip) }
    }

    // -- joining ----------------------------------------------------------
    /// Join the pool of the device at ``addr`` whose certificate has fingerprint ``expect``,
    /// under its policy `open`; the device is enrolled here and this one there. Only `join_pool` asks for it.
    fn join_open_admitted(&self, addr: SocketAddr, expect: &str, effect: &AdmittedEffect) -> Result<()> {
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
        node.enrol_device(der, &name, "join-code", w.by_yes)?;
        let mut grant = peer::record_json(node, &fp)?;
        grant["v"] = json!(1);
        let grant = grant.to_string().into_bytes();
        *window = None;
        node.facts.join_code_until_ms = 0;
        Ok(json!({"confirmation": session.confirmation()?, "grant": crate::fsutil::hex(&grant), "tag": session.seal(&grant)?}))
    }

    /// Open a join-code window: returns the code (``passphrase`` when given) and seconds it lasts. ``presigned``: the admit of the
    /// device that will use the window was signed (and submitted here) before, so this device needs no signer to open it; the window
    /// still admits nothing a person's key did not sign for.
    pub fn add_device(&self, passphrase: &str, ttl_s: u64, presigned: bool) -> Result<Value> {
        let effect=self.activity.admit_effect(Source::Network,EffectFlow::AddDevice).map_err(activity_error)?;
        self.add_device_admitted(passphrase,ttl_s,presigned,false,&effect)
    }
    /// ``by_yes``: the call carried the person's ticket and the window act their key signed under it, so this device may sign the admit of the one device
    /// that proves the code.
    fn add_device_admitted(&self, passphrase: &str, ttl_s: u64, presigned: bool, by_yes: bool, effect: &AdmittedEffect) -> Result<Value> {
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
        *locked(&self.window)? = Some(if by_yes { Window::new(&code, until).by_yes() } else { Window::new(&code, until) });
        node.facts.join_code_until_ms = until;
        Ok(json!({"code": code, "expires_in_s": ttl_s.clamp(1, 600), "port": self.port, "fingerprint": self.me.fingerprint()}))
    }

    /// Join the device at ``addr`` using its code (without one, join its pool under policy
    /// `open`, which needs its certificate fingerprint); this device must be alone in its pool.
    pub fn join_pool(&self, addr: SocketAddr, passphrase: &str, fingerprint: &str) -> Result<Value> {
        let effect=self.activity.admit_effect(Source::Network,EffectFlow::Join).map_err(activity_error)?;
        self.join_pool_admitted(addr,passphrase,fingerprint,&effect)
    }
    fn join_pool_admitted(&self, addr: SocketAddr, passphrase: &str, fingerprint: &str, effect: &AdmittedEffect) -> Result<Value> {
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
            self.join_open_admitted(addr, fingerprint, effect).map_err(join_hint)?;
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
        let ask = peer::hello_request(&*tracked_node(&self.node, Source::Network)?);
        if let Ok(hello) = c.call(&ask) {
            tracked_node(&self.node, Source::Network)?.observe_build(&c.fingerprint, &hello);
        }
        Ok(json!({"pool": grant["pool"], "peer": c.fingerprint, "approved": self.approved_words()?}))
    }

    /// How the pool this device is in approves a change, in the words the joiner's screen shows (a pool approved by a typed yes says so plainly).
    fn approved_words(&self) -> Result<Value> {
        let node = tracked_node(&self.node, Source::Network)?;
        Ok(node.members.gov().map_or(Value::Null, |g| json!(g.state().chain.latest().charter.floors.sensitive.approval())))
    }

    // -- sync -------------------------------------------------------------
    /// Swap pool records and boards with every active member we can reach; the number reached. A member whose last dials failed is left
    /// alone until its backoff ends (a second, then twice as long, up to a minute) unless ``force``: a device nothing can reach does not
    /// hold up the members that can be reached. Members are dialed in the order of the list, each once the one before it has handed over
    /// the pool's acts (`HEAD_START` at most), so a member put out of the pool while the cycle runs (heard from an earlier dial of it) is
    /// not dialed; one put out during its dial is not recorded as reached or attached to.
    pub fn sync_once(&self, force: bool) -> Result<usize> {
        let effect=self.activity.admit_effect(Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
        self.sync_once_admitted(force,&effect)
    }
    fn sync_once_admitted(&self, force: bool, effect: &AdmittedEffect) -> Result<usize> {
        let _child=self.activity.continue_effect(effect,Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
        let targets = self.sync_targets(force)?;
        // each member on a thread of its own: one that is slow to answer holds up the next no longer than `HEAD_START`
        let reached = std::thread::scope(|scope| -> Result<usize> {
            let mut dials = Vec::new();
            for (fp, addr) in &targets {
                let (heard, handed_over) = mpsc::channel::<()>();
                dials.push(std::thread::Builder::new().name("peer-dial".into()).spawn_scoped(scope, move || self.sync_member(fp, addr, effect, heard))?);
                let _ = handed_over.recv_timeout(HEAD_START);
            }
            dials.into_iter().try_fold(0, |reached, dial| -> Result<usize> {
                let answered = dial.join().map_err(|_| Error::Damaged("a sync thread ended early".into()))??;
                Ok(reached + usize::from(answered))
            })
        })?;
        self.drop_removed();
        Ok(reached)
    }

    /// The members to sync with now and where each is: every active one with an address, less (unless ``force``) those still in backoff.
    fn sync_targets(&self, force: bool) -> Result<Vec<(String, String)>> {
        let mut n = tracked_node(&self.node, Source::Network)?;
        n.gov_tick()?;
        let me = self.me.fingerprint();
        let now = wall_ms();
        Ok(n.members.active().into_iter().filter(|d| d.fingerprint != me)
            .filter(|d| force || n.facts.peers.get(&d.fingerprint).is_none_or(|f| f.retry_at_ms <= now))
            .filter_map(|d| n.facts.peers.get(&d.fingerprint).and_then(|f| f.addr.clone()).map(|a| (d.fingerprint, a))).collect())
    }

    /// Dial the member ``fp`` at ``addr``, exchange with it within `SYNC_FOR` and record how that went; whether it was reached. What one
    /// exchange did not finish the next takes up. ``heard`` is dropped once the member has handed over the pool's acts, or will not: the
    /// round dials its next member then.
    fn sync_member(&self, fp: &str, addr: &str, effect: &AdmittedEffect, heard: mpsc::Sender<()>) -> Result<bool> {
        if !tracked_node(&self.node, Source::Network)?.members.is_active(fp) {
            return Ok(false);
        }
        let result = addr.parse::<SocketAddr>().map_err(|e| Error::Invalid(e.to_string()))
            .and_then(|a| self.dial_member(fp, a))
            .and_then(move |mut c| {
                c.done_within(SYNC_FOR);
                self.compatible(&mut c)?;
                sync_pool_admitted(&self.node, &mut c, effect)?;
                drop(heard);
                sync_shared_admitted(&self.node, &mut c, effect)
            });
        let mut n = tracked_node(&self.node, Source::Network)?;
        if !n.members.is_active(fp) {
            return Ok(false);
        }
        let f = n.facts.peer(fp);
        match result {
            Ok(reports) => {
                (f.last_sync_ms, f.last_seen_ms, f.last_error, f.fails, f.retry_at_ms) = (wall_ms(), wall_ms(), crate::netsync::refused_note(&reports), 0, 0);
                drop(n);
                if let Ok(a) = addr.parse::<SocketAddr>() {
                    self.attach(fp, a);
                }
                Ok(true)
            }
            Err(e) => {
                f.fails = f.fails.saturating_add(1);
                f.retry_at_ms = wall_ms() + (1000u64 << f.fails.min(6)).min(60_000);
                f.last_error = refusal_hint(&e);
                Ok(false)
            }
        }
    }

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

    fn attach_run(&self, fp: &str, addr: SocketAddr, admitted: AdmittedEffect) -> Result<()> {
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

    fn drop_reverse(&self, fp: &str, link: &Arc<Mutex<PeerClient>>) {
        let Ok(_activity) = self.activity.maintenance(Source::Network) else { return };
        let removed = self.reverse.lock().ok().is_some_and(|mut m| m.get(fp).is_some_and(|l| Arc::ptr_eq(l, link)) && m.remove(fp).is_some());
        if removed {
            self.session_closed(fp);
            self.mark_channel(fp, false);
        }
    }

    /// Send one request to the member ``fp``: down the connection it opened to this device when it keeps one (it cannot be dialed), else
    /// to its address.
    pub fn call_member(&self, fp: &str, addr: Option<SocketAddr>, request: &Value) -> Result<Value> {
        match peer_operation(request) {
            PeerOperation::Maintenance => self.call_member_maintenance(fp,addr,request),
            PeerOperation::Work(flow) => {
                let effect=self.activity.admit_effect(Source::Network,flow).map_err(activity_error)?;
                self.call_member_admitted(fp,addr,request,&effect)
            }
        }
    }
    fn call_member_admitted(&self, fp: &str, addr: Option<SocketAddr>, request: &Value,
        effect: &AdmittedEffect) -> Result<Value> {
        let PeerOperation::Work(flow)=peer_operation(request) else {
            return Err(Error::Invalid("a work continuation requires its original work operation".into()));
        };
        let _child=self.activity.continue_effect(effect,Source::Network,flow).map_err(activity_error)?;
        self.call_member_inner(fp,addr,request)
    }
    fn call_member_maintenance(&self, fp: &str, addr: Option<SocketAddr>, request: &Value) -> Result<Value> {
        if peer_operation(request)!=PeerOperation::Maintenance {
            return Err(Error::Invalid("this operation requires new work admission".into()));
        }
        let _activity=self.activity.maintenance(Source::Network).map_err(activity_error)?;
        self.call_member_inner(fp,addr,request)
    }
    fn call_member_inner(&self, fp: &str, addr: Option<SocketAddr>, request: &Value) -> Result<Value> {
        let link = locked(&self.reverse)?.get(fp).cloned();
        if let Some(link) = link {
            if !tracked_node(&self.node, Source::Network)?.members.is_active(fp) {
                self.drop_reverse(fp, &link);
                return Err(Error::Denied("this device was put out of the pool".into()));
            }
            let sent = locked(&link)?.call(request);
            match sent {
                Err(Error::Io(_)) => self.drop_reverse(fp, &link),
                Err(Error::Denied(m)) if m == "the peer closed the connection" => self.drop_reverse(fp, &link),
                other => return other,
            }
        }
        let addr = addr.ok_or_else(|| Error::Invalid("this device has no address for it and it has not connected to this device: a device behind NAT cannot be dialed, it connects to the members whose address it has; wait for it to sync, which it does by itself".into()))?;
        let mut c = self.dial_member(fp, addr).map_err(|e| match e {
            Error::Io(io) => Error::Invalid(format!("{io} at {addr}, and it has not connected to this device: a device behind NAT cannot be dialed, it connects to the members whose address it has; wait for its next sync")),
            other => other,
        })?;
        c.call(request)
    }

    /// Ask the peer for its build and remember it; refuse to sync with a peer on another wire version, saying how to fix it.
    fn compatible(&self, c: &mut PeerClient) -> Result<()> {
        let ask = peer::hello_request(&*tracked_node(&self.node, Source::Network)?);
        let hello = c.call(&ask)?;
        let mut node = tracked_node(&self.node, Source::Network)?;
        node.observe_build(&c.fingerprint, &hello);
        let theirs = crate::build::Seen::read(&hello);
        if theirs.wire != node.build.wire {
            let name = node.members.get(&c.fingerprint).map(|d| d.name.clone()).unwrap_or_default();
            return Err(Error::Denied(format!("needs update: {}", crate::build::fix_for(&node.build, &theirs, &name))));
        }
        Ok(())
    }

    /// One round of the periodic sync: a thread for each member due, started as `sync_once` starts them, no exchange waited for to its
    /// end, and none for a member whose last is still out. A member no exchange could be started for is taken up at a later round.
    fn sync_due(self: &Arc<Net>) -> Result<()> {
        let _round = self.activity.admit_effect(Source::Sync, EffectFlow::Sync).map_err(activity_error)?;
        for (fp, addr) in self.sync_targets(false)? {
            if !locked(&self.syncing)?.insert(fp.clone()) {
                continue;
            }
            let out = Out { net: self.clone(), fingerprint: fp };
            let admitted = self.activity.admit_effect(Source::Sync, EffectFlow::Sync).map_err(activity_error)?;
            let (heard, handed_over) = mpsc::channel::<()>();
            // A thread that cannot be started drops what it was given, which gives up the member's place.
            let _ = std::thread::Builder::new().name("peer-dial".into()).spawn(move || {
                let _ = out.net.sync_member(&out.fingerprint, &addr, &admitted, heard);
                out.net.drop_removed();
            });
            let _ = handed_over.recv_timeout(HEAD_START);
        }
        self.drop_removed();
        Ok(())
    }

    fn sync_loop(self: Arc<Net>, every: Duration, abort: &AtomicBool) {
        let running = || !self.stop.load(Ordering::SeqCst) && !abort.load(Ordering::SeqCst);
        while running() {
            let _ = self.sync_due();
            let mut waited = Duration::ZERO;
            while waited < every && running() {
                std::thread::sleep(Duration::from_millis(50));
                waited += Duration::from_millis(50);
            }
        }
    }

    // -- the local API ----------------------------------------------------
    /// Answer a local API request: the network methods here, the rest by the node under its lock.
    pub fn call(&self, request: &Value, peer: &Peer) -> Value {
        let parsed = parse(request);
        match parsed {
            Ok(c) if NETWORK.contains(&c.method.as_str()) => respond(request, self.network(&c, peer)),
            Ok(c) if c.method == "pool_status" => match tracked_node(&self.node, Source::Network) {
                Ok(mut n) => respond(request, n.gov_tick().map(|_| merged(n.pool_status(), self.network_facts(n.members.can_join_other())))),
                Err(error) => respond(request, Err(error)),
            },
            _ => {
                let reply = match tracked_node(&self.node, Source::Network) {
                    Ok(mut n) => crate::api::handle(&mut n, request, peer),
                    Err(error) => respond(request, Err(error)),
                };
                if matches!(request["method"].as_str(), Some("member_remove" | "pool_submit")) {
                    self.drop_removed();
                }
                reply
            }
        }
    }

    fn network(&self, c: &Call, peer: &Peer) -> Result<Value> {
        if c.method=="sync_now" {
            // Admission precedes any consumptive domain authorization. Descendants borrow this exact operation.
            let effect=self.activity.admit_effect(Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
            return self.sync_request_admitted(c,peer,&effect);
        }
        if matches!(c.method.as_str(),"add_device" | "join_pool") {
            let flow=if c.method=="add_device" { EffectFlow::AddDevice } else { EffectFlow::Join };
            let effect=self.activity.admit_effect(Source::Network,flow).map_err(activity_error)?;
            return self.join_request_admitted(c,peer,&effect);
        }
        if c.method=="shard_call" { return self.shard_call(c); } else if c.method=="service_authorize" { return self.authorize_service(c.params.get("fingerprint").and_then(Value::as_str).unwrap_or("")); }
        Err(Error::Invalid("unknown network method".into()))
    }

    fn join_request_admitted(&self, c: &Call, peer: &Peer, effect: &AdmittedEffect) -> Result<Value> {
        let flow=match c.method.as_str() {
            "add_device" => EffectFlow::AddDevice, "join_pool" => EffectFlow::Join,
            _ => return Err(Error::Invalid("not a join or add operation".into())),
        };
        let _child=self.activity.continue_effect(effect,Source::Network,flow).map_err(activity_error)?;
        let text=|k: &str| c.params.get(k).and_then(Value::as_str).unwrap_or("");
        let mut by_yes=false;
        {
            let resource=if c.method=="join_pool" { text("host") } else { "*" };
            let mut node=tracked_node(&self.node,Source::Network)?;
            node.gov_tick()?;
            let ticket=text("ticket");
            if ticket.is_empty() {
                let founding_signer = node.members.gov().is_some_and(|g| {
                    let charter = &g.state().chain.latest().charter;
                    charter.device_founder.is_some() && charter.first.cert == crate::fsutil::hex(&node.cert.der) && g.state().roster.admission_signers.contains_key(&node.cert.fingerprint())
                }) && node.can_admit(false).is_ok();
                if c.method=="add_device" && !founding_signer && node.members.gov().is_some_and(|g| !g.state().chain.latest().charter.has_phone()) {
                    return Err(Error::say("denied","Only you open a window for another device on this pool, at a terminal of your own: run `poolhouse-pool add-device` there. The code is for you alone.","approval","ask-owner"));
                }
                if c.method == "add_device" && founding_signer {
                    let holder = node.tokens.resolve(&c.token).cloned().ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
                    if crate::lineage::ENFORCED && !node.tokens.lineage_of(&c.token).is_some_and(|bound| crate::lineage::shares(bound, &peer.lineage())) {
                        return Err(Error::Denied("the session token is not bound to this process lineage".into()));
                    }
                    if node.host(&holder.board)?.names.get(&holder.name).is_none_or(|identity| identity.retired) {
                        return Err(Error::Denied("a live session is needed".into()));
                    }
                    if !crate::presence::main_session(&mut node, &holder) {
                        return Err(Error::say("denied", "Only a main session opens a window for another device without the person; a subagent or task worker asks the session that started it.", "none", "stop"));
                    }
                    node.record_event("admission_window", &holder.name, &format!("requested by {}/{}", holder.board, holder.name))?;
                } else {
                    authorize_from(&mut node,&c.token,peer,&c.method,resource)?;
                }
            } else {
                // The person's own session holds no grant: it opens a window or joins with the yes it was given at the computer's prompt for this
                // very operation, which the node checks against the call it received.
                let by=crate::poolapi::asker_by(&mut node,&c.token).ok_or_else(|| Error::Denied("A yes at the computer's prompt is for a session the node asks it of.".into()))?;
                let mut args=c.params.clone();
                args.remove("ticket");
                let window=args.remove("window");
                node.spend_op(&by,ticket,&c.method,&args)?;
                if let Some(act)=window.filter(|_| c.method=="add_device") {
                    node.window_submit(&act,crate::window::lasts_s(&args))?;
                    by_yes=true;
                }
            }
        }
        if c.method=="add_device" {
            self.add_device_admitted(text("passphrase"),c.params.get("ttl_s").and_then(Value::as_u64).unwrap_or(120),
                c.params.get("presigned")==Some(&Value::Bool(true)),by_yes,effect)
        } else {
            self.join_pool_admitted(addr_of(text("host"),c.params.get("port").and_then(Value::as_u64).unwrap_or(0))?,
                text("passphrase"),text("fingerprint"),effect)
        }
    }

    fn sync_request_admitted(&self, c: &Call, peer: &Peer, effect: &AdmittedEffect) -> Result<Value> {
        let _child=self.activity.continue_effect(effect,Source::Sync,EffectFlow::Sync).map_err(activity_error)?;
        {
            let mut node=tracked_node(&self.node,Source::Network)?;
            node.gov_tick()?;
            authorize_from(&mut node,&c.token,peer,&c.method,"*")?;
        }
        Ok(json!({"reached":self.sync_once_admitted(true,effect)?}))
    }

    // -- test shards --------------------------------------------------------
    /// Pass one shard op to the pool member named by ``device`` (a name or a fingerprint). The
    /// node adds `op` and `by` (the session behind the token); the peer decides from the
    /// certificate this device shows, so neither the session nor an argument can claim another.
    fn shard_call(&self, c: &Call) -> Result<Value> {
        let op = c.params.get("op").and_then(Value::as_str).unwrap_or("");
        let mut request = match c.params.get("args") {
            None => serde_json::Map::new(),
            Some(Value::Object(a)) => a.clone(),
            Some(_) => return Err(Error::Invalid("args is an object".into())),
        };
        if !shard::OPS.contains(&op) {
            return Err(Error::Invalid(format!("op is one of {}", shard::OPS.join(", "))));
        }
        shard::host::passable(&request)?;
        request.insert("op".into(),json!(op));
        let request=Value::Object(request);
        match peer_operation(&request) {
            PeerOperation::Work(flow) => {
                // Acquire before consumptive authorization; descendants borrow the same operation.
                let effect=self.activity.admit_effect(Source::Network,flow).map_err(activity_error)?;
                let (fp,addr,request)=self.authorized_shard_request(c,request)?;
                self.call_member_admitted(&fp,addr,&request,&effect)
            }
            PeerOperation::Maintenance => {
                let _activity=self.activity.maintenance(Source::Network).map_err(activity_error)?;
                let (fp,addr,request)=self.authorized_shard_request(c,request)?;
                self.call_member_maintenance(&fp,addr,&request)
            }
        }
    }
    fn authorized_shard_request(&self, c: &Call, mut request: Value) -> Result<(String,Option<SocketAddr>,Value)> {
        let name=c.params.get("device").and_then(Value::as_str).unwrap_or("");
        let (fp,addr,by)={
            let mut node=tracked_node(&self.node,Source::Network)?;
            let who=node.tokens.resolve(&c.token).cloned().ok_or_else(|| Error::Denied("a registered session is needed".into()))?;
            let (fp,addr)=self.device_named(&node,name)?;
            // Between members a person vouched for, any registered session sends tests: no grant (`Consent::reaches`); a device a person turned off,
            // and any device that is not such a member, is refused here.
            let consent=shard::consent::load_or_off(&node.dir);
            if !consent.reaches(&node,&fp) {
                return Err(Error::Denied(if consent.mode==shard::consent::Mode::Off {
                    "test shards are off on this device; its person turns them back on with `python -m poolhouse.testfarm.consent on`".into()
                } else {
                    "tests go only to members of this device's pool that a person let in; that device is not one (a device that joined under policy open is not)".into()
                }));
            }
            if request["op"]=="shard_start" {
                node.record_event("shard_send",&fp,&format!("{}/{} asked {} to run tests",who.board,who.name,name.chars().take(60).collect::<String>()))?;
            }
            (fp,addr,format!("{}/{}",who.board,who.name))
        };
        request["by"]=json!(by);
        Ok((fp,addr,request))
    }

    /// The active member other than this device that ``name`` names, and where it was last reached.
    fn device_named(&self, node: &Node, name: &str) -> Result<(String, Option<SocketAddr>)> {
        let me = self.me.fingerprint();
        let found: Vec<Device> = node.members.active().into_iter().filter(|d| d.fingerprint != me && (d.fingerprint == name || d.name == name)).collect();
        let device = match found.as_slice() {
            [one] => one,
            [] => return Err(Error::Invalid(format!("no other active device of this pool is called {}", name.chars().take(60).collect::<String>()))),
            _ => return Err(Error::Invalid("two devices have that name: name one by its fingerprint".into())),
        };
        let addr = node.facts.peers.get(&device.fingerprint).and_then(|f| f.addr.as_deref()).and_then(|a| a.parse().ok());
        Ok((device.fingerprint.clone(), addr))
    }
}

#[cfg(test)]
mod activity_tests {
    use super::*;
    struct Running { net: Arc<Net>, _directory: tempfile::TempDir }
    impl Drop for Running { fn drop(&mut self) { self.net.shutdown(); } }
    fn running() -> Running {
        let directory=tempfile::tempdir().unwrap();
        let node=Arc::new(Mutex::new(Node::open(directory.path()).unwrap()));
        let net=Net::start(node,NetConfig { listen:"127.0.0.1:0".parse().unwrap(),
            beacon:None,sync_every:None,project:None,loopback_is_segment:false,spare_ports:Vec::new() }).unwrap();
        Running { net, _directory:directory }
    }
    #[test]
    fn tracked_node_counts_actual_mutation_guard_and_releases_on_drop() {
        let dir=tempfile::tempdir().unwrap(); let node=Mutex::new(Node::open(dir.path()).unwrap());
        let registry=node.lock().unwrap().activity.clone();
        let mut held=tracked_node(&node,Source::Sync).unwrap();
        assert_eq!(registry.active_writer_count_for_test(),1);
        held.facts.listen=Some("127.0.0.1:1".into());
        assert!(node.try_lock().is_err()); drop(held);
        assert_eq!(registry.active_writer_count_for_test(),0); assert!(node.try_lock().is_ok());
    }
    #[test]
    fn real_loopback_peer_reads_and_error_cleanup_survive_work_drain_without_stop() {
        let owned=running(); let net=&owned.net;
        let caller_dir=tempfile::tempdir().unwrap(); let caller=Node::open(caller_dir.path()).unwrap();
        let addr=SocketAddr::from(([127,0,0,1],net.port));
        let mut peer=PeerClient::connect(&caller.cert,addr,Some(&net.me.fingerprint())).unwrap();
        assert_eq!(peer.call(&json!({"op":"hello"})).unwrap()["fingerprint"],net.me.fingerprint());
        net.activity.drain_for_test();
        assert!(!net.stop.load(Ordering::SeqCst));
        assert!(net.sync_once(true).is_err(),"a new outgoing sync round must not start");
        let status=net.call(&json!({"v":1,"id":1,"method":"pool_status","params":{}}),&Peer::none());
        assert_eq!(status["ok"],true,"{status}");
        assert!(peer.call(&json!({"op":"hello"})).is_ok(),"incoming read continues");
        assert!(peer.call(&json!({"op":"unknown"})).is_err());
        let deadline=std::time::Instant::now()+Duration::from_secs(2);
        while net.activity.active_writer_count_for_test()!=0 && std::time::Instant::now()<deadline { std::thread::yield_now(); }
        assert_eq!(net.activity.active_writer_count_for_test(),0,"idle peer is not active work");
        assert!(!net.stop.load(Ordering::SeqCst));
    }
    #[test]
    fn a_refused_connection_that_lingers_is_not_counted_as_work() {
        use std::io::{Read, Write};
        let owned=running(); let net=&owned.net;
        let mut stranger=TcpStream::connect(("127.0.0.1",net.port)).unwrap();
        stranger.write_all(b"GET / HTTP/1.1\r\n\r\n").unwrap();
        // The end of the stream says the refusal is sent and the connection is being drained.
        stranger.set_read_timeout(Some(Duration::from_secs(3))).unwrap();
        stranger.read_to_end(&mut Vec::new()).unwrap();
        let deadline=std::time::Instant::now()+Duration::from_secs(1);
        while net.activity.active_writer_count_for_test()!=0 && std::time::Instant::now()<deadline { std::thread::yield_now(); }
        assert_eq!(net.activity.active_writer_count_for_test(),0,"a refused connection being drained is not active work");
        drop(stranger);
    }
    #[test]
    fn the_peer_listener_holds_128_connections_and_keeps_the_last_32_for_known_addresses() {
        let owned=running(); let places=&owned.net.places;
        let at=|last: u8| std::net::IpAddr::from([192,0,2,last]);
        let known=places.enter(at(200)).unwrap(); known.vouch("a member");
        let strangers: Vec<_>=(0..200u8).filter_map(|n| places.enter(at(n%4))).collect();
        assert_eq!(1+strangers.len(),96,"addresses no member connected from share all but the last 32 places");
        let more: Vec<_>=(0..200).filter_map(|_| places.enter(at(200))).collect();
        assert_eq!(1+strangers.len()+more.len(),128,"and a known address takes the rest");
    }
    #[test]
    fn existing_sync_continues_after_drain_without_readmitting_a_new_operation() {
        let owned=running(); let net=&owned.net;
        let effect=net.activity.admit_effect(Source::Sync,EffectFlow::Sync).unwrap();
        net.activity.drain_for_test();
        assert_eq!(net.sync_once_admitted(true,&effect).unwrap(),0);
        assert!(net.sync_once(true).is_err());
        assert_eq!(net.activity.active_writer_count_for_test(),1);
        drop(effect); assert_eq!(net.activity.active_writer_count_for_test(),0);
    }

    #[test]
    fn a_member_whose_sync_is_not_admitted_is_taken_up_by_a_later_round() {
        use crate::gov::signer::{RigSigner, Signer};
        let owned=running(); let net=owned.net.clone();
        let other_dir=tempfile::tempdir().unwrap(); let other=Node::open(other_dir.path()).unwrap();
        {
            let mut node=net.node.lock().unwrap();
            let signer=Arc::new(RigSigner::new().with_key(1,"ann"));
            for key in signer.keys() {
                node.persons.add_claimed_key(crate::grants::person::ED25519,&key.public,&key.label,wall_ms(),crate::gov::keys::Claim::keystore_prompt()).unwrap();
            }
            node.set_signer(signer);
            node.pool_create("home",crate::membership::Policy::Secure,"").unwrap();
            node.enrol_device(&other.cert.der,"other","join-code",false).unwrap();
            node.facts.set_addr(&other.cert.fingerprint(),"127.0.0.1:1").unwrap();
        }
        // the round is admitted, then waits for the node; new work is paused before it takes up the member
        let held=net.node.lock().unwrap();
        let round={ let net=net.clone(); std::thread::spawn(move || net.sync_due()) };
        let deadline=std::time::Instant::now()+Duration::from_secs(5);
        while net.activity.active_writer_count_for_test()==0 && std::time::Instant::now()<deadline { std::thread::yield_now(); }
        net.activity.drain_for_test();
        drop(held);
        assert!(round.join().unwrap().is_err(),"the member's own sync is not admitted");
        assert!(net.syncing.lock().unwrap().is_empty(),"a member left marked as syncing is never synced again");
    }

    #[test]
    fn join_add_continuation_keeps_domain_checks_and_rejects_wrong_flow_before_effects() {
        let owned=running(); let net=&owned.net;
        let add=net.activity.admit_effect(Source::Network,EffectFlow::AddDevice).unwrap();
        let join=net.activity.admit_effect(Source::Network,EffectFlow::Join).unwrap();
        let baseline=net.add_device_admitted("valid-code",60,false,false,&add).unwrap_err().code().to_string();
        net.activity.drain_for_test();
        // Scheduling continuation preserves the normal missing-governance refusal; it grants no authority.
        assert_eq!(net.add_device_admitted("valid-code",60,false,false,&add).unwrap_err().code(),baseline);
        assert!(net.window.lock().unwrap().is_none());
        assert_eq!(net.add_device_admitted("valid-code",60,true,false,&join).unwrap_err().code(),"update_pending");
        assert!(net.window.lock().unwrap().is_none());
        assert!(net.add_device("valid-code",60,false).is_err());
        let addr=SocketAddr::from(([127,0,0,1],1));
        assert_eq!(net.join_pool_admitted(addr,"","invalid",&join).unwrap_err().code(),"invalid");
        assert_eq!(net.join_pool_admitted(addr,"","invalid",&add).unwrap_err().code(),"update_pending");
        assert!(net.join_pool(addr,"","invalid").is_err());
        assert_eq!(net.activity.active_writer_count_for_test(),2);
    }
    #[test]
    fn join_add_root_admission_precedes_consumptive_authorization() {
        let owned=running(); let net=&owned.net; net.activity.drain_for_test();
        for method in ["add_device","join_pool"] {
            let reply=net.call(&json!({"v":1,"id":1,"method":method,"token":"invalid-token","params":{}}),&Peer::none());
            assert_eq!(reply["error"]["code"],"update_pending","{reply}");
        }
        assert!(net.window.lock().unwrap().is_none());
    }

    #[test]
    fn attach_continuation_validates_scope_and_reaches_only_existing_member_policy() {
        let owned=running(); let net=&owned.net;
        let wrong=net.activity.admit_effect(Source::Network,EffectFlow::Join).unwrap();
        let foreign_registry=Registry::new();
        let foreign=foreign_registry.admit_effect(Source::Network,EffectFlow::Attach).unwrap();
        let admitted=net.activity.admit_effect(Source::Network,EffectFlow::Attach).unwrap();
        let addr=SocketAddr::from(([127,0,0,1],1)); let unknown="0".repeat(64);
        net.activity.drain_for_test();
        assert_eq!(net.attach_run(&unknown,addr,wrong).unwrap_err().code(),"update_pending");
        assert_eq!(net.attach_run(&unknown,addr,foreign).unwrap_err().code(),"update_pending");
        assert!(net.attaching.lock().unwrap().is_empty());
        // A valid existing operation reaches the unchanged nonmember refusal without dialing.
        assert!(net.attach_run(&unknown,addr,admitted).is_ok());
        assert_eq!(net.activity.active_writer_count_for_test(),0);
        assert!(net.attach(&unknown,addr).is_none());
        assert!(net.attaching.lock().unwrap().is_empty());
        assert!(!net.stop.load(Ordering::SeqCst));
    }
    #[test]
    fn owned_attach_worker_cleans_slot_and_parent_after_policy_declines_setup() {
        let owned=running(); let net=&owned.net;
        let addr=SocketAddr::from(([127,0,0,1],1)); let unknown="0".repeat(64);
        let worker=net.attach(&unknown,addr).unwrap();
        worker.join().unwrap();
        assert!(net.attaching.lock().unwrap().is_empty());
        assert_eq!(net.activity.active_writer_count_for_test(),0);
    }

    #[test]
    fn attach_cleanup_unwind_keeps_parent_custody_until_slot_is_removed() {
        fn fail_setup(net: &Net, fp: &str, admitted: AdmittedEffect) {
            let _setup=net.activity.continue_effect(&admitted,Source::Network,EffectFlow::Attach).unwrap();
            let _cleanup=AttachCleanup { net, fingerprint:fp };
            panic!("owned setup fault");
        }
        let owned=running(); let net=owned.net.clone(); let fp="0".repeat(64);
        let parent=net.activity.admit_effect(Source::Network,EffectFlow::Attach).unwrap();
        net.attaching.lock().unwrap().insert(fp.clone(),None);
        let worker=net.clone();
        assert!(std::thread::spawn(move || fail_setup(&worker,&fp,parent)).join().is_err());
        assert!(net.attaching.lock().unwrap().is_empty());
        assert_eq!(net.activity.active_writer_count_for_test(),0);
    }

    #[test]
    fn outgoing_shard_continuation_revalidates_actual_wire_op_and_keeps_normal_peer_checks() {
        let owned=running(); let net=&owned.net; let unknown="0".repeat(64);
        let put=net.activity.admit_effect(Source::Network,EffectFlow::ShardPut).unwrap();
        let generic=net.activity.admit_effect(Source::Network,EffectFlow::PeerCall).unwrap();
        let normal=net.call_member(&unknown,None,&json!({"op":"shard_put"})).unwrap_err().code().to_string();
        net.activity.drain_for_test();
        assert_eq!(net.call_member_admitted(&unknown,None,&json!({"op":"shard_start"}),&put).unwrap_err().code(),"update_pending");
        assert_eq!(net.call_member_admitted(&unknown,None,&json!({"op":"shard_put"}),&generic).unwrap_err().code(),"update_pending");
        assert_eq!(net.call_member_admitted(&unknown,None,&json!({"op":"shard_put"}),&put).unwrap_err().code(),normal);
        assert_eq!(net.call_member(&unknown,None,&json!({"op":"shard_put"})).unwrap_err().code(),"update_pending");
        for op in ["shard_caps","shard_status","shard_cancel"] {
            assert_eq!(net.call_member(&unknown,None,&json!({"op":op})).unwrap_err().code(),normal);
        }
        for op in ["vector","pull","unknown"] {
            assert_eq!(net.call_member(&unknown,None,&json!({"op":op})).unwrap_err().code(),"update_pending");
            assert!(net.call_member_maintenance(&unknown,None,&json!({"op":op})).is_err());
        }
        assert_eq!(net.activity.active_writer_count_for_test(),2);
    }
    #[test]
    fn outgoing_shard_work_admits_before_authorization_while_cancel_keeps_authentication() {
        let owned=running(); let net=&owned.net; net.activity.drain_for_test();
        for op in ["shard_put","shard_start","shard_cancel","shard_status","shard_caps"] {
            let reply=net.call(&json!({"v":1,"id":1,"method":"shard_call","token":"invalid-token",
                "params":{"device":"unknown","op":op,"args":{}}}),&Peer::none());
            assert_eq!(reply["ok"],false);
            if matches!(op,"shard_put" | "shard_start") { assert_eq!(reply["error"]["code"],"update_pending"); }
            else { assert_ne!(reply["error"]["code"],"update_pending","maintenance still requires normal authorization: {reply}"); }
        }
        assert_eq!(net.activity.active_writer_count_for_test(),0);
    }

}

#[cfg(test)]
mod start_tests {
    use super::*;

    /// A way to start threads that cannot start the one named ``refused``.
    fn refusing(refused: &'static str) -> impl Fn(&str, Box<dyn FnOnce() + Send + 'static>) -> std::io::Result<()> {
        move |name, work| if name == refused { Err(std::io::Error::other("no thread can be started")) } else { spawn_thread(name, work) }
    }

    fn config(listen: SocketAddr) -> NetConfig {
        NetConfig { listen, beacon: None, sync_every: Some(Duration::from_secs(60)), project: None, loopback_is_segment: false, spare_ports: Vec::new() }
    }

    /// Start a network that cannot start the thread ``refused`` and check that nothing of it is left: no listener, none recorded.
    fn a_failed_start_leaves_nothing(refused: &'static str) {
        let directory = tempfile::tempdir().unwrap();
        let node = Arc::new(Mutex::new(Node::open(directory.path()).unwrap()));
        let listen = SocketAddr::from(([127, 0, 0, 1], TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port()));
        let Err(error) = Net::start_with(node.clone(), config(listen), &refusing(refused)) else { panic!("the {refused} thread could not start, so the network did not") };
        assert!(error.to_string().contains("no thread can be started"), "{error}");
        assert_eq!(node.lock().unwrap().facts.listen, None, "a network that did not start is not listening");
        let until = std::time::Instant::now() + Duration::from_secs(5);
        while TcpListener::bind(listen).is_err() {
            assert!(std::time::Instant::now() < until, "{listen} is still held by a network that did not start");
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    #[test]
    fn a_network_whose_sync_thread_cannot_start_leaves_no_listener() {
        a_failed_start_leaves_nothing("peer-sync");
    }

    #[test]
    fn a_network_whose_listener_thread_cannot_start_leaves_no_listener() {
        a_failed_start_leaves_nothing("peer-listener");
    }
}
