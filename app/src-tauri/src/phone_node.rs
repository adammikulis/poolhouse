//! The phone's node: the same node as the computer's (`poolhouse_node::cli`, which `poolhouse-node run` is too), run on a thread of the app's own process.
//! A phone has no second program to start (an app may run only what its package carries, and Android may end a child process whenever it likes), so the
//! node serves its socket inside the app, in the app's private files, until the app's process ends. What a computer does with the node, the phone does.

use std::path::{Path, PathBuf};

use serde_json::Value;
use tauri::{AppHandle, Manager, Runtime};

/// Where the node keeps its state: a folder of the app's own private files.
pub fn state_dir<R: Runtime>(app: &AppHandle<R>) -> Result<PathBuf, String> {
    app.path().app_data_dir().map(|dir| dir.join("node")).map_err(|e| e.to_string())
}

/// Serve the node of ``state`` on a thread of its own. Its network stays off, as a computer's node does until a pool is founded or joined.
pub fn start(state: &Path) -> std::io::Result<()> {
    std::fs::create_dir_all(state)?;
    let args = vec!["run".to_string(), "--state".to_string(), state.display().to_string()];
    std::thread::Builder::new().name("poolhouse-node".into()).spawn(move || {
        let _ = poolhouse_node::cli::command(&args);
    })?;
    Ok(())
}

/// What the node says of this device's pools, as `pool_status` answers it (the same answer a computer's pool page is made from).
pub fn status(state: &Path) -> Result<Value, String> {
    let mut client = poolhouse_node::client::Client::connect(state).map_err(|e| e.to_string())?;
    client.call("pool_status", "", "", serde_json::json!({})).map_err(|e| e.to_string())
}
