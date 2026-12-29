//! A member that cannot dial another reaches it over the node's own Tailscale node, and a removed or departed one does not. Run by
//! `tests/test_tail_nodes.py`, which builds the library and starts the control server on loopback.

mod kit;

use kit::netkit::*;
use serde_json::json;

fn given(name: &str) -> String {
    std::env::var(name).unwrap_or_else(|_| panic!("{name} names what tests/test_tail_nodes.py built"))
}

#[test]
#[ignore = "needs the Tailscale library and a control server: tests/test_tail_nodes.py"]
fn a_member_that_cannot_be_dialed_is_reached_over_the_tailnet_until_it_is_removed() {
    let library = std::path::PathBuf::from(given("POOLHOUSE_TEST_TAIL_LIBRARY"));
    let (control, key) = (given("POOLHOUSE_TEST_TAIL_CONTROL"), given("POOLHOUSE_TEST_TAIL_KEY"));
    let (a, b) = (device(), device());
    for d in [&a, &b] {
        std::fs::create_dir_all(d.dir.path().join("tailnet")).unwrap();
        std::fs::copy(&library, d.dir.path().join("tailnet").join(library.file_name().unwrap())).unwrap();
    }
    a.found_if_unfounded();
    a.ok("tail_join", "", &a.token, json!({"key": key, "control": control}));
    // no key leaves the founder for anything but a join it accepted, and none of another session's asking
    let other = a.session("demo", "helper").1;
    assert_eq!(a.call("tail_join", "", &other, json!({"key": key, "control": control}))["ok"], false);
    assert_eq!(a.call("tail_give", "", &a.token, json!({"fingerprint": b.fp(), "key": key, "control": control}))["ok"], false);
    assert_eq!(a.call("tail_join", "", &a.token, json!({"key": key, "control": "https://control.example"}))["ok"], false);
    let code = a.ok("add_device", "", &a.token, json!({}))["code"].clone();
    b.ok("join_pool", "", &b.token, json!({"host": "127.0.0.1", "port": a.net.port, "passphrase": code}));
    kit::govnode::grant(&b, "demo", &b.token, &[]);
    a.share_demo(&b);
    b.share_demo(&a);
    // the joiner's only sign-in is the join: the founder gives its admitted fingerprint one key
    eventually("the joiner to ask for its key", 30, || a.status()["tailnet_wanted"] == json!([b.fp()]));
    a.ok("tail_give", "", &a.token, json!({"fingerprint": b.fp(), "key": key, "control": control}));
    assert_eq!(a.call("tail_give", "", &a.token, json!({"fingerprint": b.fp(), "key": key, "control": control}))["ok"], false);
    // everything b holds, from the start of each log
    let held = |text: &str| {
        let all = b.ok("read", "demo", &b.token, json!({"since": {}, "limit": 1000}));
        all["entries"].as_array().unwrap().iter().any(|e| e["kind"] == "message" && e["fields"]["body"] == text)
    };
    eventually("the joiner to be on the tailnet", 60, || b.status()["tailnet"].is_string());

    let writer = a.session("demo", "writer").1;
    a.say("demo", &writer, "while a can be dialed");
    b.net.sync_once(true).unwrap();
    assert!(held("while a can be dialed"), "the direct path: {}", b.status());

    // a's own port at a loopback address nothing has: b cannot dial it
    b.node.lock().unwrap().facts.set_addr(&a.fp(), &format!("127.0.0.2:{}", a.net.port)).unwrap();
    a.say("demo", &writer, "while a cannot be dialed");
    let began = std::time::Instant::now();
    while !held("while a cannot be dialed") {
        assert!(began.elapsed().as_secs() < 45, "b did not reach a over the tailnet: {}", b.status());
        b.net.sync_once(true).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(200));
    }

    a.ok("member_remove", "", &a.token, json!({"fingerprint": b.fp()}));
    assert_eq!(a.status()["tailnet_gone"], json!([b.status()["tailnet"]]), "the founder is told which device to delete");
    a.say("demo", &writer, "after the removal");
    assert_eq!(b.net.sync_once(true).unwrap(), 0, "{}", b.status());
    assert!(!held("after the removal"));

    b.ok("pool_leave", "", &b.token, json!({}));
    let _ = b.net.sync_once(true);
    assert!(b.status()["tailnet"].is_null(), "{}", b.status());
    assert!(!b.dir.path().join("tailnet").join("node").exists());
}
