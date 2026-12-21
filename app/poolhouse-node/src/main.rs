//! `poolhouse-node run --state DIR` serves the node; `status` talks to a running one.
//!
//! The network is off unless `--listen ADDR` names where to listen, or `--lan` says to listen on
//! every interface and beacon on the multicast group (ports 7447 and 7448). `--beacon-bind ADDR` turns
//! the beacon on, `--beacon-send ADDR` (repeatable) says where to send it (the multicast
//! group in production, a peer in tests), `--advertise IP` the address it carries,
//! `--allow-loopback` lets a test advertise loopback. A node on a network swaps pool records and boards with its members every
//! 20 seconds (`net::SYNC_EVERY`); `--sync-ms N` sets another interval. When another program holds the port `--lan` names, the node takes
//! a spare one (7460 to 7469; `--spare-port N`, repeatable, names others for `--listen`). A network or phone listener that cannot start
//! is reported (`node.log`, and `pool_status` `listen_error` for the network) and the node still serves this device's own programs.
//!
//! Nobody is asked for the first person key or the first phone (`poolhouse_node::presence`): there is no option that makes the node
//! put a question to a person.
//!
//! With the beacon on, the device finds a pool without a key or a code: it takes the project of
//! the repository it runs in (`--project-dir DIR`, else the working directory; `--project NAME`
//! names one instead; `--no-project` turns this off), and while it is in no pool joins an `open` pool
//! of that project it hears. It never makes a pool by itself: founding one is asked for by a command.

use std::io::{BufRead, Read};
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::time::Duration;

use poolhouse_node::beacon::{BeaconConfig, GROUP};
use poolhouse_node::client::Client;
use poolhouse_node::device::{Custody, Supplied};
use poolhouse_node::fsutil::unhex;
use poolhouse_node::net::{Net, NetConfig, SYNC_EVERY};
use poolhouse_node::own;
use poolhouse_node::projectid;
use poolhouse_node::server::Server;
use serde_json::json;

/// What `--lan` stands for: listen on every interface and beacon to the multicast group.
const LAN_LISTEN: &str = "0.0.0.0:7447";
const LAN_BEACON_PORT: u16 = 7448;
/// Where `--lan` listens when another program holds `LAN_LISTEN`'s port. `node_join.SPARE_PORTS` names the same ones.
const LAN_SPARE_PORTS: std::ops::RangeInclusive<u16> = 7460..=7469;

fn state_dir(args: &[String]) -> PathBuf {
    match flag(args, "--state") {
        Some(dir) => PathBuf::from(dir),
        None => poolhouse_node::sys::home_dir().join(".poolhouse").join("node"),
    }
}

fn flag<'a>(args: &'a [String], name: &str) -> Option<&'a str> {
    args.iter().position(|a| a == name).and_then(|i| args.get(i + 1)).map(String::as_str)
}

fn addr(text: &str) -> Result<SocketAddr, String> {
    text.parse::<SocketAddr>().map_err(|e| format!("{text}: {e}"))
}

fn beacon_config(args: &[String], bind: &str) -> Result<BeaconConfig, String> {
    let mut send_to = args.windows(2).filter(|w| w[0] == "--beacon-send").map(|w| addr(&w[1])).collect::<Result<Vec<_>, _>>()?;
    if send_to.is_empty() && lan(args) {
        send_to.push(SocketAddr::from((GROUP, LAN_BEACON_PORT)));
    }
    let advertise = flag(args, "--advertise").map(|a| a.parse::<IpAddr>().map_err(|e| e.to_string())).transpose()?;
    let interface = flag(args, "--multicast-if").map(|a| a.parse::<Ipv4Addr>().map_err(|e| format!("--multicast-if: {e}"))).transpose()?;
    Ok(BeaconConfig {
        bind: addr(bind)?, send_to, advertise, interval: Duration::from_millis(500), allow_loopback: args.iter().any(|a| a == "--allow-loopback"),
        interface, broadcast: lan(args),
    })
}

/// The project key: the named project, else that of the repository around the directory; None
/// outside a repository when none is named.
fn project_key(args: &[String]) -> Result<Option<String>, String> {
    if let Some(key) = flag(args, own::PROJECT_KEY) {
        return projectid::valid_key(key).then(|| Some(key.to_string())).ok_or_else(|| format!("{}: 16 hex digits", own::PROJECT_KEY));
    }
    let over = flag(args, "--project");
    let dir = flag(args, "--project-dir").map(PathBuf::from).or_else(|| std::env::current_dir().ok()).unwrap_or_default();
    match projectid::project_of(&dir, over) {
        Ok(key) => Ok(Some(key)),
        Err(_) if over.is_none() => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

fn lan(args: &[String]) -> bool {
    args.iter().any(|a| a == "--lan")
}

fn net_config(args: &[String]) -> Result<Option<NetConfig>, String> {
    let Some(listen) = flag(args, "--listen").or(lan(args).then_some(LAN_LISTEN)) else { return Ok(None) };
    let beacon_bind = format!("0.0.0.0:{LAN_BEACON_PORT}");
    let beacon = flag(args, "--beacon-bind").or(lan(args).then_some(beacon_bind.as_str())).map(|b| beacon_config(args, b)).transpose()?;
    let sync_every = flag(args, "--sync-ms").map(|n| n.parse::<u64>().map(Duration::from_millis).map_err(|e| e.to_string())).transpose()?.or(Some(SYNC_EVERY));
    let project = if beacon.is_some() && !args.iter().any(|a| a == "--no-project") { project_key(args)? } else { None };
    let loopback_is_segment = args.iter().any(|a| a == "--allow-loopback");
    let mut spare_ports = args.windows(2).filter(|w| w[0] == "--spare-port")
        .map(|w| w[1].parse::<u16>().map_err(|e| format!("--spare-port {}: {e}", w[1]))).collect::<Result<Vec<_>, _>>()?;
    // An address the caller named with `--listen` is the only one tried, unless `--spare-port` names others.
    if flag(args, "--listen").is_none() {
        spare_ports.extend(LAN_SPARE_PORTS);
    }
    Ok(Some(NetConfig { listen: addr(listen)?, beacon, sync_every, project, loopback_is_segment, spare_ports }))
}

/// The build this node advertises: `--build-id`, `--build-seq`, `--wire-version` and `--pinned` over the environment.
fn set_build(node: &mut poolhouse_node::node::Node, args: &[String]) -> Result<(), String> {
    let number = |name: &str| flag(args, name).map(|n| n.parse::<u64>().map_err(|e| format!("{name}: {e}"))).transpose();
    if let Some(id) = flag(args, "--build-id") {
        node.build.id = id.chars().take(64).collect();
    }
    if let Some(seq) = number("--build-seq")? {
        node.build.seq = seq;
    }
    if let Some(wire) = number("--wire-version")? {
        node.build.wire = u32::try_from(wire).map_err(|e| e.to_string())?;
    }
    node.build.pinned |= args.iter().any(|a| a == "--pinned");
    Ok(())
}

/// The interpreter and checkout chosen by the process starting this node for received tests.
fn set_shard_places(node: &mut poolhouse_node::node::Node, args: &[String]) {
    let word = |name: &str| flag(args, name).map(|v| v.chars().take(500).collect::<String>()).unwrap_or_default();
    node.shard_places = poolhouse_node::shard::consent::Places { python: word("--shard-python"), repo: word("--shard-repo") };
}

/// Where the node listens for phones: `--phone ADDR`, else the address `phone.json` in the state directory holds (a person's command
/// writes it); None when neither names one.
fn phone_listen(state: &Path, args: &[String]) -> Result<Option<SocketAddr>, String> {
    if let Some(a) = flag(args, "--phone") {
        return addr(a).map(Some);
    }
    match std::fs::read(state.join("phone.json")) {
        Ok(bytes) => {
            let listen = serde_json::from_slice::<serde_json::Value>(&bytes).ok().and_then(|v| v["listen"].as_str().map(str::to_string));
            listen.ok_or_else(|| "phone.json names no listen address".to_string()).and_then(|a| addr(&a)).map(Some)
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(format!("phone.json: {e}")),
    }
}

/// The key the node was told to run as: one line of 64 hex digits on standard input when ``--key-stdin`` is given, with where it is
/// kept (``--key-custody keystore|passphrase``, default keystore). Whatever starts the node gives it; nothing the node writes holds it.
fn supplied_key(args: &[String]) -> Result<Option<Supplied>, String> {
    if !args.iter().any(|a| a == "--key-stdin") {
        return Ok(None);
    }
    let custody = flag(args, "--key-custody").map_or(Some(Custody::Keystore), Custody::parse).filter(|c| *c != Custody::File)
        .ok_or("--key-custody is keystore or passphrase")?;
    let mut line = String::new();
    std::io::stdin().lock().take(130).read_line(&mut line).map_err(|e| format!("the key on standard input: {e}"))?;
    let seed: [u8; 32] = unhex(line.trim()).and_then(|b| b.try_into().ok()).ok_or("standard input did not hold a key: 64 hex digits and a newline")?;
    no_core_dumps().map_err(|e| format!("cannot disable core dumps: {e}"))?;
    Ok(Some(Supplied { seed, custody }))
}

/// A node that holds a key it was given leaves no core file behind, which would hold the key.
fn no_core_dumps() -> std::io::Result<()> {
    #[cfg(unix)]
    {
        let none = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        // SAFETY: setrlimit reads the one plain-data struct it is given.
        if unsafe { libc::setrlimit(libc::RLIMIT_CORE, &none) } != 0 {
            return Err(std::io::Error::last_os_error());
        }
        let mut actual = none;
        // SAFETY: getrlimit writes the one plain-data struct it is given.
        if unsafe { libc::getrlimit(libc::RLIMIT_CORE, &mut actual) } != 0 {
            return Err(std::io::Error::last_os_error());
        }
        if actual.rlim_cur != 0 || actual.rlim_max != 0 {
            return Err(std::io::Error::other("core dump limit remains nonzero"));
        }
    }
    Ok(())
}

/// Protect Linux node memory before reading any key or authority state. This does not protect mutable installation files.
#[cfg(target_os = "linux")]
fn protect_process() -> std::io::Result<()> {
    let zero: libc::c_ulong = 0;
    // SAFETY: these prctl operations take only integer arguments and no pointers.
    if unsafe { libc::prctl(libc::PR_SET_DUMPABLE, zero, zero, zero, zero) } != 0 {
        return Err(std::io::Error::last_os_error());
    }
    // SAFETY: PR_GET_DUMPABLE takes no additional arguments or pointers.
    let dumpable = unsafe { libc::prctl(libc::PR_GET_DUMPABLE, zero, zero, zero, zero) };
    if dumpable < 0 {
        return Err(std::io::Error::last_os_error());
    }
    if dumpable != 0 {
        return Err(std::io::Error::other("process remains dumpable"));
    }
    no_core_dumps()
}

fn run(state: &Path, args: &[String]) -> Result<(), String> {
    let config = net_config(args)?;
    let phone = phone_listen(state, args)?;
    let mut server = Server::bind_with(state, supplied_key(args)?.as_ref()).map_err(|e| e.to_string())?;
    let shared = server.node();
    set_build(&mut *shared.lock().map_err(|e| e.to_string())?, args)?;
    set_shard_places(&mut *shared.lock().map_err(|e| e.to_string())?, args);
    if let Some(listen) = phone {
        shared.lock().map_err(|e| e.to_string())?.pusher = Box::new(poolhouse_node::phone::push::Web::start(state));
        if let Err(e) = poolhouse_node::phone::http::start(shared.clone(), listen) {
            eprintln!("poolhouse-node: no phone can connect, this device still serves its own programs: {listen}: {e}");
        }
    }
    if let Some(config) = config {
        match Net::start(server.node(), config) {
            Ok(net) => server = server.attach(net),
            Err(e) => {
                eprintln!("poolhouse-node: the network is off, this device still serves its own programs: {e}");
                shared.lock().map_err(|e| e.to_string())?.facts.listen_error = e.to_string();
            }
        }
    }
    server.serve().map_err(|e| e.to_string())
}

/// Spawn a bundled node that macOS judges as its starter again as its own program (`poolhouse_node::own`). Where that cannot
/// be done the node says why and serves as it is.
#[cfg(target_os = "macos")]
fn own_identity(state: &Path, args: &[String]) {
    let Ok(exe) = std::env::current_exe() else { return };
    let me = i64::from(std::process::id());
    let responsible = i64::from(own::responsible_pid(std::process::id() as libc::pid_t));
    let served = matches!(args.first().map(String::as_str), Some("run" | "probe"));
    if !served || !own::wanted(&exe.to_string_lossy(), args, responsible, me) {
        return;
    }
    let mut args = args.to_vec();
    // the new image works in another directory, so a relative state directory is made absolute first
    if let Some(at) = args.iter().position(|a| a == "--state").map(|i| i + 1).filter(|i| *i < args.len()) {
        args[at] = std::path::absolute(&args[at]).map_or_else(|_| args[at].clone(), |p| p.to_string_lossy().into_owned());
    }
    let project = args.first().is_some_and(|a| a == "run").then(|| project_key(&args).ok().flatten()).flatten();
    let error = own::spawn_in_place(&exe, &own::handed_over(&args, project.as_deref()), state);
    eprintln!("poolhouse-node: macOS still judges this node as the program that started it: {error}");
}

/// `probe`: the local-network check (`poolhouse_node::probe`); its JSON line goes to `--out FILE` when given (a bundled app
/// has no terminal), else to stdout.
fn probe(args: &[String]) -> Result<String, String> {
    let seconds = flag(args, "--seconds").map(|n| n.parse::<u64>().map_err(|e| format!("--seconds: {e}"))).transpose()?.unwrap_or(10);
    let members = poolhouse_node::probe::members(args)?;
    let found = poolhouse_node::probe::run(seconds, &members).map_err(|e| e.to_string());
    match (flag(args, "--out"), found) {
        (Some(file), found) => {
            let text = found.unwrap_or_else(|e| json!({"error": e})).to_string();
            std::fs::write(file, text).map(|_| String::new()).map_err(|e| e.to_string())
        }
        (None, found) => found.map(|v| v.to_string()),
    }
}

fn main() -> ExitCode {
    #[cfg(target_os = "linux")]
    if let Err(error) = protect_process() {
        eprintln!("poolhouse-node: cannot protect process memory: {error}");
        return ExitCode::FAILURE;
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    let state = state_dir(&args);
    #[cfg(target_os = "macos")]
    own_identity(&state, &args);
    let result = match args.first().map(String::as_str) {
        Some("run") => run(&state, &args).map(|_| String::new()),
        Some("status") => Client::connect(&state).and_then(|mut c| c.call("status", "", "", json!({}))).map(|v| v.to_string()).map_err(|e| e.to_string()),
        Some("probe") => probe(&args),
        _ => {
            eprintln!("usage: poolhouse-node run|status|probe [--state DIR] [--listen ADDR ...] [--seconds N] [--out FILE]");
            return ExitCode::from(2);
        }
    };
    match result {
        Ok(text) => {
            if !text.is_empty() {
                println!("{text}");
            }
            ExitCode::SUCCESS
        }
        Err(e) => {
            eprintln!("poolhouse-node: {e}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    #[test]
    fn a_node_that_holds_a_given_key_cannot_write_a_core_file() {
        const CHILD: &str = "POOLHOUSE_CORE_LIMIT_TEST_CHILD";
        if std::env::var_os(CHILD).is_none() {
            let status = std::process::Command::new(std::env::current_exe().unwrap())
                .args(["--exact", "tests::a_node_that_holds_a_given_key_cannot_write_a_core_file"])
                .env(CHILD, "1").status().unwrap();
            assert!(status.success());
            return;
        }
        super::no_core_dumps().unwrap();
        let mut now = libc::rlimit { rlim_cur: 1, rlim_max: 1 };
        // SAFETY: getrlimit writes the one plain-data struct it is given.
        assert_eq!(unsafe { libc::getrlimit(libc::RLIMIT_CORE, &mut now) }, 0);
        assert_eq!((now.rlim_cur, now.rlim_max), (0, 0));
    }
}
