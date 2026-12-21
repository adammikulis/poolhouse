//! Files that only their owner can read, written so a crash leaves the old or the new content.

use std::fs::OpenOptions;
use std::io::Write;
use std::path::Path;

use sha2::{Digest, Sha256};

use crate::error::Result;

pub use crate::sys::{private_dir, sync_dir};

/// Replace ``path`` with ``bytes`` through a synced temporary file only the owner can read.
pub fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    let tmp = path.with_extension("tmp");
    let mut file = crate::sys::private_file(OpenOptions::new().write(true).create(true).truncate(true)).open(&tmp)?;
    file.write_all(bytes)?;
    file.sync_all()?;
    drop(file);
    crate::sys::replace_file(&tmp, path)?;
    if let Some(parent) = path.parent() {
        sync_dir(parent)?;
    }
    Ok(())
}

/// Lower-case hex of ``bytes``.
pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// The bytes of a hex string, or None.
pub fn unhex(text: &str) -> Option<Vec<u8>> {
    if text.len() % 2 != 0 || !text.is_ascii() {
        return None;
    }
    (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).ok()).collect()
}

/// SHA-256 of ``data`` as hex.
pub fn sha256_hex(data: &[u8]) -> String {
    hex(&Sha256::digest(data))
}

/// ``n`` random bytes as hex.
pub fn random_hex(n: usize) -> Result<String> {
    let mut bytes = vec![0u8; n];
    getrandom::fill(&mut bytes).map_err(|e| std::io::Error::other(e.to_string()))?;
    Ok(hex(&bytes))
}

/// Give the file ``from`` the name ``to`` in the directory ``dir``, only when nothing has that name, and leave it with that one name. Linux and Android do it as one
/// step (`renameat2` without replacing), which Android requires: an app may not make a hard link. Elsewhere it is a link and then the removal of the old name.
#[cfg(unix)]
pub fn publish_new(dir: &std::fs::File, from: &std::ffi::CStr, to: &std::ffi::CStr) -> std::io::Result<()> {
    use std::os::fd::AsRawFd;
    #[cfg(any(target_os = "linux", target_os = "android"))]
    {
        const RENAME_NOREPLACE: libc::c_uint = 1;
        // SAFETY: both names are NUL-terminated and the directory descriptor is open for the call; the flag makes the call refuse an existing target.
        let rc = unsafe { libc::syscall(libc::SYS_renameat2, dir.as_raw_fd(), from.as_ptr(), dir.as_raw_fd(), to.as_ptr(), RENAME_NOREPLACE) };
        if rc != 0 {
            return Err(std::io::Error::last_os_error());
        }
        Ok(())
    }
    #[cfg(not(any(target_os = "linux", target_os = "android")))]
    {
        // SAFETY: both names are NUL-terminated and the directory descriptor is open for the call; linkat refuses an existing target.
        if unsafe { libc::linkat(dir.as_raw_fd(), from.as_ptr(), dir.as_raw_fd(), to.as_ptr(), 0) } != 0 {
            return Err(std::io::Error::last_os_error());
        }
        // SAFETY: the old name is inside the same open directory.
        if unsafe { libc::unlinkat(dir.as_raw_fd(), from.as_ptr(), 0) } != 0 {
            return Err(std::io::Error::last_os_error());
        }
        Ok(())
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::publish_new;
    use std::ffi::CString;
    use std::os::unix::fs::MetadataExt;

    #[test]
    fn a_new_name_is_given_once_and_the_file_keeps_that_one_name() {
        let dir = tempfile::tempdir().unwrap();
        let folder = std::fs::File::open(dir.path()).unwrap();
        std::fs::write(dir.path().join("a.pending"), b"first").unwrap();
        publish_new(&folder, &CString::new("a.pending").unwrap(), &CString::new("a").unwrap()).unwrap();
        assert!(!dir.path().join("a.pending").exists());
        assert_eq!(std::fs::read(dir.path().join("a")).unwrap(), b"first");
        assert_eq!(std::fs::metadata(dir.path().join("a")).unwrap().nlink(), 1);
        std::fs::write(dir.path().join("a.pending"), b"second").unwrap();
        let refused = publish_new(&folder, &CString::new("a.pending").unwrap(), &CString::new("a").unwrap()).unwrap_err();
        assert_eq!(refused.kind(), std::io::ErrorKind::AlreadyExists);
        assert_eq!(std::fs::read(dir.path().join("a")).unwrap(), b"first");
    }
}
