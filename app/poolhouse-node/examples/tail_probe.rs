//! One end of `tests/test_tail_nodes.py`: a process with its own Tailscale node that listens, or dials the other.
//!
//!     tail_probe <library> <state> <name> <control> <auth-key> listen|<address>

use std::io::{self, Read, Write};
use std::path::Path;
use std::time::{Duration, Instant};

use poolhouse_node::tail::Tail;
use serde_json::{json, Value};

const PORT: u16 = 7447;
const WITHIN: Duration = Duration::from_secs(60);

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let [library, state, name, control, key, role] = args.as_slice() else {
        return Err("six arguments".into());
    };
    let tail = Tail::start(Path::new(library), Path::new(state), name, control, key)?;
    let began = Instant::now();
    let status = loop {
        let status = tail.status()?;
        if status["state"] == "Running" && status["addresses"][0].is_string() {
            break status;
        }
        if began.elapsed() > WITHIN {
            return Err(format!("the node stayed {}", status["state"]).into());
        }
        std::thread::sleep(Duration::from_millis(100));
    };
    let mut heard = [0; 5];
    if role == "listen" {
        let listener = tail.listen(PORT)?;
        say(json!({"address": status["addresses"][0]}))?;
        let mut stream = listener.accept()?;
        stream.read_exact(&mut heard)?;
        let caller = tail.caller(&stream)?;
        stream.write_all(b"world")?;
        say(json!({"heard": String::from_utf8_lossy(&heard), "caller": caller["name"]}))?;
        // The connection lives until the test has seen the other end answered.
        io::stdin().read_to_end(&mut Vec::new())?;
    } else {
        // The list naming the other node can arrive a moment after a node is running.
        let mut stream = loop {
            match tail.dial(&format!("{role}:{PORT}"), Duration::from_secs(5)) {
                Ok(stream) => break stream,
                Err(error) if began.elapsed() > WITHIN => return Err(error.into()),
                Err(_) => std::thread::sleep(Duration::from_millis(200)),
            }
        };
        stream.write_all(b"hello")?;
        stream.read_exact(&mut heard)?;
        say(json!({"heard": String::from_utf8_lossy(&heard), "address": status["addresses"][0]}))?;
    }
    Ok(())
}

fn say(line: Value) -> io::Result<()> {
    let mut out = io::stdout();
    writeln!(out, "{line}")?;
    out.flush()
}
