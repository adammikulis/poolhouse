//! Declares the phone's commands (each gets an `allow-` permission) and where its Kotlin half is.
const COMMANDS: &[&str] = &[
    "state", "link", "confirm", "unlink", "request", "cancel",
    "node_state", "set_node", "read_code", "models", "download", "stop_download", "use_model", "delete_model", "chat", "stop_chat",
];

fn main() {
    tauri_plugin::Builder::new(COMMANDS).android_path("../android/phone").build();
}
