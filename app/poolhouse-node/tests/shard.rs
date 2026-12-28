//! Test shards between two real devices of one pool (TLS on loopback, no multicast): who may send,
//! what is refused, the lease, and cancellation. The interpreter is a shell stub
//! that answers the version probe and plays the executor, so no Python is needed.

#![cfg(unix)]

mod kit;

use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::Once;

use kit::netkit::*;
use poolhouse_node::cert::Identity;
use poolhouse_node::error::Error;
use poolhouse_node::fsutil::{hex, sha256_hex};
use poolhouse_node::peer::PeerClient;
use poolhouse_node::shard::consent::Places;
use serde_json::{json, Value};
use tempfile::TempDir;

const STUB: &str = r#"#!/bin/sh
if [ "$1" = "-c" ]; then echo "${STUB_VERSION:-3.13}"; exit 0; fi
if [ "$1" = "-E" ] && [ "$2" = "-c" ] && [ -z "$5" ]; then echo asked >> "$(dirname "$0")/fence-asked"; [ -e "$(dirname "$0")/no-fence" ] && { echo "the fence cannot be applied here"; exit 3; }; exit 0; fi
dir="$5"
tier=$(sed -n 's/.*"tier":"\([a-z]*\)".*/\1/p' "$dir/spec.json")
case "$tier" in
  all) printf '{"state":"done","exit":0,"seen":"%s%s","files":{}}' "${CLAUDECODE-unset}" "${PYTHONPATH-unset}" > "$dir/result.json" ;;
  slow) sleep 300 & kid=$!; echo "$kid" > "$dir/grandchild.pid"; echo $$ > "$dir/executor.pid"; read -r _; kill "$kid" 2>/dev/null; wait "$kid" 2>/dev/null; exit 130 ;;
  gate) printf '{"state":"done","exit":0,"files":{}}' > "$dir/result.json.part"; echo $$ > "$dir/executor.pid"; sleep 300 & kid=$!; read -r _; kill "$kid" 2>/dev/null; wait "$kid" 2>/dev/null; exit 130 ;;
  *) echo "the executor stub stops here" ;;
esac
"#;

static MARKER: Once = Once::new();

struct Rig {
    a: Dev,
    b: Dev,
    tools: TempDir,
}

impl Rig {
    fn python(&self) -> String {
        self.tools.path().join("python").to_string_lossy().into_owned()
    }

    fn source(&self) -> String {
        self.tools.path().join("source").to_string_lossy().into_owned()
    }

    /// Ask `b` something as `a`'s session.
    fn call(&self, op: &str, args: Value) -> Value {
        self.a.call("shard_call", "", &self.a.token, json!({"device": self.b.fp(), "op": op, "args": args}))
    }

    fn ok(&self, op: &str, args: Value) -> Value {
        let r = self.call(op, args);
        assert_eq!(r["ok"], true, "{op}: {r}");
        r["result"].clone()
    }

    fn code(&self, op: &str, args: Value) -> String {
        let r = self.call(op, args);
        assert_eq!(r["ok"], false, "{op} should be refused: {r}");
        r["error"]["code"].as_str().unwrap().to_string()
    }

    /// Upload ``tree`` in chunks and start it.
    fn run(&self, id: &str, tree: &[u8], tier: &str, files: &[&str], seconds: u64) -> Value {
        for (i, chunk) in tree.chunks(100).enumerate() {
            self.ok("shard_put", json!({"id": id, "offset": i * 100, "data": hex(chunk)}));
        }
        self.call("shard_start", json!({"id": id, "tree_sha256": sha256_hex(tree), "size": tree.len(), "tier": tier, "files": files, "timeout_s": seconds}))
    }

    fn state(&self, id: &str) -> Value {
        self.ok("shard_status", json!({"id": id}))
    }

    fn wait_for(&self, id: &str, want: &str) -> Value {
        let mut last = Value::Null;
        eventually(&format!("shard {id} reaches {want}"), 30, || {
            last = self.state(id);
            last["state"] == want
        });
        last
    }
}

fn id(n: u8) -> String {
    format!("{n:02x}").repeat(16)
}

fn rig() -> Rig {
    MARKER.call_once(|| {
        // SAFETY: set once before any test thread reads it; every test in this file starts here.
        unsafe {
            std::env::set_var("CLAUDECODE", "1");
            std::env::set_var("PYTHONPATH", "/definitely/not/the/trees");
        }
    });
    let tools = tempfile::tempdir().unwrap();
    std::fs::write(tools.path().join("python"), STUB).unwrap();
    std::fs::set_permissions(tools.path().join("python"), std::fs::Permissions::from_mode(0o755)).unwrap();
    let executor = tools.path().join("source/poolhouse/fleet");
    std::fs::create_dir_all(&executor).unwrap();
    std::fs::write(executor.join("shard_exec.py"), "# the stub never reads this\n").unwrap();
    let (a, b) = (device(), device());
    a.join_with_code(&b);
    for dev in [&a, &b] {
        // what the process that started the node says: the stub interpreter and checkout, and that it boxes (the stub stands for a fenced run)
        dev.node.lock().unwrap().shard_places = Places {
            python: tools.path().join("python").to_string_lossy().into_owned(),
            source: tools.path().join("source").to_string_lossy().into_owned(),
        };
    }
    Rig { a, b, tools }
}

fn dead(pid: i32) -> bool {
    // SAFETY: signal 0 only asks whether the process exists.
    unsafe { libc::kill(pid, 0) != 0 }
}

fn pid_in(dir: &Path, name: &str) -> i32 {
    let path: PathBuf = dir.join(name);
    eventually(&format!("{name} is written"), 20, || std::fs::read_to_string(&path).is_ok_and(|t| t.trim().parse::<i32>().is_ok()));
    std::fs::read_to_string(path).unwrap().trim().parse().unwrap()
}

fn job_dir(rig: &Rig, id: &str) -> PathBuf {
    rig.b.dir.path().join("shards").join(id)
}

fn stranger_client(rig: &Rig, who: &Identity) -> PeerClient {
    PeerClient::connect(who, rig.b.addr(), Some(&rig.b.fp())).unwrap()
}

// -- consent ------------------------------------------------------------------

#[test]
fn a_vouched_member_is_taken_with_nothing_turned_on() {
    let rig = rig();
    let caps = rig.ok("shard_caps", json!({}));
    assert_eq!((caps["allowed"].clone(), caps["accepts"].clone()), (json!(true), json!(true)), "a member a person vouched for is taken by default: {caps}");
    rig.ok("shard_put", json!({"id": id(1), "offset": 0, "data": "00"}));
    assert!(job_dir(&rig, &id(1)).exists(), "the upload of a taken member is kept");
    let held = rig.b.ok("shard_consent", "", "", json!({}));
    assert_eq!((held["mode"].clone(), held["python"].clone(), held["accepts"].clone()), (json!("on"), json!(rig.python()), json!([rig.a.fp()])));
}

#[test]
fn a_node_started_with_no_python_says_so_and_nothing_a_session_sends_names_one() {
    let rig = rig();
    rig.b.node.lock().unwrap().shard_places = Places { python: String::new(), source: String::new() };
    let caps = rig.ok("shard_caps", json!({}));
    assert_eq!((caps["allowed"].clone(), caps["accepts"].clone()), (json!(true), json!(false)), "{caps}");
    assert!(caps["reason"].as_str().unwrap().contains("started with no Python 3.13"), "{caps}");
    for params in [json!({"python": rig.python()}), json!({"source": rig.source()}), json!({"mode": "on", "python": rig.python(), "source": rig.source()})] {
        let asked = rig.b.call("shard_consent", "", &rig.b.token, params.clone());
        assert_eq!(asked["ok"], false, "a session cannot name the interpreter or the checkout that run a received tree: {asked}");
    }
    assert_eq!(rig.b.ok("shard_consent", "", "", json!({}))["python"], "", "and nothing was taken from it");
}

#[test]
fn turning_a_device_off_is_audited_by_a_registered_session_and_stops_the_next_request() {
    let rig = rig();
    let no_token = rig.b.call("shard_consent", "", "", json!({"mode": "off"}));
    assert_eq!(no_token["error"]["code"], "denied", "{no_token}");
    assert_eq!(rig.ok("shard_caps", json!({}))["accepts"], true);
    rig.b.ok("shard_consent", "", &rig.b.token, json!({"mode": "off"}));
    let trail = rig.b.node.lock().unwrap().view("pool").unwrap();
    let said = trail.iter().find(|e| e.fields.get("event").and_then(Value::as_str) == Some("shard_consent")).expect("the pool board records it");
    assert!(said.fields["detail"].as_str().unwrap().contains("demo/"), "{:?}", said.fields);
    assert_eq!(rig.ok("shard_caps", json!({}))["accepts"], false, "off stops the next request at once");
    assert_eq!(rig.code("shard_put", json!({"id": id(1), "offset": 0, "data": "00"})), "denied");
}

#[test]
fn an_old_shard_file_reads_as_off_and_the_next_change_replaces_it() {
    let rig = rig();
    std::fs::write(rig.b.dir.path().join("shards.json"), br#"{"enabled": true, "allowed": ["x"], "python": "/bin/sh"}"#).unwrap();
    assert_eq!(rig.ok("shard_caps", json!({}))["accepts"], false, "a file of an older shape is off, never on");
    assert_eq!(rig.b.ok("shard_consent", "", "", json!({}))["mode"], "off");
    assert_eq!(rig.b.ok("shard_consent", "", &rig.b.token, json!({"mode": "on"}))["mode"], "on", "`consent on` replaces it with no migration");
    assert_eq!(rig.ok("shard_caps", json!({}))["accepts"], true);
}

#[test]
fn a_python_that_is_not_3_13_is_refused_with_what_to_do() {
    let rig = rig();
    let old = rig.tools.path().join("python312");
    std::fs::write(&old, "#!/bin/sh\necho 3.12\n").unwrap();
    std::fs::set_permissions(&old, std::fs::Permissions::from_mode(0o755)).unwrap();
    rig.b.node.lock().unwrap().shard_places.python = old.to_string_lossy().into_owned();
    let reason = rig.ok("shard_caps", json!({}))["reason"].as_str().unwrap().to_string();
    assert!(reason.contains("Python 3.13 is needed") && reason.contains("is 3.12") && reason.contains("start the node"), "{reason}");
    let gone = poolhouse_node::shard::runtime::python_version("/definitely/not/a/python").unwrap_err().to_string();
    assert!(gone.contains("Python 3.13 is missing") && gone.contains("start the node"), "{gone}");
    let none = poolhouse_node::shard::runtime::python_version("").unwrap_err().to_string();
    assert!(none.contains("no Python is set"), "{none}");
}

// -- who may ask --------------------------------------------------------------

#[test]
fn only_pool_members_reach_the_shard_ops_and_a_revoked_one_is_put_out_at_its_next_request() {
    let rig = rig();
    let stranger = kit_identity(40);
    let mut client = stranger_client(&rig, &stranger);
    for op in poolhouse_node::shard::OPS {
        assert!(matches!(client.call(&json!({"op": op, "id": id(2)})), Err(Error::Denied(_))), "{op} from a stranger");
    }
    assert!(!job_dir(&rig, &id(2)).exists());
    let c = device();
    rig.a.join_with_code(&c);
    let mut member = PeerClient::connect(&c.net.me, rig.a.addr(), Some(&rig.a.fp())).unwrap();
    let answered = member.call(&json!({"op": "shard_caps"})).unwrap();
    assert_eq!((answered["allowed"].clone(), answered["accepts"].clone()), (json!(true), json!(true)), "a member of the pool is answered, and its tests are taken: {answered}");
    rig.a.ok("member_remove", "", &rig.a.token, json!({"fingerprint": c.fp()}));
    assert!(matches!(member.call(&json!({"op": "shard_caps"})), Err(Error::Denied(_))), "revoked on the connection it already held");
}

#[test]
fn the_requester_is_the_certificate_never_a_field_of_the_request() {
    let rig = rig();
    let i = id(3);
    rig.ok("shard_put", json!({"id": i, "offset": 0, "data": "6162"}));
    let local = rig.a.call("shard_call", "", &rig.a.token, json!({"device": rig.b.fp(), "op": "shard_status", "args": {"id": i, "by": "claude-lead", "op": "shard_put"}}));
    assert_eq!(local["error"]["code"], "denied", "a caller cannot name who asks: {local}");
    let c = device();
    rig.a.join_with_code(&c);
    rig.b.know(&c);
    let mut other = PeerClient::connect(&c.net.me, rig.b.addr(), Some(&rig.b.fp())).unwrap();
    {
        assert!(other.call(&json!({"op": "shard_caps"})).is_ok(), "c is a member of b's record by now");
        let forged = other.call(&json!({"op": "shard_status", "id": i, "by": "demo/claude-lead", "requester": rig.a.fp(), "owner": rig.a.fp()}));
        assert!(matches!(forged, Err(Error::Invalid(_))), "an unknown field is refused: {forged:?}");
        let plain = other.call(&json!({"op": "shard_status", "id": i, "by": "demo/claude-lead"}));
        assert!(matches!(plain, Err(Error::Invalid(ref m)) if m.contains("no such shard")), "another member's shard does not exist for it: {plain:?}");
        let cancel = other.call(&json!({"op": "shard_cancel", "id": i}));
        assert!(matches!(cancel, Err(Error::Invalid(_))), "and cannot be cancelled by it");
    }
    assert_eq!(rig.state(&i)["state"], "uploading", "the owner still has it");
}

// -- hostile requests ---------------------------------------------------------

#[test]
fn start_refuses_every_malformed_request_and_nothing_runs() {
    let rig = rig();
    let tree = b"y".repeat(200);
    let upload = |i: u8| {
        rig.ok("shard_put", json!({"id": id(i), "offset": 0, "data": hex(&tree)}));
    };
    let base = |i: u8| json!({"id": id(i), "tree_sha256": sha256_hex(&tree), "size": 200, "tier": "all", "files": ["tests/test_a.py"], "timeout_s": 60});
    let hostile: Vec<(&str, &str, Value)> = vec![
        ("an extra field", "extra", json!("x")),
        ("an argv", "argv", json!(["rm", "-rf", "/"])),
        ("an env", "env", json!({"A": "1"})),
        ("a cwd", "cwd", json!("/")),
        ("a tier that is not listed", "tier", json!("quick")),
        ("a tier that is an option", "tier", json!("--help")),
        ("a path outside tests", "files", json!(["scripts/test"])),
        ("a parent path", "files", json!(["tests/../scripts/test.py"])),
        ("a nested path", "files", json!(["tests/sub/test_a.py"])),
        ("an absolute path", "files", json!(["/etc/passwd"])),
        ("a backslash path", "files", json!(["tests\\test_a.py"])),
        ("an option as a file", "files", json!(["--rootdir=/", "tests/test_a.py"])),
        ("a node id", "files", json!(["tests/test_a.py::test_b"])),
        ("a hidden file", "files", json!(["tests/.test_a.py"])),
        ("a repeated file", "files", json!(["tests/test_a.py", "tests/test_a.py"])),
        ("a file that is not text", "files", json!([7])),
        ("the gate with files", "tier", json!("gate")),
        ("no time limit", "timeout_s", json!(0)),
        ("a long time limit", "timeout_s", json!(99999)),
        ("a time limit that is text", "timeout_s", json!("60")),
        ("a size that is not the upload", "size", json!(201)),
        ("a huge size", "size", json!(1u64 << 40)),
        ("a digest in capitals", "tree_sha256", json!(sha256_hex(&tree).to_uppercase())),
        ("a digest that does not match", "tree_sha256", json!("0".repeat(64))),
        ("an id that is not hex", "id", json!("../../etc/passwd")),
    ];
    for (n, (what, key, value)) in hostile.into_iter().enumerate() {
        let i = 50 + n as u8;
        if key != "id" {
            upload(i);
        }
        let mut req = base(i);
        req[key] = value;
        let code = rig.code("shard_start", req);
        assert!(["invalid", "quota"].contains(&code.as_str()), "{what}: {code}");
        let after = rig.call("shard_status", json!({"id": id(i)}));
        assert!(after["ok"] == false || after["result"]["state"] == "uploading", "{what} ran something: {after}");
        let _ = rig.call("shard_cancel", json!({"id": id(i)}));
    }
    let many: Vec<String> = (0..201).map(|n| format!("tests/test_{n}.py")).collect();
    upload(9);
    assert_eq!(rig.code("shard_start", json!({"id": id(9), "tree_sha256": sha256_hex(&tree), "size": 200, "tier": "all", "files": many, "timeout_s": 60})), "invalid");
    assert!(std::fs::read_dir(rig.b.dir.path().join("shards")).unwrap().all(|e| !e.unwrap().path().join("spec.json").exists()), "no refused shard reached the executor");
}

#[test]
fn an_upload_arrives_in_order_once_and_within_its_size() {
    let rig = rig();
    let i = id(5);
    assert_eq!(rig.code("shard_put", json!({"id": i, "offset": 7, "data": "00"})), "invalid", "a tree starts at offset 0");
    rig.ok("shard_put", json!({"id": i, "offset": 0, "data": "0102"}));
    assert_eq!(rig.code("shard_put", json!({"id": i, "offset": 0, "data": "0102"})), "invalid", "a replayed chunk");
    assert_eq!(rig.code("shard_put", json!({"id": i, "offset": 5, "data": "0102"})), "invalid", "a gap");
    assert_eq!(rig.code("shard_put", json!({"id": i, "offset": 2, "data": "xyz"})), "invalid", "not hex");
    assert_eq!(rig.code("shard_put", json!({"id": i, "offset": 2, "data": ""})), "invalid", "empty");
    assert_eq!(rig.code("shard_put", json!({"id": i, "offset": 2, "data": hex(&vec![0u8; 256 * 1024 + 1])})), "invalid", "a chunk past the cap");
    assert_eq!(rig.code("shard_put", json!({"id": "../up", "offset": 0, "data": "00"})), "invalid", "a path as an id");
    assert_eq!(rig.code("shard_put", json!({"id": id(6), "offset": 0, "data": "00", "mode": "x"})), "invalid", "an unknown field");
    assert_eq!(rig.code("shard_start", json!({"id": i, "tree_sha256": sha256_hex(b"\x01\x02"), "size": 3, "tier": "all", "files": [], "timeout_s": 60})), "invalid", "start before the whole tree arrived");
    assert_eq!(rig.state(&i)["got"], 2);
    assert_eq!(rig.code("shard_cancel", json!({"id": id(77)})), "invalid");
    assert_eq!(rig.ok("shard_cancel", json!({"id": i}))["state"], "stopped");
    assert!(!job_dir(&rig, &i).exists(), "a cancelled upload is removed from the disk");
    let big = 25usize << 20;
    let mut offset = 0usize;
    let j = id(8);
    let chunk = hex(&vec![0u8; 256 * 1024]);
    while offset + 256 * 1024 <= big {
        let r = rig.call("shard_put", json!({"id": j, "offset": offset, "data": chunk}));
        if r["ok"] == false {
            assert_eq!(r["error"]["code"], "invalid");
            assert!(offset + 256 * 1024 > 24 << 20, "refused only past 24 MiB: {offset}");
            return;
        }
        offset += 256 * 1024;
    }
    panic!("a tree past 24 MiB was taken");
}

// -- running ------------------------------------------------------------------

#[test]
fn a_shard_runs_under_a_lease_with_a_clean_environment_and_its_result_comes_back() {
    let rig = rig();
    let tree = b"tree bytes".repeat(30);
    let i = id(10);
    let started = rig.run(&i, &tree, "all", &["tests/test_a.py"], 60);
    assert_eq!(started["ok"], true, "{started}");
    let done = rig.wait_for(&i, "done");
    assert_eq!(done["result"]["exit"], 0);
    assert_eq!(done["result"]["seen"], "unsetunset", "no agent marker and no PYTHONPATH reached the run");
    let sender: Value = serde_json::from_slice(&std::fs::read(job_dir(&rig, &i).join("sender.json")).expect("the run is told who sent it")).unwrap();
    assert_eq!(sender["fingerprint"], rig.a.fp(), "the sender is the certificate it showed: {sender}");
    eventually("the lease is given back", 20, || rig.b.ok("lease_list", "demo", &rig.b.token, json!({}))["leases"].as_array().unwrap().is_empty());
    let trail = rig.b.node.lock().unwrap().view("pool").unwrap();
    let events: Vec<&str> = trail.iter().filter_map(|e| e.fields.get("event").and_then(Value::as_str)).collect();
    assert!(events.contains(&"shard_start") && events.contains(&"shard_done"), "{events:?}");
    assert!(!job_dir(&rig, &i).join("tree.tgz").exists(), "the tree is deleted once the run ends");
}

#[test]
fn a_run_that_leaves_no_result_is_failed_with_the_executors_own_words() {
    let rig = rig();
    let tree = b"z".repeat(64);
    assert_eq!(rig.run(&id(11), &tree, "full", &[], 60)["ok"], true);
    let failed = rig.wait_for(&id(11), "failed");
    assert!(failed["error"].as_str().unwrap().contains("the executor stub stops here"), "{failed}");
}

#[cfg(target_os = "macos")]
#[test]
fn asking_what_a_shard_takes_again_and_again_asks_the_fence_once() {
    let rig = rig();
    for _ in 0..6 {
        assert_eq!(rig.ok("shard_caps", json!({}))["accepts"], true);
    }
    let asked = std::fs::read_to_string(rig.tools.path().join("fence-asked")).unwrap_or_default();
    assert_eq!(asked.lines().count(), 1, "the fence is asked once for what the answer depends on, not on every question: {asked:?}");
}

#[cfg(target_os = "macos")]
#[test]
fn a_mac_that_cannot_apply_the_fence_neither_advertises_nor_starts_a_run() {
    let rig = rig();
    assert_eq!(rig.ok("shard_caps", json!({}))["accepts"], true);
    std::fs::write(rig.tools.path().join("no-fence"), "").unwrap();
    // The answer is kept while what it depends on is the same: the fence module being written again asks again.
    std::fs::create_dir_all(rig.tools.path().join("source/poolhouse/isolation")).unwrap();
    std::fs::write(rig.tools.path().join("source/poolhouse/isolation/test_fence.py"), "# the fence module changed\n").unwrap();
    let caps = rig.ok("shard_caps", json!({}));
    assert_eq!(caps["accepts"], false, "{caps}");
    assert!(caps["reason"].as_str().unwrap().contains("fence"), "{caps}");
    let started = rig.run(&id(70), &b"t".repeat(64), "all", &[], 60);
    assert_eq!(started["ok"], false, "{started}");
    assert!(started["error"]["message"].as_str().unwrap().contains("fence"), "{started}");
    assert_eq!(rig.b.status()["leases"]["shards"], 0, "no slot was taken");
}

#[test]
fn at_most_two_shards_run_at_once() {
    let rig = rig();
    let tree = b"q".repeat(64);
    for n in [20, 21] {
        assert_eq!(rig.run(&id(n), &tree, "slow", &[], 600)["ok"], true);
    }
    let third = rig.run(&id(22), &tree, "slow", &[], 600);
    assert_eq!(third["error"]["code"], "quota", "{third}");
    assert_eq!(rig.ok("shard_caps", json!({}))["free"], 0);
    for n in [20, 21] {
        rig.ok("shard_cancel", json!({"id": id(n)}));
        rig.wait_for(&id(n), "stopped");
    }
    // Two cancels do not wedge the device: it takes a third shard at once, and a cancelled one no longer counts as running.
    eventually("the device has its capacity again", 20, || rig.ok("shard_caps", json!({}))["free"] == 2);
    assert_eq!(rig.run(&id(23), &tree, "slow", &[], 600)["ok"], true);
    rig.ok("shard_cancel", json!({"id": id(23)}));
    rig.wait_for(&id(23), "stopped");
}

#[test]
fn cancel_gives_the_lease_and_the_tree_back_when_the_group_is_gone() {
    let rig = rig();
    let tree = b"w".repeat(64);
    let i = id(30);
    assert_eq!(rig.run(&i, &tree, "slow", &[], 600)["ok"], true);
    let dir = job_dir(&rig, &i);
    let (executor, grandchild) = (pid_in(&dir, "executor.pid"), pid_in(&dir, "grandchild.pid"));
    assert!(!dead(executor) && !dead(grandchild));
    assert_eq!(rig.ok("shard_cancel", json!({"id": i}))["state"], "stopping");
    rig.wait_for(&i, "stopped");
    eventually("the fixture executor and its own child are gone", 30, || dead(executor) && dead(grandchild));
    eventually("the lease is given back", 20, || rig.b.ok("lease_list", "demo", &rig.b.token, json!({}))["leases"].as_array().unwrap().is_empty());
    assert!(!dir.join("tree.tgz").exists(), "the tree is deleted with it");
}

#[test]
fn pool_status_counts_the_shards_run_here_for_another_device_while_they_run() {
    let rig = rig();
    let i = id(31);
    assert_eq!(rig.run(&i, &b"w".repeat(64), "slow", &[], 600)["ok"], true);
    assert_eq!(rig.b.status()["leases"]["shards"], 1);
    assert_eq!(rig.a.status()["leases"]["shards"], 0, "the device that sent it runs none");
    rig.ok("shard_cancel", json!({"id": i}));
    rig.wait_for(&i, "stopped");
    eventually("the slots are given back", 20, || rig.b.status()["leases"]["shards"] == 0);
}

fn kit_identity(seed: u8) -> Identity {
    let dir = tempfile::tempdir().unwrap();
    poolhouse_node::cert::load_or_create(dir.path(), &kit::key(seed)).unwrap()
}

// -- who is taken -------------------------------------------------------------

/// A third device joined into b's pool, and a client of b as it.
fn member_of_b(rig: &Rig) -> (Dev, PeerClient) {
    let c = device();
    rig.b.join_with_code(&c);
    let client = PeerClient::connect(&c.net.me, rig.b.addr(), Some(&rig.b.fp())).unwrap();
    (c, client)
}

#[test]
fn a_device_that_is_turned_off_refuses_every_op_but_the_question_and_the_refusal_is_on_the_board_once_for_a_burst() {
    let rig = rig();
    let (_c, mut client) = member_of_b(&rig);
    rig.b.ok("shard_consent", "", &rig.b.token, json!({"mode": "off"}));
    let caps = client.call(&json!({"op": "shard_caps"})).unwrap();
    assert_eq!((caps["accepts"].clone(), caps["allowed"].clone()), (json!(false), json!(false)));
    assert!(caps["reason"].as_str().unwrap().contains("turned test sharing off"), "{caps}");
    for req in [json!({"op": "shard_put", "id": id(60), "offset": 0, "data": "00"}), json!({"op": "shard_status", "id": id(60)}),
                json!({"op": "shard_cancel", "id": id(60)}), json!({"op": "shard_start", "id": id(60)}), json!({"op": "shard_put"})] {
        assert!(matches!(client.call(&req), Err(Error::Denied(_))), "{req}");
    }
    assert!(!job_dir(&rig, &id(60)).exists());
    let trail = rig.b.node.lock().unwrap().view("pool").unwrap();
    let refused = trail.iter().filter(|e| e.fields.get("event").and_then(Value::as_str) == Some("shard_refused")).count();
    assert_eq!(refused, 1, "one entry for a burst");
}

#[test]
fn turning_a_device_off_ends_the_runs_that_are_going() {
    let rig = rig();
    let tree = b"w".repeat(64);
    assert_eq!(rig.run(&id(62), &tree, "slow", &[], 600)["ok"], true);
    let dir = job_dir(&rig, &id(62));
    let (executor, child) = (pid_in(&dir, "executor.pid"), pid_in(&dir, "grandchild.pid"));
    rig.b.ok("shard_consent", "", &rig.b.token, json!({"mode": "off"}));
    eventually("the run of the device that is no longer taken is ended", 30, || dead(executor) && dead(child));
    assert_eq!(rig.code("shard_status", json!({"id": id(62)})), "denied");
}

#[test]
fn putting_a_member_out_of_the_pool_ends_its_tests_at_once() {
    let rig = rig();
    let (c, mut client) = member_of_b(&rig);
    assert_eq!(client.call(&json!({"op": "shard_status", "id": id(61)})).map_err(|e| e.code()), Err("invalid"), "a member is taken: it only lacks that shard");
    assert_eq!(rig.b.ok("shard_consent", "", "", json!({}))["accepts"].as_array().unwrap().len(), 2);
    rig.b.ok("member_remove", "", &rig.b.token, json!({"fingerprint": c.fp()}));
    assert_eq!(rig.b.ok("shard_consent", "", "", json!({}))["accepts"], json!([rig.a.fp()]), "only the device still in the pool is taken");
    assert!(client.call(&json!({"op": "shard_caps"})).is_err(), "and the removed one is refused at its next request");
}
