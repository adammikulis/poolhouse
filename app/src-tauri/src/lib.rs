//! The app on a phone: the same pages as on a computer, those of the computer the phone is linked to, reached over the
//! phone's pinned, signed connection (`poolhouse-phone`). The computer's own window is `main.rs`. The phone is also a node of its
//! own (`phone_node`), the same node a computer runs.

#[cfg(mobile)]
mod phone_node;

#[cfg(mobile)]
#[tauri::command]
fn node_status<R: tauri::Runtime>(app: tauri::AppHandle<R>) -> Result<serde_json::Value, String> {
    phone_node::status(&phone_node::state_dir(&app)?)
}

#[cfg(mobile)]
#[tauri::mobile_entry_point]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_poolhouse_phone::init())
        .invoke_handler(tauri::generate_handler![node_status])
        .setup(|app| {
            phone_node::start(&phone_node::state_dir(app.handle())?)?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("the app could not start");
}
