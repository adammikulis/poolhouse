//! Reaching members over the node's own Tailscale node (`crate::tail`) when they cannot be reached directly. It only carries bytes:
//! every connection runs the node's pinned TLS inside it and pool membership decides, whatever address or account the caller has.
//!
//! The founder alone makes auth keys (its app holds the Tailscale client): a device it admitted by a join code asks for one over its
//! authenticated connection, and gets it once.
//!
//! State in `<state>/tailnet/`: `config.json` (the control server), `node/` (the Tailscale node's own state), `peers.json` (the
//! tailnet address each member said it has) and the library. A device in no pool keeps none of it.

use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, Read, Write};
use std::net::{IpAddr, Ipv4Addr, Shutdown, SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, Weak};
use std::time::{Duration, Instant, SystemTime};

use serde_json::{json, Value};

use super::{locked, tracked_node, Net};
use crate::error::{Error, Result};
use crate::fsutil::write_atomic;
use crate::node::update_activity::Source;
use crate::peer::{self, PeerClient};
use crate::tail::{Tail, TailListener, TailStream};

/// How long a new node has to join the tailnet and get its address.
const JOIN_FOR: Duration = Duration::from_secs(45);
/// How long a dial over the tailnet may take.
const DIAL_FOR: Duration = Duration::from_secs(20);
/// How long a device that has just joined asks for its key: a first setup on the founder can take a while.
const ASK_FOR: Duration = Duration::from_secs(180);

#[cfg(target_os = "macos")]
const LIBRARY: &str = "libpoolhousetail.dylib";
#[cfg(target_os = "windows")]
const LIBRARY: &str = "poolhousetail.dll";
#[cfg(not(any(target_os = "macos", target_os = "windows")))]
const LIBRARY: &str = "libpoolhousetail.so";

/// The library: the one in the node's `tailnet` folder, else the one beside the program; on Android the app's own package has it.
fn library(dir: &Path) -> Result<PathBuf> {
    let beside = std::env::current_exe().ok().and_then(|exe| exe.parent().map(|p| p.join(LIBRARY)));
    if let Some(found) = [Some(dir.join(LIBRARY)), beside].into_iter().flatten().find(|p| p.is_file()) {
        return Ok(found);
    }
    if cfg!(target_os = "android") {
        return Ok(PathBuf::from(LIBRARY));
    }
    Err(Error::Invalid(format!("the Tailscale library is not installed at {}", dir.join(LIBRARY).display())))
}

/// Whether `ip` is an address Tailscale gives: nothing else is recorded or dialed over it.
fn on_tailnet(ip: IpAddr) -> bool {
    match ip.to_canonical() {
        IpAddr::V4(v4) => u32::from(v4) & 0xffc0_0000 == u32::from(Ipv4Addr::new(100, 64, 0, 0)),
        IpAddr::V6(v6) => v6.segments()[..3] == [0xfd7a, 0x115c, 0xa1e0],
    }
}

/// Whether `control` names a control server on this machine: the only one besides Tailscale's own, for tests.
fn loopback(control: &str) -> bool {
    let at = control.strip_prefix("http://").and_then(|rest| rest.split('/').next());
    at.and_then(|at| at.parse::<SocketAddr>().ok()).is_some_and(|at| at.ip().is_loopback())
}

/// How recently a device must have asked for its key to have one made.
const ASKING: Duration = Duration::from_secs(10);
/// How long a key made for a device waits for it. The founder's app checks the tailnet's policy as it makes one, so a key that waited
/// longer is dropped and made again after a new check.
const FRESH: Duration = Duration::from_secs(5);

/// A device this one admitted by a join code, until it has collected its key.
#[derive(Default)]
struct Waiting {
    asked: Option<Instant>,
    /// The key, its control server and when it was made.
    key: Option<(String, String, Instant)>,
}

#[derive(Default)]
struct Keys(BTreeMap<String, Waiting>);

impl Keys {
    fn admit(&mut self, fp: &str) {
        self.0.insert(fp.to_string(), Waiting::default());
    }

    /// The device `fp` asks: None when none is coming (a device that is no longer an `active` member waits for none), else its
    /// key and control server if a fresh one is there.
    fn ask(&mut self, fp: &str, active: bool, now: Instant) -> Option<Option<(String, String)>> {
        if !active {
            self.0.remove(fp);
        }
        let waiting = self.0.get_mut(fp)?;
        waiting.asked = Some(now);
        match waiting.key.take() {
            Some((key, control, made)) if now.duration_since(made) <= FRESH => {
                self.0.remove(fp);
                Some(Some((key, control)))
            }
            _ => Some(None),
        }
    }

    /// The devices asking now that have no fresh key: what the founder's app is to make.
    fn wanted(&self, now: Instant) -> impl Iterator<Item = &String> {
        self.0.iter().filter(move |(_, w)| {
            w.asked.is_some_and(|at| now.duration_since(at) <= ASKING) && w.key.as_ref().is_none_or(|k| now.duration_since(k.2) > FRESH)
        }).map(|(fp, _)| fp)
    }

    /// Keep the key made for `fp`; false when it is not one that is wanted.
    fn give(&mut self, fp: &str, key: &str, control: &str, now: Instant) -> bool {
        let wanted = self.wanted(now).any(|w| w == fp);
        if let Some(waiting) = self.0.get_mut(fp).filter(|_| wanted) {
            waiting.key = Some((key.to_string(), control.to_string(), now));
        }
        wanted
    }
}

struct Running {
    tail: Arc<Tail>,
    listener: Arc<TailListener>,
    address: IpAddr,
}

#[derive(Default)]
pub(crate) struct Overlay {
    running: Mutex<Option<Running>>,
    /// Held while the node starts or stops, so there is never more than one.
    changing: Mutex<()>,
    peers: Mutex<BTreeMap<String, IpAddr>>,
    keys: Mutex<Keys>,
    /// The key and control server this device was given and has not joined with yet (its library may still be on its way).
    pending: Mutex<Option<(String, String)>>,
    interfaces_read: Mutex<Option<SystemTime>>,
}

impl Net {
    fn overlay_dir(&self) -> Result<PathBuf> {
        Ok(tracked_node(&self.node, Source::Network)?.dir.join("tailnet"))
    }

    /// Only the person's own session on the device that founded the pool sets up the tailnet or hands out keys to it.
    pub(crate) fn overlay_founder(&self, node: &crate::node::Node, holder: &crate::identity::Holder) -> Result<()> {
        let person = node.boards.get(&holder.board).and_then(|h| h.names.get(&holder.name)).is_some_and(|i| i.person);
        let founder = node.members.get(&self.me.fingerprint()).is_some_and(|d| d.by == "found");
        if person && founder {
            return Ok(());
        }
        Err(Error::Denied("only the person of the device that founded the pool sets up Tailscale".into()))
    }

    /// Put this device on the tailnet with `key` (empty when it already is), at `control` (empty for Tailscale's own server).
    pub(crate) fn overlay_join(self: &Arc<Net>, key: &str, control: &str) -> Result<Value> {
        if !key.is_empty() {
            *locked(&self.overlay.pending)? = Some((key.to_string(), control.to_string()));
        }
        let started = self.overlay_start(key, control);
        if started.is_ok() {
            locked(&self.overlay.pending)?.take();
        }
        let mut node = tracked_node(&self.node, Source::Network)?;
        node.facts.tailnet_error = started.as_ref().err().map(ToString::to_string).unwrap_or_default();
        drop(node);
        started
    }

    fn overlay_start(self: &Arc<Net>, key: &str, control: &str) -> Result<Value> {
        let _changing = locked(&self.overlay.changing)?;
        if !(control.is_empty() || loopback(control)) {
            return Err(Error::Denied("only Tailscale's own control server is used".into()));
        }
        if let Some(running) = locked(&self.overlay.running)?.as_ref() {
            return Ok(json!({"address": running.address.to_string()}));
        }
        let (dir, name) = {
            let n = tracked_node(&self.node, Source::Network)?;
            if !n.members.is_active(&self.me.fingerprint()) || n.members.gov().is_none() {
                return Err(Error::Denied("this device is not in a pool yet".into()));
            }
            (n.dir.join("tailnet"), n.own_name())
        };
        std::fs::create_dir_all(&dir)?;
        self.overlay_interfaces(&dir);
        let tail = Tail::start(&library(&dir)?, &dir.join("node"), &name, control, key)?;
        let began = Instant::now();
        let address: IpAddr = loop {
            let status = tail.status()?;
            if let Some(address) = status["addresses"][0].as_str().filter(|_| status["state"] == "Running").and_then(|a| a.parse().ok()) {
                break address;
            }
            if began.elapsed() > JOIN_FOR || self.stop.load(std::sync::atomic::Ordering::SeqCst) {
                return Err(Error::Invalid(format!("Tailscale did not sign this device in (it stayed {})", status["state"])));
            }
            std::thread::sleep(Duration::from_millis(100));
        };
        let listener = Arc::new(tail.listen(self.port)?);
        let tail = Arc::new(tail);
        write_atomic(&dir.join("config.json"), &serde_json::to_vec(&json!({"control": control}))?)?;
        if let Ok(bytes) = std::fs::read(dir.join("peers.json")) {
            locked(&self.overlay.peers)?.extend(serde_json::from_slice::<BTreeMap<String, IpAddr>>(&bytes).unwrap_or_default());
        }
        let (net, accepting, who) = (Arc::downgrade(self), listener.clone(), tail.clone());
        std::thread::Builder::new().name("tail-listener".into()).spawn(move || accept(&net, &who, &accepting))?;
        *locked(&self.overlay.running)? = Some(Running { tail, listener, address });
        tracked_node(&self.node, Source::Network)?.facts.tailnet = Some(address.to_string());
        Ok(json!({"address": address.to_string()}))
    }

    /// Stop the tailnet node; the connections it carries end.
    pub(crate) fn overlay_stop(&self) {
        // taken first: a hello holds the node's lock while it reads `running`, so `running` is let go before the node is locked
        let stopped = self.overlay.running.lock().ok().and_then(|mut r| r.take());
        if let Some(running) = stopped {
            running.listener.close();
        }
        if let Ok(mut node) = tracked_node(&self.node, Source::Network) {
            node.facts.tailnet = None;
        }
    }

    /// Keep the tailnet node as the pool says: a device in no pool leaves the tailnet and forgets its node, one that has joined
    /// before starts it again, and Android's list of network interfaces is handed on when it changes.
    pub(crate) fn overlay_tick(self: &Arc<Net>) {
        let Ok(dir) = self.overlay_dir() else { return };
        let pending = self.overlay.pending.lock().ok().and_then(|p| p.clone());
        let config = std::fs::read(dir.join("config.json")).ok();
        if config.is_none() && pending.is_none() {
            return;
        }
        let me = self.me.fingerprint();
        if tracked_node(&self.node, Source::Network).is_ok_and(|n| n.members.gov().is_none() || !n.members.is_active(&me)) {
            self.overlay_stop();
            if let Ok(mut peers) = self.overlay.peers.lock() {
                peers.clear();
            }
            for file in ["config.json", "peers.json"] {
                let _ = std::fs::remove_file(dir.join(file));
            }
            let _ = std::fs::remove_dir_all(dir.join("node"));
            if let Ok(mut pending) = self.overlay.pending.lock() {
                pending.take();
            }
            return;
        }
        self.overlay_interfaces(&dir);
        if self.overlay.running.lock().is_ok_and(|r| r.is_none()) {
            let stored = || config.and_then(|c| serde_json::from_slice::<Value>(&c).ok()?["control"].as_str().map(str::to_string));
            let (key, control) = pending.unwrap_or_else(|| (String::new(), stored().unwrap_or_default()));
            let net = self.clone();
            let _ = std::thread::Builder::new().name("tail-start".into()).spawn(move || net.overlay_join(&key, &control));
        }
    }

    fn overlay_interfaces(&self, dir: &Path) {
        let file = dir.join("interfaces.json");
        let Ok(changed) = std::fs::metadata(&file).and_then(|m| m.modified()) else { return };
        let Ok(mut read) = self.overlay.interfaces_read.lock() else { return };
        if *read == Some(changed) {
            return;
        }
        let set = library(dir).and_then(|at| crate::tail::set_interfaces(&at, &std::fs::read_to_string(&file)?));
        if set.is_ok() {
            *read = Some(changed);
        }
    }

    /// The tailnet address `fp` said it has.
    pub(crate) fn overlay_address(&self, fp: &str) -> Option<IpAddr> {
        self.overlay.peers.lock().ok()?.get(fp).copied()
    }

    /// What a member's hello says about tailnet addresses: its own (`tail`), and those of others it knows (`tails`), which are
    /// only taken for a member this device has none for. A wrong one reaches a device whose certificate does not match.
    pub(crate) fn overlay_learn(&self, node: &crate::node::Node, from: &str, hello: &Value) {
        if node.members.is_guest(from) {
            return;
        }
        let dir = node.dir.join("tailnet");
        let read = |v: &Value| v.as_str().and_then(|a| a.parse::<IpAddr>().ok()).filter(|a| on_tailnet(*a));
        let own = read(&hello["tail"]).map(|a| (from.to_string(), a));
        let others: Vec<(String, IpAddr)> = hello["tails"].as_object().into_iter().flatten().filter_map(|(f, a)| Some((f.clone(), read(a)?))).collect();
        let mine = self.me.fingerprint();
        let others: Vec<_> = others.into_iter().filter(|(f, _)| *f != mine && node.members.is_active(f)).collect();
        let Ok(mut peers) = self.overlay.peers.lock() else { return };
        let before = peers.clone();
        for (fp, address) in others {
            if fp == from {
                peers.insert(fp, address);
            } else {
                peers.entry(fp).or_insert(address);
            }
        }
        if let Some((fp, address)) = own {
            peers.insert(fp, address);
        }
        if *peers != before && std::fs::create_dir_all(&dir).is_ok() {
            let _ = serde_json::to_vec(&*peers).map(|bytes| write_atomic(&dir.join("peers.json"), &bytes));
        }
    }

    /// This device's tailnet address, to say in a hello.
    pub(crate) fn overlay_own(&self) -> Option<String> {
        self.overlay.running.lock().ok()?.as_ref().map(|r| r.address.to_string())
    }

    /// The tailnet addresses a member is told: this device's and those it has learned of active members.
    pub(crate) fn overlay_known(&self, node: &crate::node::Node) -> Value {
        let mut known: BTreeMap<String, String> = self.overlay.peers.lock().map(|p| p.iter().filter(|(f, _)| node.members.is_active(f)).map(|(f, a)| (f.clone(), a.to_string())).collect()).unwrap_or_default();
        if let Some(own) = self.overlay_own() {
            known.insert(self.me.fingerprint(), own);
        }
        json!(known)
    }

    /// What the founder's app has to do: the devices asking for a key, and the tailnet addresses of members no longer in the pool,
    /// whose devices it deletes from the tailnet.
    pub(crate) fn overlay_status(&self, node: &crate::node::Node) -> Value {
        let wanted: Vec<String> = self.overlay.keys.lock().map(|k| k.wanted(Instant::now()).filter(|f| node.members.is_active(f)).cloned().collect()).unwrap_or_default();
        let peers = self.overlay.peers.lock().map(|p| p.clone()).unwrap_or_default();
        let held: BTreeSet<IpAddr> = peers.iter().filter(|(f, _)| node.members.is_active(f)).map(|(_, a)| *a).collect();
        let gone: Vec<String> = peers.iter().filter(|(f, a)| !node.members.is_active(f) && !held.contains(a)).map(|(_, a)| a.to_string()).collect();
        let held: Vec<String> = held.iter().map(ToString::to_string).collect();
        json!({"tailnet_wanted": wanted, "tailnet_gone": gone, "tailnet_held": held})
    }

    /// The key the founder's app made for the device `fp`, which this device admitted; or why there is none.
    pub(crate) fn overlay_give(&self, node: &mut crate::node::Node, fp: &str, key: &str, control: &str, why: &str) -> Result<Value> {
        node.facts.tailnet_error = why.to_string();
        if key.is_empty() {
            return Ok(json!({}));
        }
        if !node.members.is_active(fp) || !locked(&self.overlay.keys)?.give(fp, key, control, Instant::now()) {
            return Err(Error::Denied("no device admitted here is asking for a key under that fingerprint".into()));
        }
        Ok(json!({}))
    }

    /// A device has just proved the join code: a founder that is on the tailnet says so in its grant and will give it a key.
    pub(crate) fn overlay_admitted(&self, node: &crate::node::Node, fp: &str, grant: &mut Value) {
        let founder = node.members.get(&self.me.fingerprint()).is_some_and(|d| d.by == "found");
        if !node.members.is_guest(fp) && founder && node.dir.join("tailnet").join("config.json").is_file() {
            if let Ok(mut keys) = self.overlay.keys.lock() {
                keys.admit(fp);
                grant["tailnet"] = json!(true);
            }
        }
    }

    /// The answer to a member that asks for its key: the key once, else whether one is still coming.
    pub(crate) fn overlay_key(&self, node: &crate::node::Node, fp: &str) -> Value {
        let asked = self.overlay.keys.lock().ok().and_then(|mut k| k.ask(fp, node.members.is_active(fp) && !node.members.is_guest(fp), Instant::now()));
        match asked {
            Some(Some((key, control))) => json!({"key": key, "control": control, "tails": self.overlay_known(node), "tail": self.overlay_own()}),
            coming => json!({"wait": coming.is_some()}),
        }
    }

    /// After a join whose grant says the founder is on the tailnet: ask it for this device's key, without making the join wait.
    pub(crate) fn overlay_ask(&self, founder: &str, addr: SocketAddr, grant: &Value) {
        let (true, Some(net)) = (grant["tailnet"] == true, self.this.get().and_then(Weak::upgrade)) else { return };
        let founder = founder.to_string();
        let _ = std::thread::Builder::new().name("tail-key".into()).spawn(move || {
            let began = Instant::now();
            while began.elapsed() < ASK_FOR && !net.stop.load(std::sync::atomic::Ordering::SeqCst) {
                let answer = net.reach(&founder, Some(addr), false).and_then(|(mut c, _)| c.call(&json!({"op": "tail_key"})));
                if let Ok(answer) = answer {
                    if let Some(key) = answer["key"].as_str() {
                        if let Ok(node) = tracked_node(&net.node, Source::Network) {
                            net.overlay_learn(&node, &founder, &answer);
                        }
                        let _ = net.overlay_join(key, answer["control"].as_str().unwrap_or(""));
                        return;
                    }
                    if answer["wait"] != true {
                        return;
                    }
                }
                std::thread::sleep(Duration::from_millis(500));
            }
        });
    }

    /// A connection to the member `fp` with its certificate pinned: directly at `addr`, else over the tailnet. The address it was
    /// reached at is returned with it.
    pub(crate) fn reach(&self, fp: &str, addr: Option<SocketAddr>, long: bool) -> Result<(PeerClient, IpAddr)> {
        let direct = addr.map(|at| PeerClient::connect_as(&self.me, at, Some(fp), long).map(|c| (c, at.ip())));
        let failed = match direct {
            Some(Ok(reached)) => return Ok(reached),
            Some(Err(failed)) => Some(failed),
            None => None,
        };
        let over = self.overlay.running.lock().ok().and_then(|r| r.as_ref().map(|r| r.tail.clone())).zip(self.overlay_address(fp));
        let Some((tail, ip)) = over else {
            return Err(failed.unwrap_or_else(|| Error::Invalid("this device has no address for it".into())));
        };
        let port = addr.map_or(self.port, |a| a.port());
        let carried = tail.dial(&SocketAddr::new(ip, port).to_string(), DIAL_FOR)
            .and_then(|stream| PeerClient::over_tcp(&self.me, bridge(stream)?, Some(fp), long));
        match carried {
            Ok(client) => Ok((client, ip)),
            Err(over) => Err(failed.unwrap_or(over)),
        }
    }
}

/// Serve the connections that arrive over the tailnet as the listener serves the others, with the caller's tailnet address.
fn accept(net: &Weak<Net>, tail: &Tail, listener: &TailListener) {
    while let Ok(stream) = listener.accept() {
        let Some(net) = net.upgrade() else { return };
        let Some(ip) = tail.caller(&stream).ok().and_then(|c| c["address"].as_str().and_then(|a| a.parse::<SocketAddr>().ok())).map(|a| a.ip()) else { continue };
        let Ok(tcp) = bridge(stream) else { continue };
        let tcp = Arc::new(tcp);
        let Some(place) = net.places.enter_yielding(ip, &tcp) else { continue };
        let _ = std::thread::Builder::new().name("peer".into()).spawn(move || {
            let _ = peer::serve(&net, tcp, place, ip);
        });
    }
}

/// A socket of this process that carries `stream`, so that TLS, deadlines and hang-ups work on it as on any other connection. The
/// pair is made over loopback and only our own end is accepted.
fn bridge(stream: TailStream) -> Result<TcpStream> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    let near = TcpStream::connect(listener.local_addr()?)?;
    let far = loop {
        let (far, from) = listener.accept()?;
        if from == near.local_addr()? {
            break far;
        }
    };
    let stream = Arc::new(stream);
    let (mut out, inbound) = (far.try_clone()?, stream.clone());
    std::thread::Builder::new().name("tail-in".into()).spawn(move || {
        let _ = io::copy(&mut &*inbound, &mut out);
        let _ = out.shutdown(Shutdown::Write);
    })?;
    let mut from_here = far;
    std::thread::Builder::new().name("tail-out".into()).spawn(move || {
        let mut buffer = [0; 16 * 1024];
        while let Ok(n @ 1..) = from_here.read(&mut buffer) {
            if (&mut &*stream).write_all(&buffer[..n]).is_err() {
                break;
            }
        }
        stream.close();
        let _ = from_here.shutdown(Shutdown::Both);
    })?;
    Ok(near)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_key_is_made_only_for_a_device_that_asks_and_is_handed_over_only_while_fresh() {
        let (mut keys, start) = (Keys::default(), Instant::now());
        assert_eq!(keys.ask("b", true, start), None, "a device that was not admitted");
        keys.admit("b");
        assert!(!keys.give("b", "k", "", start), "it has not asked");
        assert_eq!(keys.ask("b", true, start), Some(None));
        assert_eq!(keys.wanted(start).collect::<Vec<_>>(), ["b"]);
        assert!(keys.give("b", "k1", "", start));
        assert!(!keys.give("b", "k2", "", start), "one key waits at a time");
        let late = start + FRESH + Duration::from_secs(1);
        assert_eq!(keys.ask("b", true, late), Some(None), "a key that waited is dropped, to be made after a new check");
        assert!(keys.give("b", "k3", "c", late));
        assert_eq!(keys.ask("b", true, late), Some(Some(("k3".into(), "c".into()))));
        assert_eq!(keys.ask("b", true, late), None, "handed over once");
    }

    #[test]
    fn a_device_put_out_of_the_pool_collects_no_key() {
        let (mut keys, now) = (Keys::default(), Instant::now());
        keys.admit("b");
        assert_eq!(keys.ask("b", true, now), Some(None));
        assert!(keys.give("b", "k", "", now));
        assert_eq!(keys.ask("b", false, now), None);
        assert_eq!(keys.ask("b", true, now), None);
    }
}
