//! A pool this build cannot read is set aside, so the device starts in no pool and its person can make or join one again with no file to
//! delete by hand. Set aside means moved, whole and unchanged, out of `pools/`; nothing of it is read again, converted or removed.
//!
//! Only content does that: a saved file that does not parse or verify, or a charter of another version. A file that cannot be read for an
//! input, output or permission error, a file that is missing, and several pools side by side still stop the node, with nothing moved.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};
use serde_json::json;

use crate::error::{Error, Result};
use crate::fsutil::{private_dir, write_atomic};
use crate::membership::{held_pools, Pool};
use crate::node::Node;

/// Where a pool that was set aside is kept, beside `pools/`.
pub const KEPT: &str = "pools-set-aside";
/// What was set aside and whether the device board says so yet.
const NOTICE: &str = "set-aside.json";

#[derive(Serialize, Deserialize)]
struct Notice {
    pool: String,
    kept: String,
    why: String,
    recorded: bool,
}

fn notice(root: &Path) -> Result<Option<Notice>> {
    match std::fs::read(root.join(NOTICE)) {
        Ok(bytes) => serde_json::from_slice(&bytes).map(Some).map_err(|e| Error::Damaged(format!("{NOTICE} unreadable: {e}"))),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.into()),
    }
}

/// The one pool held, when every file of it can be read: what a refusal of it then says is about their content.
fn readable_pool(root: &Path) -> Result<Option<PathBuf>> {
    let mut held = held_pools(root)?;
    let (Some(dir), true) = (held.pop(), held.is_empty()) else { return Ok(None) };
    for file in std::iter::once("charter.json").chain(crate::gov::pool::POOL_FILES) {
        match std::fs::read(dir.join(file)) {
            Ok(_) => {}
            Err(e) if e.kind() == std::io::ErrorKind::NotFound && file == "refused.json" => {}
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(e.into()),
        }
    }
    Ok(Some(dir))
}

/// The pool of ``root``, after setting aside one whose content does not parse or verify.
pub(crate) fn load(root: &Path) -> Result<Pool> {
    let refused = match Pool::load(root) {
        Err(e @ (Error::Damaged(_) | Error::Invalid(_))) => e,
        other => return other,
    };
    let Some(dir) = readable_pool(root)? else { return Err(refused) };
    let pool = dir.file_name().unwrap_or_default().to_string_lossy().into_owned();
    let kept = format!("{KEPT}/{pool}-{}", crate::poolops::wall_ms());
    private_dir(&root.join(KEPT))?;
    // said before the move, so a node stopped between the two still tells of it
    let said = Notice { pool, kept: kept.clone(), why: refused.to_string().chars().take(200).collect(), recorded: false };
    write_atomic(&root.join(NOTICE), &serde_json::to_vec(&said)?)?;
    std::fs::rename(&dir, root.join(&kept))?;
    Pool::load(root)
}

impl Node {
    /// Put on the device board, once, that a pool was set aside and why.
    pub(crate) fn record_set_aside(&mut self) -> Result<()> {
        let Some(mut said) = notice(&self.dir)?.filter(|n| !n.recorded) else { return Ok(()) };
        self.record_event("pool.set_aside", &said.pool, &format!("kept in {}: {}", said.kept, said.why))?;
        said.recorded = true;
        write_atomic(&self.dir.join(NOTICE), &serde_json::to_vec(&said)?)
    }

    /// What a person is told while this device is in no pool because one was set aside; empty otherwise.
    pub(crate) fn set_aside_say(&self) -> serde_json::Value {
        match notice(&self.dir) {
            Ok(Some(said)) if self.members.is_unfounded() => json!(format!(
                "This device's pool could not be read by this version of Poolhouse. It was set aside, unchanged, in {}. \
                 Make a pool again, or join one, then add your devices again.", self.dir.join(&said.kept).display())),
            _ => json!(""),
        }
    }
}
