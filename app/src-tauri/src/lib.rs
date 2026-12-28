//! The app on a phone. The phone is a node of its own (`phone_node`, the same node a computer runs) with its own daemon (the Python in the
//! app's package), and its page is this app's: the computer's own components, whose `/ui/` requests that daemon answers (`phone_page`). A
//! phone linked to a computer shows that computer's pages too, over the phone's pinned, signed connection (`poolhouse-phone`). The
//! computer's own window is `main.rs`.

#[cfg(mobile)]
#[allow(dead_code)]
mod identity;
#[cfg(mobile)]
#[allow(dead_code)]
mod launch;
#[cfg(mobile)]
#[allow(dead_code)]
mod origin;
#[cfg(mobile)]
mod phone_node;
#[cfg(mobile)]
mod phone_page;

#[cfg(mobile)]
mod commands {
    use std::collections::BTreeMap;
    use std::sync::{OnceLock, PoisonError};

    use base64::{engine::general_purpose::STANDARD, Engine};
    use tauri::ipc::Channel;
    use tauri::{Runtime, WebviewWindow};

    use crate::{phone_node, phone_page};

    fn daemon() -> Result<&'static phone_page::Daemon, String> {
        static DAEMON: OnceLock<phone_page::Daemon> = OnceLock::new();
        let root = phone_node::root().ok_or(phone_page::STARTING)?;
        if root.join(phone_node::OFF).exists() || !phone_node::up() {
            return Err(phone_page::OFF.into());
        }
        Ok(DAEMON.get_or_init(|| phone_page::Daemon::new(root.join("traind"))))
    }

    /// The daemon answers only the app's own page: a linked computer's page gets nothing of this phone.
    fn own<R: Runtime>(window: &WebviewWindow<R>) -> Result<(), String> {
        match window.url() {
            Ok(url) if phone_page::own_page(&url) => Ok(()),
            _ => Err("This page may not ask that of the phone.".into()),
        }
    }

    /// A `fetch()` of the app's own page for `/ui/`: the status and headers at once, then the body over `channel` as it arrives.
    #[tauri::command]
    pub async fn node_fetch<R: Runtime>(
        window: WebviewWindow<R>, id: String, method: String, path: String, headers: BTreeMap<String, String>, body: String,
        channel: Channel<serde_json::Value>,
    ) -> Result<serde_json::Value, String> {
        own(&window)?;
        let body = STANDARD.decode(body).map_err(|e| e.to_string())?;
        let (daemon, answer) = tauri::async_runtime::spawn_blocking(move || {
            phone_page::waiting(phone_page::PATIENCE, || {
                let daemon = daemon()?;
                Ok((daemon, daemon.ask(&method, &path, &headers, &body)?))
            })
        })
        .await
        .map_err(|e| e.to_string())??;
        daemon.running.lock().unwrap_or_else(PoisonError::into_inner).insert(id.clone(), answer.connection);
        let head = serde_json::json!({ "status": answer.status, "headers": answer.headers });
        let body = answer.body;
        std::thread::spawn(move || {
            phone_page::relay(daemon, &id, body, |part| {
                let _ = channel.send(part);
            })
        });
        Ok(head)
    }

    #[tauri::command]
    pub fn node_cancel<R: Runtime>(window: WebviewWindow<R>, id: String) -> Result<(), String> {
        own(&window)?;
        phone_page::cancel(daemon()?, &id);
        Ok(())
    }
}

#[cfg(mobile)]
#[tauri::mobile_entry_point]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_poolhouse_phone::init())
        .invoke_handler(tauri::generate_handler![commands::node_fetch, commands::node_cancel])
        .run(tauri::generate_context!())
        .expect("the app could not start");
}
