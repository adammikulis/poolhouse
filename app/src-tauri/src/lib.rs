//! The app on a phone: the same pages as on a computer, those of the computer the phone is linked to, reached over the
//! phone's pinned, signed connection (`poolhouse-phone`). The computer's own window is `main.rs`.

#[cfg(mobile)]
#[tauri::mobile_entry_point]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_poolhouse_phone::init())
        .run(tauri::generate_context!())
        .expect("the app could not start");
}
