//! Member calls (docs/design-member-calls.md): one connection carried from a process on one device, through the two nodes, to the
//! daemon of another. After the opening frames neither node reads what it carries, both directions go at once, and the end of
//! either side is the end of the call.
//!
//! A process shows it may use this with an HMAC under the node's relay key, after the node has shown the same, so a registered
//! session alone is not enough and a program that only holds the socket's name is handed nothing. Who is calling is the
//! certificate of the handshake, written to the daemon before any byte of the caller's.

use std::collections::{BTreeMap, VecDeque};
use std::io::{Read, Write};
use std::net::{IpAddr, Shutdown, SocketAddr, TcpStream};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use hmac::{Hmac, Mac};
use rustls::{Connection, StreamOwned};
use serde_json::{json, Value};
use sha2::Sha256;

use crate::api::respond;
use crate::cert::{board_fingerprint, cert_fingerprint};
use crate::error::{Error, Result};
use crate::gate::Permit;
use crate::lineage::Peer;
use crate::membership::Standing;
use crate::net::{tracked_node, Net};
use crate::node::update_activity::Source;
use crate::node::Node;
use crate::peer::CALL_FOR;
use crate::sys::Stream;
use crate::tls::{self, Secured};
use crate::wire::{read_frame_max, write_frame, write_frame_max, MAX_PEER_FRAME};

/// The file of the node's state that holds the relay key, as 64 hex characters only the owner can read.
pub const KEY_FILE: &str = "relay.key";
/// The most calls one member holds at once on the device it calls, the most one address does, and the most all members do.
pub const MOST_PER_MEMBER: usize = 16;
pub const MOST_PER_ADDRESS: usize = 32;
pub const MOST_CALLS: usize = 48;
/// How long one write of a call may move nothing before the call is ended: a reader that stopped, not one that is slow.
pub const STALL: Duration = Duration::from_secs(120);
/// How long `relay_serve` is held before it answers that no call came.
const SERVE_HELD: Duration = Duration::from_secs(20);
/// How long a call waits for the daemon that serves to be back with its next `relay_serve`.
const DAEMON_BACK: Duration = Duration::from_secs(10);
/// How long a member that cannot be dialed has to dial back.
const PICKUP: Duration = Duration::from_secs(15);
const NODE_PROOF: &str = "poolhouse/relay/node/v1";
const CLIENT_PROOF: &str = "poolhouse/relay/client/v1";
const PIECE: usize = 16 * 1024;

const NOT_SERVING: &str = "the other device is not taking calls: start Poolhouse there";
const UPDATE: &str = "update the other device: its Poolhouse is older and takes no calls";

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// The member a call is with, as the node knows it from the handshake.
#[derive(Clone, Debug)]
pub struct Member {
    pub device: String,
    pub board_fingerprint: String,
    pub name: String,
}

impl Member {
    fn of(node: &Node, der: &[u8]) -> Result<Member> {
        let device = cert_fingerprint(der);
        let name = node.members.get(&device).map(|d| d.name.clone()).unwrap_or_default();
        Ok(Member { board_fingerprint: board_fingerprint(der)?, device, name })
    }
}

/// The connection to the other device that a call runs on.
pub struct Link {
    conn: Connection,
    tcp: Arc<TcpStream>,
    /// The place on the listener an accepted connection holds while the call lasts.
    _place: Option<Permit>,
}

impl Link {
    pub(crate) fn of<C: Into<Connection>>(secured: Secured<C>, place: Option<Permit>) -> Link {
        let StreamOwned { conn, sock } = secured.stream;
        Link { conn: conn.into(), tcp: sock.into_inner(), _place: place }
    }

    /// One frame to the other end, before the connection is the call.
    fn say(&mut self, value: &Value) -> Result<()> {
        let mut frame = Vec::new();
        write_frame_max(&mut frame, value, MAX_PEER_FRAME)?;
        self.tcp.set_write_timeout(Some(CALL_FOR))?;
        let mut left = frame.as_slice();
        while !left.is_empty() {
            let taken = self.conn.writer().write(left)?;
            left = &left[taken..];
            while self.conn.wants_write() {
                self.conn.write_tls(&mut &*self.tcp)?;
            }
        }
        Ok(())
    }
}

/// A call for this device's daemon.
pub(crate) struct Call {
    link: Link,
    member: Member,
    /// Whether the other end still waits for the answer to its `relay`.
    owed: bool,
    held: Held,
}

struct Live {
    device: String,
    /// The address an incoming call is counted under; None for a call this device makes.
    from: Option<IpAddr>,
    tcp: Option<Arc<TcpStream>>,
    local: Option<Arc<Stream>>,
}

#[derive(Default)]
struct Table {
    /// The process that serves: its id and start time.
    daemon: Option<(u32, u64)>,
    waiting: VecDeque<(u64, SyncSender<Call>)>,
    live: BTreeMap<u64, Live>,
    /// Calls to a member that cannot be dialed, by the ticket it is to dial back with.
    picking: BTreeMap<String, (String, SyncSender<Link>)>,
    next: u64,
}

impl Table {
    fn serving(&self) -> bool {
        self.daemon.is_some_and(|(pid, start)| started(pid) == Some(start))
    }
}

fn started(pid: u32) -> Option<u64> {
    crate::lease::live::inspect(pid).filter(|p| !p.zombie).map(|p| p.start)
}

/// A call's entry in the table, taken out when it is dropped.
pub struct Held {
    relays: Arc<Relays>,
    id: u64,
    /// The device the call is with.
    device: String,
}

impl Held {
    fn set(&self, set: impl FnOnce(&mut Live)) {
        if let Some(live) = lock(&self.relays.table).live.get_mut(&self.id) {
            set(live);
        }
    }
}

impl Drop for Held {
    fn drop(&mut self) {
        lock(&self.relays.table).live.remove(&self.id);
    }
}

/// The calls of one node.
pub struct Relays {
    key: Vec<u8>,
    table: Mutex<Table>,
    /// A `relay_serve` began to wait.
    came: Condvar,
    stall_ms: AtomicU64,
}

impl Relays {
    /// The calls of the node whose state is ``dir``, with its relay key, made the first time.
    pub(crate) fn open(dir: &Path) -> Result<Arc<Relays>> {
        let path = dir.join(KEY_FILE);
        let kept = std::fs::read_to_string(&path).ok().and_then(|t| crate::fsutil::unhex(t.trim())).filter(|k| k.len() == 32);
        let key = match kept {
            Some(key) => key,
            None => {
                let made = crate::fsutil::random_hex(32)?;
                crate::fsutil::write_atomic(&path, made.as_bytes())?;
                crate::fsutil::unhex(&made).ok_or_else(|| Error::Damaged("the relay key".into()))?
            }
        };
        Ok(Arc::new(Relays { key, table: Mutex::default(), came: Condvar::new(), stall_ms: AtomicU64::new(STALL.as_millis() as u64) }))
    }

    /// End a call after ``stall`` with a write that moves nothing, instead of `STALL`.
    pub fn set_stall(&self, stall: Duration) {
        self.stall_ms.store(stall.as_millis() as u64, Ordering::SeqCst);
    }

    fn stall(&self) -> Duration {
        Duration::from_millis(self.stall_ms.load(Ordering::SeqCst))
    }

    /// The calls this device has with others now, those it makes and those it serves.
    pub fn held(&self) -> usize {
        lock(&self.table).live.len()
    }

    /// How many `relay_serve` wait for a call now.
    pub fn waiting(&self) -> usize {
        lock(&self.table).waiting.len()
    }

    fn mac(&self, fields: &[&str]) -> Hmac<Sha256> {
        let mut mac = Hmac::<Sha256>::new_from_slice(&self.key).expect("any key length");
        mac.update(fields.join("\n").as_bytes());
        mac
    }

    /// The answer to `relay_challenge`, and the nonces (the caller's, the node's) the next request on the connection is to prove.
    pub(crate) fn challenge(&self, request: &Value) -> (Value, Option<(String, String)>) {
        let theirs = request["params"]["nonce"].as_str().filter(|n| n.len() == 64 && n.bytes().all(|b| b.is_ascii_hexdigit()));
        let made = theirs.ok_or_else(|| Error::Invalid("nonce is 64 hex characters".into())).and_then(|cn| Ok((cn.to_string(), crate::fsutil::random_hex(32)?)));
        match made {
            Ok((cn, nn)) => {
                let proof = crate::fsutil::hex(&self.mac(&[NODE_PROOF, &cn, &nn]).finalize().into_bytes());
                (respond(request, Ok(json!({"nonce": nn, "proof": proof}))), Some((cn, nn)))
            }
            Err(e) => (respond(request, Err(e)), None),
        }
    }

    fn proved(&self, nonces: Option<(String, String)>, method: &str, device: &str, proof: &str) -> Result<()> {
        let refused = || Error::Denied("this process has not shown the node's relay key: a sandboxed command does not make or take member calls".into());
        let (cn, nn) = nonces.ok_or_else(refused)?;
        let shown = crate::fsutil::unhex(proof).ok_or_else(refused)?;
        self.mac(&[CLIENT_PROOF, &nn, &cn, method, device]).verify_slice(&shown).map_err(|_| refused())
    }

    fn entry(self: &Arc<Self>, table: &mut Table, live: Live) -> Held {
        table.next += 1;
        let (id, device) = (table.next, live.device.clone());
        table.live.insert(id, live);
        Held { relays: self.clone(), id, device }
    }

    /// A place for a call ``device`` makes to this one from ``from``, while a daemon serves and the caps allow one more.
    fn admit(self: &Arc<Self>, device: &str, from: IpAddr, tcp: Option<Arc<TcpStream>>) -> Result<Held> {
        let mut table = lock(&self.table);
        if !table.serving() {
            return Err(Error::Denied(NOT_SERVING.into()));
        }
        let incoming = table.live.values().filter(|l| l.from.is_some());
        let (mut all, mut theirs, mut there) = (0, 0, 0);
        for live in incoming {
            all += 1;
            theirs += usize::from(live.device == device);
            there += usize::from(live.from == Some(from));
        }
        if theirs >= MOST_PER_MEMBER || there >= MOST_PER_ADDRESS || all >= MOST_CALLS {
            return Err(crate::limits::floor("the other device holds as many calls as it takes at once: try again when one ends"));
        }
        Ok(self.entry(&mut table, Live { device: device.into(), from: Some(from), tcp, local: None }))
    }

    /// An entry for a call this device makes, so a removal ends it.
    fn track(self: &Arc<Self>, device: &str) -> Held {
        let mut table = lock(&self.table);
        self.entry(&mut table, Live { device: device.into(), from: None, tcp: None, local: None })
    }

    /// The node stops: end every call, and let every wait return.
    pub(crate) fn stop(&self) {
        self.hang_up_unless(|_| false);
        let mut table = lock(&self.table);
        table.waiting.clear();
        table.picking.clear();
    }

    /// End every call with a device ``still`` says no to.
    pub(crate) fn hang_up_unless(&self, still: impl Fn(&str) -> bool) {
        let table = lock(&self.table);
        for live in table.live.values().filter(|l| !still(&l.device)) {
            if let Some(tcp) = &live.tcp {
                let _ = crate::sys::hang_up(tcp);
            }
            if let Some(local) = &live.local {
                let _ = local.shutdown(Shutdown::Both);
            }
        }
    }

    /// The next call for the process ``peer``, which serves from now on; None when none came within `SERVE_HELD`.
    fn wait(&self, peer: &Peer) -> Result<Option<Call>> {
        let pid = peer.pid.ok_or_else(|| Error::Denied("the system does not say which process asks".into()))?;
        let start = started(pid).ok_or_else(|| Error::Denied("the system does not say which process asks".into()))?;
        let (slot, calls): (SyncSender<Call>, Receiver<Call>) = sync_channel(1);
        let id = {
            let mut table = lock(&self.table);
            if table.daemon != Some((pid, start)) && table.serving() {
                return Err(Error::Denied("another process already serves this device's calls".into()));
            }
            table.daemon = Some((pid, start));
            table.next += 1;
            let id = table.next;
            table.waiting.push_back((id, slot));
            self.came.notify_all();
            id
        };
        if let Ok(call) = calls.recv_timeout(SERVE_HELD) {
            return Ok(Some(call));
        }
        let mut table = lock(&self.table);
        let before = table.waiting.len();
        table.waiting.retain(|(waiting, _)| *waiting != id);
        let taken = before == table.waiting.len();
        drop(table);
        // a slot no longer waiting was taken by a call that is on its way to it
        Ok(if taken { calls.recv().ok() } else { None })
    }

    /// Hand ``call`` to a waiting daemon; the call back, with why, when none takes it.
    fn offer(&self, mut call: Call) -> std::result::Result<(), Box<Call>> {
        let until = Instant::now() + DAEMON_BACK;
        let mut table = lock(&self.table);
        loop {
            while let Some((_, slot)) = table.waiting.pop_front() {
                match slot.try_send(call) {
                    Ok(()) => return Ok(()),
                    Err(std::sync::mpsc::TrySendError::Full(back) | std::sync::mpsc::TrySendError::Disconnected(back)) => call = back,
                }
            }
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() || !table.serving() {
                return Err(Box::new(call));
            }
            table = self.came.wait_timeout(table, left).unwrap_or_else(PoisonError::into_inner).0;
        }
    }

    /// Offer ``call``, and tell the member when nothing takes it.
    pub(crate) fn deliver(&self, call: Call) {
        if let Err(mut call) = self.offer(call) {
            if call.owed {
                let _ = call.link.say(&json!({"ok": false, "error": {"code": "denied", "message": NOT_SERVING}}));
            }
        }
    }

    /// The place of a `relay_pickup` with ``ticket`` from ``device``, taken once.
    pub(crate) fn picks_up(&self, ticket: &str, device: &str) -> Result<SyncSender<Link>> {
        let mut table = lock(&self.table);
        match table.picking.get(ticket) {
            Some((expected, _)) if expected == device => Ok(table.picking.remove(ticket).expect("just seen").1),
            _ => Err(Error::Denied("no call waits for this device to dial back".into())),
        }
    }
}

/// Copy between this device's process and the other device until either side ends.
fn pump(net: &Net, local: &Arc<Stream>, link: Link) {
    let Link { conn, tcp, _place } = link;
    let stall = net.relays.stall();
    let _ = local.set_read_timeout(None);
    let _ = local.set_write_timeout(Some(stall));
    let _ = tcp.set_read_timeout(None);
    let _ = tcp.set_write_timeout(Some(stall));
    let _ = socket2::SockRef::from(&*tcp).set_tcp_keepalive(&socket2::TcpKeepalive::new().with_time(Duration::from_secs(30)).with_interval(Duration::from_secs(10)));
    let (conn, order) = (Mutex::new(conn), Mutex::new(()));
    let end = || {
        let _ = tcp.shutdown(Shutdown::Both);
        let _ = local.shutdown(Shutdown::Both);
    };
    std::thread::scope(|scope| {
        let out = std::thread::Builder::new().name("relay-out".into()).spawn_scoped(scope, || {
            let mut piece = vec![0u8; PIECE];
            loop {
                match (&**local).read(&mut piece) {
                    // this side is over: the other device reads all that was sent, ends its call and closes
                    Ok(0) | Err(_) => break tcp.shutdown(Shutdown::Write).unwrap_or_else(|_| end()),
                    Ok(n) => {
                        if send(&conn, &order, &tcp, &piece[..n]).is_err() {
                            break end();
                        }
                    }
                }
            }
        });
        if out.is_ok() {
            receive(&conn, &order, &tcp, local);
        }
        end();
    });
}

/// Encrypt ``data`` and write it; ``order`` keeps records on the socket in the order they were made.
fn send(conn: &Mutex<Connection>, order: &Mutex<()>, tcp: &TcpStream, mut data: &[u8]) -> std::io::Result<()> {
    while !data.is_empty() {
        let _order = lock(order);
        let mut records = Vec::new();
        {
            let mut conn = lock(conn);
            let taken = conn.writer().write(data)?;
            data = &data[taken..];
            while conn.wants_write() {
                conn.write_tls(&mut records)?;
            }
        }
        (&*tcp).write_all(&records)?;
    }
    Ok(())
}

/// Decrypt what the other device sends and write it to ``local``, until either fails or the device closes.
fn receive(conn: &Mutex<Connection>, order: &Mutex<()>, tcp: &TcpStream, local: &Stream) {
    let (mut records, mut plain) = (vec![0u8; PIECE], vec![0u8; PIECE]);
    let (mut at, mut end) = (0, 0);
    loop {
        // first what is decrypted already, also what came with the opening frames
        loop {
            let got = lock(conn).reader().read(&mut plain);
            match got {
                Ok(0) => return,
                Ok(n) => {
                    if (&*local).write_all(&plain[..n]).is_err() {
                        return;
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                Err(_) => return,
            }
        }
        if at == end {
            end = match (&*tcp).read(&mut records) {
                Ok(0) | Err(_) => return,
                Ok(n) => n,
            };
            at = 0;
        }
        {
            let mut conn = lock(conn);
            let Ok(taken) = conn.read_tls(&mut &records[at..end]) else { return };
            at += taken;
            if conn.process_new_packets().is_err() {
                return;
            }
        }
        // What the protocol owes the other end (a new key) goes now when nothing is being sent, else with the next bytes sent.
        if let Ok(_order) = order.try_lock() {
            let mut owed = Vec::new();
            let mut conn = lock(conn);
            while conn.wants_write() {
                if conn.write_tls(&mut owed).is_err() {
                    return;
                }
            }
            drop(conn);
            if (&*tcp).write_all(&owed).is_err() {
                return;
            }
        }
    }
}

/// Answer `relay_serve` or `relay_call` on ``stream``, which from the answer on is the call.
pub(crate) fn local(net: &Net, mut stream: Stream, peer: &Peer, request: &Value, nonces: Option<(String, String)>) -> Result<()> {
    let text = |key: &str| request["params"][key].as_str().unwrap_or("").to_string();
    let (method, device) = (request["method"].as_str().unwrap_or("").to_string(), text("device"));
    if let Err(e) = net.relays.proved(nonces, &method, &device, &text("proof")) {
        return write_frame(&mut stream, &respond(request, Err(e)));
    }
    if method == "relay_serve" {
        return serve(net, stream, peer, request);
    }
    match dial(net, &device) {
        Ok((member, link, held)) => {
            write_frame(&mut stream, &respond(request, Ok(json!({"device": member.device, "name": member.name}))))?;
            carry(net, stream, link, held);
            Ok(())
        }
        Err(e) => write_frame(&mut stream, &respond(request, Err(e))),
    }
}

fn carry(net: &Net, stream: Stream, link: Link, held: Held) {
    let stream = Arc::new(stream);
    held.set(|live| (live.local, live.tcp) = (Some(stream.clone()), Some(link.tcp.clone())));
    // a removal between the last check and here found nothing to hang up
    if net.is_member(&held.device) {
        pump(net, &stream, link);
    }
}

fn serve(net: &Net, mut stream: Stream, peer: &Peer, request: &Value) -> Result<()> {
    let call = match net.relays.wait(peer) {
        Ok(Some(call)) => call,
        Ok(None) => return write_frame(&mut stream, &respond(request, Ok(json!({"call": null})))),
        Err(e) => return write_frame(&mut stream, &respond(request, Err(e))),
    };
    let pool = tracked_node(&net.node, Source::Network)?.members.id.clone();
    let named = json!({"call": {"device": call.member.device, "board_fingerprint": call.member.board_fingerprint, "name": call.member.name, "pool": pool}});
    if write_frame(&mut stream, &respond(request, Ok(named))).is_err() {
        // this connection of the daemon's is gone: the call is the next one's
        net.relays.deliver(call);
        return Ok(());
    }
    let Call { mut link, owed, held, .. } = call;
    if owed {
        link.say(&json!({"ok": true, "result": {}}))?;
    }
    carry(net, stream, link, held);
    Ok(())
}

/// An older node knows no `relay`: say what to do about it.
fn old_node(e: Error) -> Error {
    if e.to_string().contains("unknown op") { Error::Invalid(UPDATE.into()) } else { e }
}

/// A connection to the device at ``addr`` with certificate ``fp``, on which ``ask`` was accepted.
fn connect(net: &Net, fp: &str, addr: SocketAddr, ask: &Value) -> Result<Secured<rustls::ClientConnection>> {
    let tcp = TcpStream::connect_timeout(&addr, Duration::from_secs(5))?;
    tcp.set_nodelay(true)?;
    let mut secured = tls::connect(tls::client_config(&net.me, Some(fp))?, tcp)?;
    secured.stream.sock.arm(CALL_FOR);
    write_frame_max(&mut secured, ask, MAX_PEER_FRAME)?;
    let reply = read_frame_max(&mut secured, MAX_PEER_FRAME)?.ok_or_else(|| Error::Denied("the other device closed the connection".into()))?;
    if reply["ok"] == true {
        return Ok(secured);
    }
    let message = reply["error"]["message"].as_str().unwrap_or("refused").to_string();
    Err(old_node(match reply["error"]["code"].as_str() {
        Some("quota") => crate::limits::relayed(message),
        Some("denied") => Error::Denied(message),
        _ => Error::Invalid(message),
    }))
}

/// The call this device's process asked for, to the device ``name``.
fn dial(net: &Net, name: &str) -> Result<(Member, Link, Held)> {
    let _activity = net.activity.new_effect(Source::Network).map_err(crate::net::activity_error)?;
    let (fp, addr, member) = {
        let mut node = tracked_node(&net.node, Source::Network)?;
        node.gov_tick()?;
        let (fp, addr) = net.device_named(&node, name)?;
        let member = Member { name: node.members.get(&fp).map(|d| d.name.clone()).unwrap_or_default(), board_fingerprint: String::new(), device: fp.clone() };
        (fp, addr, member)
    };
    let held = net.relays.track(&fp);
    if net.reaches_over_its_connection(&fp) {
        return Ok((member, dial_back(net, &fp)?, held));
    }
    let addr = addr.ok_or_else(|| Error::Invalid("this device has no address for it and it has not connected to this device: wait for it to sync, which it does by itself".into()))?;
    let secured = connect(net, &fp, addr, &json!({"op": "relay"})).map_err(|e| match e {
        Error::Io(io) => Error::Invalid(format!("{io} at {addr}, and it has not connected to this device: a device behind NAT is called over the connection it keeps, wait for its next sync")),
        other => other,
    })?;
    Ok((member, Link::of(secured, None), held))
}

/// Ask a member that cannot be dialed to dial here, over the connection it keeps open.
fn dial_back(net: &Net, fp: &str) -> Result<Link> {
    let ticket = crate::fsutil::random_hex(16)?;
    let (slot, link) = sync_channel(1);
    lock(&net.relays.table).picking.insert(ticket.clone(), (fp.to_string(), slot));
    let asked = net.call_member(fp, None, &json!({"op": "relay_back", "ticket": ticket})).map_err(old_node);
    let picked = asked.and_then(|_| link.recv_timeout(PICKUP).map_err(|_| Error::Denied("the other device did not connect back in time".into())));
    lock(&net.relays.table).picking.remove(&ticket);
    let mut link = picked?;
    link.say(&json!({"ok": true, "result": {}}))?;
    Ok(link)
}

/// `relay` from the member with certificate ``der`` at ``ip``: a place for its call, or why not.
pub(crate) fn asked(net: &Net, der: &[u8], ip: IpAddr) -> Result<(Member, Held)> {
    let _activity = net.activity.new_effect(Source::Peer).map_err(crate::net::activity_error)?;
    let member = {
        let mut node = tracked_node(&net.node, Source::Peer)?;
        node.gov_tick()?;
        if node.members.standing(&cert_fingerprint(der)) != Standing::Active {
            return Err(Error::Denied("this device is not a member of the pool".into()));
        }
        Member::of(&node, der)?
    };
    let held = net.relays.admit(&member.device, ip, None)?;
    Ok((member, held))
}

/// The call of a `relay` that was let in, for the daemon.
pub(crate) fn incoming(link: Link, member: Member, held: Held) -> Call {
    held.set(|live| live.tcp = Some(link.tcp.clone()));
    Call { link, member, owed: true, held }
}

/// `relay_back` from the member with certificate ``der``, which cannot dial this device for itself: dial it, and take the
/// connection as its call.
pub(crate) fn call_back(net: &Net, der: &[u8], ip: IpAddr, request: &Value) -> Result<Value> {
    let ticket = request["ticket"].as_str().filter(|t| t.len() == 32).ok_or_else(|| Error::Invalid("ticket is 32 hex characters".into()))?.to_string();
    let (member, held) = asked(net, der, ip)?;
    let addr: SocketAddr = tracked_node(&net.node, Source::Peer)?.facts.peers.get(&member.device).and_then(|f| f.addr.as_deref()).and_then(|a| a.parse().ok())
        .ok_or_else(|| Error::Invalid("this device has no address to dial back".into()))?;
    let owned = net.owned().ok_or_else(|| Error::Invalid("the node is stopping".into()))?;
    std::thread::Builder::new().name("relay-back".into()).spawn(move || {
        if let Ok(secured) = connect(&owned, &member.device, addr, &json!({"op": "relay_pickup", "ticket": ticket})) {
            let link = Link::of(secured, None);
            held.set(|live| live.tcp = Some(link.tcp.clone()));
            owned.relays.deliver(Call { link, member, owed: false, held });
        }
    })?;
    Ok(json!({}))
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn a_second_process_is_refused_while_the_one_that_serves_is_alive() {
        let dir = tempfile::tempdir().unwrap();
        let relays = Relays::open(dir.path()).unwrap();
        lock(&relays.table).daemon = Some((std::process::id(), started(std::process::id()).unwrap()));
        let other = Peer { pid: Some(std::os::unix::process::parent_id()) };
        let refused = relays.wait(&other).err().expect("another process serves").to_string();
        assert!(refused.contains("another process already serves"), "{refused}");
    }

    #[test]
    fn the_relay_key_is_kept_and_only_the_owner_reads_it() {
        use std::os::unix::fs::PermissionsExt;
        let dir = tempfile::tempdir().unwrap();
        let (one, two) = (Relays::open(dir.path()).unwrap(), Relays::open(dir.path()).unwrap());
        assert_eq!(one.key, two.key);
        assert_eq!(std::fs::metadata(dir.path().join(KEY_FILE)).unwrap().permissions().mode() & 0o077, 0);
    }
}
