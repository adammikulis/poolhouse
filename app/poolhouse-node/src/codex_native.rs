//! Corroborate a native Codex session, its parent and its configured model from its own rollout record.
//!
//! The only reader of that record: Python asks the node. These account-owned records are not credentials.
//! Registration still needs the node's fresh root proof and independently checked process lineage; a request
//! supplies no parent. The Codex home is the caller's (its own `CODEX_HOME`, bound into the registration proof),
//! never the node's environment, which whoever started the node chose.

use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use chrono::{DateTime, Duration, NaiveDate, Utc};
use serde_json::Value;

use crate::error::{Error, Result};

const MAX_FILES: usize = 2048; // Bound one native day directory, never the session history.
const MAX_HEADER: u64 = 65_536; // Only session_meta is needed for parentage, never conversation contents.
const MAX_SCAN: u64 = 1_048_576; // The model is read from the record's first mebibyte at most.
const MAX_ROW: usize = 262_144; // A longer row is skipped unparsed: only `turn_context` rows are read, and they are short.

fn denied(message: &str) -> Error { Error::Denied(message.into()) }

fn uuid(text: &str) -> bool {
    text.len() == 36 && text.bytes().enumerate().all(|(i, b)| {
        if matches!(i, 8 | 13 | 18 | 23) { b == b'-' } else { b.is_ascii_digit() || (b'a'..=b'f').contains(&b) }
    })
}

fn dates(session: &str) -> Vec<NaiveDate> {
    let seconds = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs();
    let today = DateTime::<Utc>::from_timestamp(seconds.min(i64::MAX as u64) as i64, 0).expect("system time fits a date").date_naive();
    let mut anchors = vec![today];
    if session.as_bytes()[14] == b'7' { // UUIDv7 stores creation milliseconds in its first 48 bits.
        let prefix = format!("{}{}", &session[..8], &session[9..13]);
        if let Ok(ms) = i64::from_str_radix(&prefix, 16) {
            if let Some(created) = DateTime::<Utc>::from_timestamp_millis(ms) { anchors.push(created.date_naive()); }
        }
    }
    // Codex names a day folder by the LOCAL date, which is within a day of the UTC date of the same instant, whatever the zone.
    let mut out = Vec::new();
    for offset in [0, -1, 1] {
        for anchor in &anchors {
            let date = *anchor + Duration::days(offset);
            if !out.contains(&date) { out.push(date); }
        }
    }
    out
}

/// The Codex home of the caller: its own `CODEX_HOME` when it names one, else `.codex` of the account's home. The node's own
/// environment never says, because whoever started the node chose that.
fn home(caller: &str) -> Result<PathBuf> {
    if caller.is_empty() { return Ok(crate::sys::home_dir().join(".codex")); }
    let path = PathBuf::from(caller);
    if !path.is_absolute() { return Err(denied("native Codex home must be an absolute path")); }
    Ok(path)
}

/// The verified native parent, or None for an explicitly recognized native root source.
pub fn parent(codex_home: &str, session: &str) -> Result<Option<String>> {
    parent_in(&home(codex_home)?, session)
}

/// The model this thread is configured to run, claimed by the thread's own record and not verified: the last `turn_context` row in the
/// record's first mebibyte, or "" when it holds none. Rows other than that are never parsed.
pub fn model(codex_home: &str, session: &str) -> Result<String> {
    let (_, file) = find_in(&home(codex_home)?, session)?;
    Ok(configured_model(file))
}

fn parent_in(root: &Path, session: &str) -> Result<Option<String>> {
    classify(&find_in(root, session)?.0)
}

fn find_in(root: &Path, session: &str) -> Result<(Value, File)> {
    if !uuid(session) { return Err(denied("native session identifier must be a UUID")); }
    if !root.is_absolute() { return Err(denied("native Codex home must be an absolute path")); }
    let sessions = root.join("sessions");
    open_safe(root, true)?;
    open_safe(&sessions, true)?;
    let suffix = format!("-{session}.jsonl");
    let mut found = None;
    for date in dates(session) {
        let folder = sessions.join(date.format("%Y").to_string()).join(date.format("%m").to_string()).join(date.format("%d").to_string());
        match day(&folder, &suffix, session) {
            Err(Error::Io(error)) if error.kind() == std::io::ErrorKind::NotFound => continue,
            other => if let Some(record) = other? {
                if found.is_some() { return Err(denied("native session has duplicate metadata headers")); }
                found = Some(record);
            },
        }
    }
    found.ok_or_else(|| denied("native session provenance is not available"))
}

fn configured_model(file: File) -> String {
    let mut reader = BufReader::new(file.take(MAX_SCAN));
    let (mut row, mut model) = (Vec::new(), String::new());
    loop {
        row.clear();
        if !matches!((&mut reader).take(MAX_ROW as u64 + 1).read_until(b'\n', &mut row), Ok(n) if n > 0) { return model; }
        if row.len() > MAX_ROW && !row.ends_with(b"\n") { skip_row(&mut reader); continue; }
        if !row.windows(12).any(|part| part == b"turn_context") { continue; }
        let Ok(value) = serde_json::from_slice::<Value>(&row) else { continue };
        if value.get("type").and_then(Value::as_str) != Some("turn_context") { continue; }
        if let Some(said) = value.get("payload").and_then(|p| p.get("model")).and_then(Value::as_str) {
            if let Ok(clean) = crate::identity::clean_model(said) { if !clean.is_empty() { model = clean; } }
        }
    }
}

fn skip_row(reader: &mut impl BufRead) {
    loop {
        let (done, used) = match reader.fill_buf() {
            Ok(buffer) if !buffer.is_empty() => match buffer.iter().position(|b| *b == b'\n') { Some(at) => (true, at + 1), None => (false, buffer.len()) },
            _ => return,
        };
        reader.consume(used);
        if done { return; }
    }
}

fn day(folder: &Path, suffix: &str, session: &str) -> Result<Option<(Value, File)>> {
    for directory in [folder.parent().and_then(Path::parent), folder.parent(), Some(folder)] {
        open_safe(directory.ok_or_else(|| denied("native date folder is incomplete"))?, true)?;
    }
    let mut found = None;
    for (count, entry) in fs::read_dir(folder)?.enumerate() {
        if count >= MAX_FILES { return Err(denied("native session folder exceeds the bounded lookup")); }
        let entry = entry?;
        let name = entry.file_name();
        let Some(name) = name.to_str() else { continue };
        if !name.starts_with("rollout-") || !name.ends_with(suffix) { continue; }
        if found.is_some() { return Err(denied("native session has duplicate metadata headers")); }
        let file = open_safe(&entry.path(), false)?;
        let line = first_line(&file)?;
        if line.len() as u64 > MAX_HEADER { return Err(denied("native session header exceeds 64 KiB")); }
        let row: Value = serde_json::from_slice(&line).map_err(|_| denied("native session header is not valid metadata"))?;
        let payload = row.get("payload").filter(|p| p.is_object()).ok_or_else(|| denied("native session header must hold a metadata object"))?;
        if row.get("type").and_then(Value::as_str) != Some("session_meta") || payload.get("id").and_then(Value::as_str) != Some(session) {
            return Err(denied("native session header does not match the actual session"));
        }
        found = Some((payload.clone(), file));
    }
    Ok(found)
}


fn first_line(mut file: impl Read) -> Result<Vec<u8>> {
    // A buffered reader may fetch conversation bytes past the metadata newline. Read exactly
    // through that newline instead; the 64 KiB header limit also bounds hostile input work.
    let mut out = Vec::new();
    let mut byte = [0u8; 1];
    while out.len() as u64 <= MAX_HEADER {
        match file.read(&mut byte) {
            Ok(0) => break,
            Ok(_) => {
                out.push(byte[0]);
                if byte[0] == b'\n' { break; }
            },
            Err(error) if error.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(error) => return Err(error.into()),
        }
    }
    Ok(out)
}

fn classify(payload: &Value) -> Result<Option<String>> {
    let source = payload.get("source").ok_or_else(|| denied("native session source is missing"))?;
    if source.as_str().is_some_and(|s| matches!(s, "cli" | "vscode" | "exec")) { return Ok(None); }
    let child = source.as_object().filter(|s| s.len() == 1).and_then(|s| s.get("subagent"))
        .and_then(Value::as_object).filter(|s| s.len() == 1).and_then(|s| s.get("thread_spawn"))
        .and_then(Value::as_object).ok_or_else(|| denied("native child source has an invalid shape"))?;
    let parent = child.get("parent_thread_id").and_then(Value::as_str)
        .filter(|p| uuid(p) && Some(*p) != payload.get("id").and_then(Value::as_str))
        .ok_or_else(|| denied("native source is neither a recognized root nor a distinct child"))?;
    Ok(Some(parent.into()))
}

#[cfg(unix)]
fn open_safe(path: &Path, directory: bool) -> Result<File> {
    use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
    let before = fs::symlink_metadata(path)?;
    // SAFETY: getuid only reads the current process's account.
    let owner = unsafe { libc::getuid() };
    if before.uid() != owner || before.mode() & 0o022 != 0 || before.is_dir() != directory || before.file_type().is_symlink() {
        return Err(denied("native metadata path must be owned, plain and not writable by others"));
    }
    let flags = libc::O_NOFOLLOW | libc::O_NONBLOCK | if directory { libc::O_DIRECTORY } else { 0 };
    let opened = OpenOptions::new().read(true).custom_flags(flags).open(path)?;
    let info = opened.metadata()?;
    if info.uid() != owner || info.mode() & 0o022 != 0 || (!directory && !info.is_file()) || info.dev() != before.dev() || info.ino() != before.ino() {
        return Err(denied("native metadata path changed while opening"));
    }
    Ok(opened)
}

#[cfg(windows)]
fn open_safe(path: &Path, directory: bool) -> Result<File> {
    use std::os::windows::fs::{MetadataExt, OpenOptionsExt};
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{FILE_ATTRIBUTE_REPARSE_POINT, FILE_FLAG_BACKUP_SEMANTICS, FILE_FLAG_OPEN_REPARSE_POINT, FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE};
    let before = fs::symlink_metadata(path)?;
    if before.is_dir() != directory || before.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        return Err(denied("native metadata path must be plain and not a reparse point"));
    }
    let opened = OpenOptions::new().read(true).share_mode(FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE)
        .custom_flags(FILE_FLAG_OPEN_REPARSE_POINT | if directory { FILE_FLAG_BACKUP_SEMANTICS } else { 0 }).open(path)?;
    let info = opened.metadata()?;
    if info.is_dir() != directory || (!directory && !info.is_file()) || info.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
        return Err(denied("native metadata path changed while opening"));
    }
    windows_path(opened.as_raw_handle(), path)?;
    windows_permissions(opened.as_raw_handle())?;
    Ok(opened)
}

#[cfg(windows)]
fn windows_path(handle: std::os::windows::io::RawHandle, path: &Path) -> Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{GetFinalPathNameByHandleW, GetLongPathNameW};
    // SAFETY: the open handle remains valid; a zero-sized first call asks for the UTF-16 length.
    let need = unsafe { GetFinalPathNameByHandleW(handle, std::ptr::null_mut(), 0, 0) };
    if need == 0 { return Err(std::io::Error::last_os_error().into()); }
    let mut text = vec![0u16; need as usize + 1];
    // SAFETY: the buffer holds the requested number of UTF-16 units.
    let count = unsafe { GetFinalPathNameByHandleW(handle, text.as_mut_ptr(), text.len() as u32, 0) };
    if count == 0 || count as usize >= text.len() { return Err(denied("native metadata final path is unavailable")); }
    let actual = String::from_utf16_lossy(&text[..count as usize]);
    let normalize = |value: &str| value.trim_start_matches(r"\\?\").replace('/', "\\").to_lowercase();
    let input: Vec<u16> = path.as_os_str().encode_wide().chain(Some(0)).collect();
    let needed = unsafe { GetLongPathNameW(input.as_ptr(), std::ptr::null_mut(), 0) };
    if needed == 0 { return Err(std::io::Error::last_os_error().into()); }
    let mut long = vec![0u16; needed as usize];
    let length = unsafe { GetLongPathNameW(input.as_ptr(), long.as_mut_ptr(), needed) };
    if length == 0 || length >= needed { return Err(denied("native metadata path is unavailable")); }
    let expected = String::from_utf16_lossy(&long[..length as usize]);
    if normalize(&actual) != normalize(&expected) { return Err(denied("native metadata path traverses a redirected directory")); }
    Ok(())
}

#[cfg(windows)]
fn token_information(token: windows_sys::Win32::Foundation::HANDLE, class: windows_sys::Win32::Security::TOKEN_INFORMATION_CLASS) -> Result<Vec<u64>> {
    use windows_sys::Win32::Security::GetTokenInformation;
    let mut need = 0u32;
    // SAFETY: the first call only asks the buffer length.
    unsafe { GetTokenInformation(token, class, std::ptr::null_mut(), 0, &mut need); }
    let mut buffer = vec![0u64; (need as usize).div_ceil(8).max(1)];
    // SAFETY: the aligned buffer holds need bytes.
    if unsafe { GetTokenInformation(token, class, buffer.as_mut_ptr().cast(), need, &mut need) } == 0 { return Err(std::io::Error::last_os_error().into()); }
    Ok(buffer)
}

#[cfg(windows)]
fn windows_permissions(handle: std::os::windows::io::RawHandle) -> Result<()> {
    use windows_sys::Win32::Foundation::{CloseHandle, LocalFree, GENERIC_ALL, GENERIC_WRITE, HANDLE};
    use windows_sys::Win32::Security::Authorization::{GetSecurityInfo, SE_FILE_OBJECT};
    use windows_sys::Win32::Security::{CreateWellKnownSid, EqualSid, GetAce, ACCESS_ALLOWED_ACE, ACL, DACL_SECURITY_INFORMATION, OWNER_SECURITY_INFORMATION, PSECURITY_DESCRIPTOR, PSID, TOKEN_OWNER, TOKEN_QUERY, TOKEN_USER, TokenOwner, TokenUser, WinBuiltinAdministratorsSid, WinCreatorOwnerRightsSid, WinLocalSystemSid};
    use windows_sys::Win32::Storage::FileSystem::{DELETE, FILE_APPEND_DATA, FILE_DELETE_CHILD, FILE_WRITE_ATTRIBUTES, FILE_WRITE_DATA, FILE_WRITE_EA, WRITE_DAC, WRITE_OWNER};
    use windows_sys::Win32::System::Threading::{GetCurrentProcess, OpenProcessToken};
    struct Token(HANDLE);
    impl Drop for Token { fn drop(&mut self) { unsafe { CloseHandle(self.0); } } }
    struct Descriptor(PSECURITY_DESCRIPTOR);
    impl Drop for Descriptor { fn drop(&mut self) { unsafe { LocalFree(self.0); } } }
    let mut token = std::ptr::null_mut();
    // SAFETY: the current-process pseudo handle needs no closing; token receives an owned handle.
    if unsafe { OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &mut token) } == 0 { return Err(std::io::Error::last_os_error().into()); }
    let token = Token(token);
    // Both SIDs point into these aligned buffers, which stay live through every comparison below.
    let user = token_information(token.0, TokenUser)?;
    let user_sid = unsafe { (*user.as_ptr().cast::<TOKEN_USER>()).User.Sid };
    let default_owner = token_information(token.0, TokenOwner)?;
    let default_owner_sid = unsafe { (*default_owner.as_ptr().cast::<TOKEN_OWNER>()).Owner };
    let (mut owner, mut acl, mut descriptor): (PSID, *mut ACL, PSECURITY_DESCRIPTOR) = (std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut());
    // SAFETY: the open file handle is valid and every out-pointer is initialized; the descriptor owns the returned SID and ACL.
    let error = unsafe { GetSecurityInfo(handle, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION, &mut owner, std::ptr::null_mut(), &mut acl, std::ptr::null_mut(), &mut descriptor) };
    if error != 0 { return Err(std::io::Error::from_raw_os_error(error as i32).into()); }
    let _descriptor = Descriptor(descriptor);
    // What an account creates belongs to its token's default owner: the user, or the Administrators group for an elevated administrator
    // (as on a CI runner), a group the write check below already trusts. Another account's files belong to neither.
    let ours = !owner.is_null() && (unsafe { EqualSid(owner, user_sid) } != 0 || unsafe { EqualSid(owner, default_owner_sid) } != 0);
    if !ours || acl.is_null() { return Err(denied("native metadata must be owned by this account with an access list")); }
    let mut trusted = Vec::new();
    for kind in [WinLocalSystemSid, WinBuiltinAdministratorsSid, WinCreatorOwnerRightsSid] {
        // SECURITY_MAX_SID_SIZE is 68 bytes; u64 storage keeps the SID naturally aligned.
        let mut sid = vec![0u64; 9];
        let mut length = (sid.len() * std::mem::size_of::<u64>()) as u32;
        // SAFETY: the buffer is large enough for any documented SID and stays live in trusted.
        if unsafe { CreateWellKnownSid(kind, std::ptr::null_mut(), sid.as_mut_ptr().cast(), &mut length) } == 0 { return Err(std::io::Error::last_os_error().into()); }
        trusted.push(sid);
    }
    let writes = FILE_WRITE_DATA | FILE_APPEND_DATA | FILE_WRITE_EA | FILE_WRITE_ATTRIBUTES | FILE_DELETE_CHILD | DELETE | WRITE_DAC | WRITE_OWNER | GENERIC_WRITE | GENERIC_ALL;
    // SAFETY: GetSecurityInfo returned a valid ACL backed by _descriptor.
    for index in 0..unsafe { (*acl).AceCount } {
        let mut ace = std::ptr::null_mut();
        if unsafe { GetAce(acl, index as u32, &mut ace) } == 0 { return Err(std::io::Error::last_os_error().into()); }
        let allowed = ace.cast::<ACCESS_ALLOWED_ACE>();
        let header = unsafe { (*allowed).Header };
        // INHERIT_ONLY_ACE grants nothing on this object. Denial ACEs add no rights.
        if header.AceFlags & 0x08 != 0 || matches!(header.AceType, 1 | 6 | 10 | 12) { continue; }
        if header.AceType != 0 { return Err(denied("native metadata has an unsupported access grant")); }
        if unsafe { (*allowed).Mask } & writes == 0 { continue; }
        let who = unsafe { std::ptr::addr_of!((*allowed).SidStart).cast_mut().cast() };
        if unsafe { EqualSid(who, user_sid) } != 0 || trusted.iter().any(|sid| unsafe { EqualSid(who, sid.as_ptr().cast_mut().cast()) } != 0) { continue; }
        return Err(denied("native metadata can be changed by another account"));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const ROOT: &str = "00000000-0000-4000-8000-000000000001";
    const CHILD: &str = "00000000-0000-4000-8000-000000000002";

    fn header(root: &Path, id: &str, source: Value) -> PathBuf { header_on(root, id, source, dates(id)[0]) }

    /// A UUIDv7 made at ``created``, as Codex names its sessions.
    fn v7(created: DateTime<Utc>, tail: u8) -> String {
        let ms = created.timestamp_millis() as u64;
        format!("{:08x}-{:04x}-7000-8000-0000000000{tail:02x}", ms >> 16, ms & 0xffff)
    }

    fn header_on(root: &Path, id: &str, source: Value, date: NaiveDate) -> PathBuf {
        // Rust's Windows temporary directory inherits its parent's ACL. Keep this test's
        // own storage private before creating children; never relax production ownership checks.
        crate::sys::private_dir(root).unwrap();
        let folder = root.join("sessions").join(date.format("%Y/%m/%d").to_string());
        fs::create_dir_all(&folder).unwrap();
        let path = folder.join(format!("rollout-test-{id}.jsonl"));
        fs::write(&path, format!("{}\n", json!({"type":"session_meta","payload":{"id":id,"source":source}}))).unwrap();
        path
    }

    #[test]
    fn native_root_and_child_are_distinct_and_metadata_is_the_only_line_read() {
        let root = tempfile::tempdir().unwrap();
        let path = header(root.path(), ROOT, json!("vscode"));
        assert_eq!(parent_in(root.path(), ROOT).unwrap(), None);
        header(root.path(), CHILD, json!({"subagent":{"thread_spawn":{"parent_thread_id":ROOT}}}));
        assert_eq!(parent_in(root.path(), CHILD).unwrap(), Some(ROOT.into()));
        use std::io::Write;
        OpenOptions::new().append(true).open(path).unwrap().write_all(b"not JSON conversation data\n").unwrap();
        assert_eq!(parent_in(root.path(), ROOT).unwrap(), None);
    }

    #[test]
    fn malformed_unknown_self_parent_and_mismatched_headers_are_refused() {
        let root = tempfile::tempdir().unwrap();
        for source in [Value::Null, json!({}), json!("unknown"), json!({"subagent":{"thread_spawn":{"parent_thread_id":CHILD}}}),
                       json!({"other":"ambiguous","subagent":{"thread_spawn":{"parent_thread_id":ROOT}}})] {
            header(root.path(), CHILD, source);
            assert!(parent_in(root.path(), CHILD).is_err());
        }
        let path = header(root.path(), CHILD, json!("cli"));
        for value in [json!([]), json!({"type":"session_meta","payload":[]}), json!({"type":"session_meta","payload":{"id":ROOT,"source":"cli"}})] {
            fs::write(&path, format!("{value}\n")).unwrap();
            assert!(parent_in(root.path(), CHILD).is_err());
        }
        assert!(parent_in(root.path(), "../not-a-session").is_err());
        assert!(parent_in(root.path(), ROOT).is_err());
    }

    #[test]
    fn duplicate_matching_headers_on_one_or_two_days_are_refused() {
        let root = tempfile::tempdir().unwrap();
        let path = header(root.path(), ROOT, json!("cli"));
        let same_day = path.with_file_name(format!("rollout-second-{ROOT}.jsonl"));
        fs::copy(&path, &same_day).unwrap();
        assert!(parent_in(root.path(), ROOT).unwrap_err().to_string().contains("duplicate"));
        fs::remove_file(same_day).unwrap();
        let yesterday = dates(ROOT)[1];
        let folder = root.path().join("sessions").join(yesterday.format("%Y/%m/%d").to_string());
        fs::create_dir_all(&folder).unwrap();
        fs::copy(path, folder.join(format!("rollout-old-{ROOT}.jsonl"))).unwrap();
        assert!(parent_in(root.path(), ROOT).unwrap_err().to_string().contains("duplicate"));
    }

    #[test]
    fn first_line_never_reads_a_conversation_byte() {
        let mut data = std::io::Cursor::new(b"metadata\nconversation");
        assert_eq!(first_line(&mut data).unwrap(), b"metadata\n");
        assert_eq!(data.position(), b"metadata\n".len() as u64);
    }

    #[cfg(windows)]
    #[test]
    fn short_windows_path_names_the_same_native_directory() {
        use std::os::windows::ffi::{OsStrExt, OsStringExt};
        use windows_sys::Win32::Storage::FileSystem::GetShortPathNameW;
        let root = tempfile::tempdir().unwrap();
        header(root.path(), ROOT, json!("cli"));
        let wide: Vec<u16> = root.path().as_os_str().encode_wide().chain(Some(0)).collect();
        let needed = unsafe { GetShortPathNameW(wide.as_ptr(), std::ptr::null_mut(), 0) };
        assert_ne!(needed, 0);
        let mut short = vec![0; needed as usize];
        let length = unsafe { GetShortPathNameW(wide.as_ptr(), short.as_mut_ptr(), needed) };
        assert!(length > 0 && length < needed);
        let short = PathBuf::from(std::ffi::OsString::from_wide(&short[..length as usize]));
        assert_eq!(parent_in(&short, ROOT).unwrap(), None);
    }

    #[cfg(windows)]
    #[test]
    fn redirected_windows_ancestor_is_refused() {
        let root = tempfile::tempdir().unwrap();
        let target = root.path().join("target");
        fs::create_dir(&target).unwrap();
        header(&target, ROOT, json!("cli"));
        let link = root.path().join("junction");
        let status = std::process::Command::new("cmd").args(["/c", "mklink", "/J"])
            .arg(&link).arg(&target).output().unwrap();
        assert!(status.status.success());
        assert!(open_safe(&link.join("sessions"), true).is_err());
    }

    #[test]
    fn a_day_folder_named_by_the_local_date_is_found_whatever_the_zone() {
        // Codex names the folder by the local date; a session made at 23:30 UTC on the 20th is the 21st in UTC+10 and the 20th in UTC-8,
        // and one made at 01:00 UTC on the 21st is still the 20th in UTC-8. Long after the session, only its id can say where to look.
        let created = DateTime::<Utc>::from_timestamp(1_700_000_000, 0).unwrap();
        let day = created.date_naive();
        for (tail, date) in [(1u8, day - Duration::days(1)), (2, day), (3, day + Duration::days(1))] {
            let root = tempfile::tempdir().unwrap();
            let id = v7(created, tail);
            header_on(root.path(), &id, json!("cli"), date);
            assert_eq!(parent_in(root.path(), &id).unwrap(), None, "folder {date} for a session created on {day}");
        }
        let root = tempfile::tempdir().unwrap();
        let id = v7(created, 4);
        header_on(root.path(), &id, json!("cli"), day + Duration::days(2));
        assert!(parent_in(root.path(), &id).is_err(), "two days from the creation is no local date of it");
    }

    #[test]
    fn the_caller_names_the_codex_home_and_it_must_be_absolute() {
        let root = tempfile::tempdir().unwrap();
        header(root.path(), ROOT, json!("cli"));
        assert_eq!(parent(root.path().to_str().unwrap(), ROOT).unwrap(), None);
        assert!(parent("relative/.codex", ROOT).unwrap_err().to_string().contains("absolute"));
        assert_eq!(home("").unwrap(), crate::sys::home_dir().join(".codex"), "no claim is the account's own home, never the node's environment");
    }

    #[test]
    fn the_model_is_the_last_turn_context_of_the_first_mebibyte_and_no_other_row_is_read() {
        let root = tempfile::tempdir().unwrap();
        let path = header(root.path(), ROOT, json!("cli"));
        assert_eq!(model(root.path().to_str().unwrap(), ROOT).unwrap(), "", "a record with no turn context names no model");
        let turn = |model: &str| format!("{}\n", json!({"timestamp": "t", "type": "turn_context", "payload": {"model": model}}));
        let said = format!("{}\n", json!({"type": "event_msg", "payload": {"text": "mentions turn_context but is no such row"}}));
        let huge = format!("{}\n", json!({"type": "response_item", "payload": {"text": "x".repeat(MAX_ROW + 10), "note": "turn_context"}}));
        let mut text = fs::read_to_string(&path).unwrap();
        text.push_str(&said); text.push_str(&turn("gpt-6.1-terra")); text.push_str(&huge); text.push_str(&turn("<not a model id>"));
        fs::write(&path, text).unwrap();
        assert_eq!(model(root.path().to_str().unwrap(), ROOT).unwrap(), "gpt-6.1-terra");
        let mut text = fs::read_to_string(&path).unwrap();
        text.push_str(&turn("gpt-6.2-switched"));
        fs::write(&path, text).unwrap();
        assert_eq!(model(root.path().to_str().unwrap(), ROOT).unwrap(), "gpt-6.2-switched", "a model switched mid-thread is the one claimed");
        assert!(model(root.path().to_str().unwrap(), CHILD).is_err(), "a thread with no record has no model");
    }

    #[test]
    fn an_oversized_first_line_is_refused() {
        let root = tempfile::tempdir().unwrap();
        let path = header(root.path(), ROOT, json!("cli"));
        fs::write(path, vec![b' '; MAX_HEADER as usize + 1]).unwrap();
        assert!(parent_in(root.path(), ROOT).is_err());
    }

    #[cfg(unix)]
    #[test]
    fn linked_or_other_writable_native_files_are_refused() {
        use std::os::unix::fs::{symlink, PermissionsExt};
        let root = tempfile::tempdir().unwrap();
        let path = header(root.path(), ROOT, json!("cli"));
        fs::set_permissions(&path, fs::Permissions::from_mode(0o666)).unwrap();
        assert!(parent_in(root.path(), ROOT).is_err());
        fs::remove_file(&path).unwrap();
        let target = root.path().join("elsewhere");
        fs::write(&target, "{}\n").unwrap();
        symlink(&target, path).unwrap();
        assert!(parent_in(root.path(), ROOT).is_err());
    }
}
