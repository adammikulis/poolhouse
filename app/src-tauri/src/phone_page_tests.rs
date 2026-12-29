use super::{own_page, relay, served, waiting, Daemon, STARTING};
use base64::{engine::general_purpose::STANDARD, Engine};
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::net::TcpListener;
use std::sync::{Arc, Mutex};
use std::time::Duration;

#[test]
fn only_the_apps_own_page_and_the_page_routes_are_passed_on() {
    for own in ["http://tauri.localhost/", "http://tauri.localhost/index.html#pool"] {
        assert!(own_page(&tauri::Url::parse(own).unwrap()), "{own}");
    }
    for other in ["http://computer.localhost/ui/", "https://example.com/", "http://tauri.localhost:9/", "file:///sdcard/x"] {
        assert!(!own_page(&tauri::Url::parse(other).unwrap()), "{other}");
    }
    assert!(served("GET", "/ui/pool") && served("POST", "/ui/pool/join") && served("DELETE", "/ui/pool"));
    for (method, path) in [("GET", "/health"), ("GET", "/ui/../jobs"), ("GET", "/ui/a b"), ("GET", "/ui/x\r\nCookie: a"), ("TRACE", "/ui/pool")] {
        assert!(!served(method, path), "{method} {path:?}");
    }
}

#[test]
fn a_request_waits_while_the_daemon_is_starting_and_no_longer_than_its_patience() {
    let mut turns = 0;
    let done = waiting(Duration::from_secs(10), || {
        turns += 1;
        if turns < 3 { Err(STARTING.into()) } else { Ok(turns) }
    });
    assert_eq!(done, Ok(3));
    assert_eq!(waiting(Duration::ZERO, || Err::<(), _>(STARTING.to_string())), Err(STARTING.to_string()));
    let mut asked = 0;
    let refused = waiting(Duration::from_secs(10), || {
        asked += 1;
        Err::<(), _>("refused".to_string())
    });
    assert_eq!((refused, asked), (Err("refused".to_string()), 1), "only a daemon that is starting is asked again");
}

/// A daemon's records in `root`, whose port another program holds: it answers in the right shape and can prove nothing.
fn taken_port(name: &str) -> (std::path::PathBuf, Arc<Mutex<Vec<String>>>) {
    let root = std::env::temp_dir().join(format!("poolhouse-phone-page-{name}-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&root);
    std::fs::create_dir_all(root.join("launch")).unwrap();
    let listener = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = listener.local_addr().unwrap().port();
    let heard = Arc::new(Mutex::new(Vec::new()));
    let told = heard.clone();
    std::thread::spawn(move || {
        for stream in listener.incoming() {
            let Ok(mut stream) = stream else { return };
            let mut request = [0u8; 4096];
            let read = stream.read(&mut request).unwrap_or(0);
            told.lock().unwrap().push(String::from_utf8_lossy(&request[..read]).to_string());
            // a stand-in for another program on the port: the right shape, no proof
            let _ = stream.write_all(b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\":true,\"ticket\":\"t\"}");
        }
    });
    for (name, content) in [("launch/secret.json", format!(r#"{{"version":1,"secret":"launchsecret","port":{port}}}"#)), ("app-identity", "5a".repeat(32))] {
        std::fs::write(root.join(name), content).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(root.join(name), std::fs::Permissions::from_mode(0o600)).unwrap();
        }
    }
    (root, heard)
}

#[test]
fn a_program_that_took_the_daemons_port_is_not_given_the_session_the_app_holds() {
    let (root, heard) = taken_port("held");
    let daemon = Daemon::new(root.clone());
    *daemon.held() = Some("kept-session".into());
    assert_eq!(daemon.ask("GET", "/ui/pool", &BTreeMap::new(), b"").err().as_deref(), Some(STARTING));
    let heard = heard.lock().unwrap().join("\n");
    assert!(heard.starts_with("GET /health ") && !heard.contains("kept-session"), "{heard}");
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn a_listener_that_cannot_prove_itself_is_given_neither_the_secret_nor_a_body() {
    let (root, heard) = taken_port("fresh");
    let daemon = Daemon::new(root.clone());
    let refused = daemon.ask("POST", "/ui/pool/join", &BTreeMap::new(), br#"{"code":"SECRET-CODE"}"#).err();
    assert_eq!(refused.as_deref(), Some(STARTING));
    let heard = heard.lock().unwrap().join("\n");
    assert!(heard.starts_with("GET /health "), "{heard}");
    assert!(!heard.contains("launchsecret") && !heard.contains("SECRET-CODE"), "{heard}");
    let _ = std::fs::remove_dir_all(&root);
}

#[test]
fn the_phone_page_is_answered_by_a_named_daemon() {
    // tests/test_phone_page.py names a real test daemon and reads what the page would be given.
    let Some(root) = std::env::var_os("DEV_TEST_PHONE_ROOT") else { return };
    let daemon = Daemon::new(root.into());
    let headers = BTreeMap::from([("cookie".to_string(), "poolhouse_ui=of-the-page".to_string())]);
    for turn in ["first", "second"] {
        let answer = daemon.ask("GET", "/ui/settings", &headers, b"").expect("an answer");
        let parts = Mutex::new(Vec::new());
        relay(&daemon, turn, answer.body, |part| parts.lock().unwrap().push(part));
        let parts = parts.into_inner().unwrap();
        assert_eq!(parts.last().and_then(|part| part["end"].as_bool()), Some(true));
        let body: Vec<u8> = parts.iter().filter_map(|part| part["data"].as_str()).flat_map(|data| STANDARD.decode(data).unwrap()).collect();
        let named: Vec<&String> = answer.headers.keys().collect();
        println!("{turn}={} headers={named:?} body={}", answer.status, String::from_utf8_lossy(&body));
    }
}
