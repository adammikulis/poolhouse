//! The model slots of the servers this device runs: how many runs hold one model at once, as the serve broker recorded each server.

use std::path::Path;

use serde_json::Value;

use super::live;

/// Whether ``model`` names the slot of one server's own lease (`serve.admission.slot_name`), which one alone holds.
pub fn of_server(model: &str) -> bool {
    model.starts_with("serve:")
}

fn unprefixed(model: &str) -> &str {
    model.strip_prefix("hf:").unwrap_or(model)
}

/// ``owner/repo`` when ``model`` names a repository and no file of it.
fn repository(model: &str) -> Option<String> {
    let text = unprefixed(model).trim_matches('/');
    let parts: Vec<&str> = text.split('/').collect();
    (parts.len() == 2 && !parts[1].ends_with(".gguf")).then(|| text.to_lowercase())
}

fn names(repo: &str, model: &str) -> bool {
    unprefixed(model).to_lowercase().replace('_', "/").contains(repo)
}

fn file(model: &str) -> String {
    Path::new(unprefixed(model)).file_name().map_or_else(String::new, |f| f.to_string_lossy().to_lowercase())
}

/// Whether two names are one model: the names `serve.matching.model_matches` takes for the same weights, either way round.
pub fn same_model(a: &str, b: &str) -> bool {
    match (repository(a), repository(b)) {
        (Some(x), Some(y)) => names(&x, b) || names(&y, a),
        (Some(x), None) => names(&x, b),
        (None, Some(y)) => names(&y, a),
        (None, None) => {
            let (x, y) = (file(a), file(b));
            !x.is_empty() && !y.is_empty() && (x.contains(&y) || y.contains(&x))
        }
    }
}

/// The model and slots of each server that is up or starting, as the broker's record says.
#[derive(Default, Debug)]
pub struct Served(Vec<(String, u64)>);

impl Served {
    /// Read ``record``, the broker's file of servers by port; a file that is not there or does not parse holds none.
    pub fn read(record: Option<&Path>) -> Served {
        let parsed: Option<Value> = record.and_then(|p| std::fs::read(p).ok()).and_then(|b| serde_json::from_slice(&b).ok());
        Served(parsed.as_ref().and_then(Value::as_object).into_iter().flat_map(|m| m.values()).filter_map(served).collect())
    }

    /// How many runs hold ``model`` at once: the most slots of a server up with it, and 1 while none says.
    pub fn slots(&self, model: &str) -> u64 {
        self.0.iter().filter(|(m, _)| same_model(m, model)).map(|(_, n)| *n).max().unwrap_or(1).max(1)
    }
}

/// The model and slots a record holds: of a server that is not an embedding server and whose process (its starter's, while it
/// starts) is there.
fn served(entry: &Value) -> Option<(String, u64)> {
    let pid = entry["pid"].as_u64().or_else(|| entry["owner_pid"].as_u64().filter(|_| entry["pending"] == true))?;
    let up = entry["embedding"] != true && live::is_alive(u32::try_from(pid).ok()?, None);
    up.then(|| (entry["model"].as_str().unwrap_or("").to_string(), entry["parallel"].as_u64().unwrap_or(1)))
}
