//! The phone's node: the same node as the computer's (`poolhouse_node::cli`, which `poolhouse-node run` is too), run on a thread of the app's own process.
//! A phone has no second program to start for it (an app may run only what its package carries, and Android may end a child process whenever it likes), so
//! the node serves its socket inside the app, in the app's private files, until the app's process ends. The app's foreground service (`NodeService`,
//! `app/android/phone`) starts it and keeps the process alive, so it runs with no page open. Its key is the one Android Keystore unwraps for the service.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::OnceLock;

use poolhouse_node::device::{Custody, Supplied};

/// The file of the state root that says the person turned the node off (`NodeSwitch` of the Kotlin half writes it).
pub const OFF: &str = "node-off";

/// The state root of the phone's Poolhouse (`<the app's files>/home/.poolhouse`), once the Kotlin half named it.
static ROOT: OnceLock<PathBuf> = OnceLock::new();
/// Whether this process serves the node.
static SERVING: AtomicBool = AtomicBool::new(false);
/// Whether the node is up or coming up, as the Kotlin half told the app's own process: its page asks a daemon only then.
static UP: AtomicBool = AtomicBool::new(false);

/// Where this phone keeps its state, or `None` until the app's Kotlin half named it.
pub fn root() -> Option<&'static Path> {
    ROOT.get().map(PathBuf::as_path)
}

/// Name the state root for this process, and say when the node is up there. The app's screens ask the daemon there; the node runs in a
/// process of its own.
pub fn place(root: &Path, up: bool) {
    let _ = ROOT.set(root.to_path_buf());
    if up {
        UP.store(true, Ordering::SeqCst);
    }
}

/// Whether the node is up or coming up: false while a phone in no pool has not had its node turned on.
pub fn up() -> bool {
    UP.load(Ordering::SeqCst)
}

/// Serve the node of the state root ``root`` with ``seed`` as its key, on a thread of its own, once for this process. It listens on the local
/// network and calls out on it as a computer in a pool does (`--lan`), so this phone can hear pools, join one and be reached by its members; it
/// joins none by itself (`--no-project`).
pub fn start(root: &Path, seed: [u8; 32]) -> Result<(), String> {
    let state = root.join("node");
    std::fs::create_dir_all(&state).map_err(|e| e.to_string())?;
    place(root, true);
    if SERVING.swap(true, Ordering::SeqCst) {
        return Ok(()); // the service was started again in the same process: its node is still running
    }
    let args: Vec<String> = ["run", "--state", &state.display().to_string(), "--lan", "--no-project"].iter().map(ToString::to_string).collect();
    std::thread::Builder::new()
        .name("poolhouse-node".into())
        .spawn(move || poolhouse_node::cli::serve_with_key(&args, Supplied { seed, custody: Custody::Keystore }))
        .map(drop)
        .map_err(|e| {
            SERVING.store(false, Ordering::SeqCst);
            e.to_string()
        })
}

/// `NodeLibrary.start` of the app's Kotlin half: empty when the node was started, else why not.
#[cfg(target_os = "android")]
#[no_mangle]
pub extern "system" fn Java_app_poolhouse_phone_bridge_NodeLibrary_start<'local>(
    mut env: jni::JNIEnv<'local>, _library: jni::objects::JObject<'local>, root: jni::objects::JString<'local>, seed: jni::objects::JByteArray<'local>,
) -> jni::sys::jstring {
    let started = (|| {
        let root: String = env.get_string(&root).map_err(|e| e.to_string())?.into();
        let seed: [u8; 32] = env.convert_byte_array(&seed).map_err(|e| e.to_string())?.try_into().map_err(|_| "the node's key is 32 bytes".to_string())?;
        start(Path::new(&root), seed)
    })();
    env.new_string(started.err().unwrap_or_default()).map(jni::objects::JString::into_raw).unwrap_or(std::ptr::null_mut())
}

/// `NodeLibrary.place` of the app's Kotlin half.
#[cfg(target_os = "android")]
#[no_mangle]
pub extern "system" fn Java_app_poolhouse_phone_bridge_NodeLibrary_place<'local>(
    mut env: jni::JNIEnv<'local>, _library: jni::objects::JObject<'local>, root: jni::objects::JString<'local>, up: jni::sys::jboolean,
) {
    if let Ok(root) = env.get_string(&root).map(String::from) {
        place(Path::new(&root), up != 0);
    }
}

/// `NodeLibrary.inPool` of the app's Kotlin half: false for a pool that cannot be read, which the node says when the app is opened.
#[cfg(target_os = "android")]
#[no_mangle]
pub extern "system" fn Java_app_poolhouse_phone_bridge_NodeLibrary_inPool<'local>(
    mut env: jni::JNIEnv<'local>, _library: jni::objects::JObject<'local>, root: jni::objects::JString<'local>,
) -> jni::sys::jboolean {
    let member = env.get_string(&root).map(String::from).is_ok_and(|root| {
        poolhouse_node::membership::active_member(&Path::new(&root).join("node")).unwrap_or_else(|error| {
            eprintln!("the phone's pool could not be read: {error}");
            false
        })
    });
    jni::sys::jboolean::from(member)
}
