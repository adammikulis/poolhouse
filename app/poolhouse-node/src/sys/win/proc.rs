//! Whether a process exists and when it started: a process handle and its creation time, which
//! is what a reused process id can not share with the process that held it before.

use std::collections::{BTreeMap, BTreeSet};

use windows_sys::Win32::System::Diagnostics::ToolHelp::{CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS};
use windows_sys::Win32::Foundation::{GetLastError, LocalFree, FILETIME, HANDLE, STILL_ACTIVE, UNICODE_STRING};
use windows_sys::Win32::System::Threading::{GetExitCodeProcess, GetProcessTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};
use windows_sys::Win32::UI::Shell::CommandLineToArgvW;

use super::Handle;

const ERROR_ACCESS_DENIED: u32 = 5;
/// 100 ns ticks in a millisecond.
const TICKS_PER_MS: u64 = 10_000;

/// `(creation time in milliseconds since 1601, zombie)` of ``pid``, or None when no such process runs.
/// A process this user may not inspect exists: its start is reported as 0, which means unknown.
pub fn process_info(pid: u32) -> Option<(u64, bool)> {
    // SAFETY: opens a handle we own; a null result is an error.
    let raw = unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) };
    let Ok(process) = Handle::checked(raw) else {
        // SAFETY: reads the calling thread's last error.
        return (unsafe { GetLastError() } == ERROR_ACCESS_DENIED).then_some((0, false));
    };
    let mut code = 0u32;
    // SAFETY: the handle is open for the call.
    if unsafe { GetExitCodeProcess(process.0, &mut code) } == 0 || code != STILL_ACTIVE as u32 {
        return None;
    }
    let empty = FILETIME { dwLowDateTime: 0, dwHighDateTime: 0 };
    let (mut created, mut exited, mut kernel, mut user) = (empty, empty, empty, empty);
    // SAFETY: the handle is open and the out-pointers are valid for the call.
    if unsafe { GetProcessTimes(process.0, &mut created, &mut exited, &mut kernel, &mut user) } == 0 {
        return None;
    }
    Some((((u64::from(created.dwHighDateTime) << 32) | u64::from(created.dwLowDateTime)) / TICKS_PER_MS, false))
}


/// Parent process ids from one operating-system snapshot. The snapshot does not hold creation
/// times, so callers also check each live process and require every parent to predate its child.
fn process_parents() -> Option<BTreeMap<u32, (u32, String)>> {
    // SAFETY: returns a snapshot handle owned by this call, or INVALID_HANDLE_VALUE.
    let snapshot = Handle::checked(unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) }).ok()?;
    // SAFETY: PROCESSENTRY32W is plain data. dwSize is set before the first API call.
    let mut entry: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
    entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
    // SAFETY: the snapshot is valid and entry has the required size for the API to write.
    if unsafe { Process32FirstW(snapshot.0, &mut entry) } == 0 {
        return None;
    }
    let mut parents = BTreeMap::new();
    loop {
        let len = entry.szExeFile.iter().position(|unit| *unit == 0).unwrap_or(entry.szExeFile.len());
        let name = String::from_utf16_lossy(&entry.szExeFile[..len]);
        parents.insert(entry.th32ProcessID, (entry.th32ParentProcessID, name));
        // SAFETY: the snapshot and sized entry remain valid until the loop ends.
        if unsafe { Process32NextW(snapshot.0, &mut entry) } == 0 {
            break;
        }
    }
    Some(parents)
}

/// Live `(pid, creation_ms)` ancestry, capped by the existing caller's lineage limit.
/// One ToolHelp snapshot serves the whole walk; no snapshot runs for ordinary lease liveness checks.
/// A parent whose id was recycled after the child's creation is never an ancestor.
/// The nearest Codex process is the boundary: common desktop processes above it do not
/// make unrelated native sessions share a lineage.
pub fn process_ancestors(pid: u32, max: usize) -> Vec<(u32, u64)> {
    if max == 0 { return Vec::new(); }
    let Some((initial, false)) = process_info(pid).filter(|(start, _)| *start > 0) else { return Vec::new() };
    let Some(parents) = process_parents() else { return Vec::new() };
    ancestors_from(pid, initial, max, &parents, process_info)
}

/// `process_ancestors` without the Codex boundary: every live process above ``pid``, for the question of what runs a request.
pub fn process_chain(pid: u32, max: usize) -> Vec<(u32, u64)> {
    let Some((initial, false)) = process_info(pid).filter(|(start, _)| *start > 0) else { return Vec::new() };
    let Some(mut parents) = process_parents() else { return Vec::new() };
    parents.values_mut().for_each(|(_, executable)| executable.clear());
    ancestors_from(pid, initial, max, &parents, process_info)
}

#[link(name = "ntdll")]
unsafe extern "system" {
    fn NtQueryInformationProcess(process: HANDLE, class: u32, info: *mut std::ffi::c_void, length: u32, needed: *mut u32) -> i32;
}

/// `ProcessCommandLineInformation`: a `UNICODE_STRING` followed by the text it points at.
const COMMAND_LINE: u32 = 60;

/// The words of the command line of ``pid``; empty when they cannot be read (the process ended, or is another account's).
pub fn process_words(pid: u32) -> Vec<String> {
    // SAFETY: opens a handle we own; a null result is an error.
    let Ok(process) = Handle::checked(unsafe { OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid) }) else { return Vec::new() };
    let mut needed = 0u32;
    // SAFETY: no buffer is given, only its length is asked for.
    unsafe { NtQueryInformationProcess(process.0, COMMAND_LINE, std::ptr::null_mut(), 0, &mut needed) };
    if needed < std::mem::size_of::<UNICODE_STRING>() as u32 {
        return Vec::new();
    }
    // u64 cells keep the structure at the front of the buffer aligned
    let mut buffer = vec![0u64; (needed as usize).div_ceil(8)];
    // SAFETY: the buffer holds at least `needed` bytes.
    if unsafe { NtQueryInformationProcess(process.0, COMMAND_LINE, buffer.as_mut_ptr().cast(), needed, &mut needed) } < 0 {
        return Vec::new();
    }
    // SAFETY: a successful call wrote a UNICODE_STRING whose text lies inside the same buffer.
    let line = unsafe { &*buffer.as_ptr().cast::<UNICODE_STRING>() };
    if line.Buffer.is_null() || line.Length == 0 {
        return Vec::new();
    }
    // SAFETY: Buffer points at Length bytes of UTF-16 inside `buffer`, which lives to the end of this function.
    let mut text = unsafe { std::slice::from_raw_parts(line.Buffer, usize::from(line.Length) / 2) }.to_vec();
    text.push(0);
    split_words(&text)
}

/// A null-terminated command line as the words the program it starts is given.
fn split_words(line: &[u16]) -> Vec<String> {
    let mut count = 0i32;
    // SAFETY: the line is null-terminated; the result is one block this function frees.
    let words = unsafe { CommandLineToArgvW(line.as_ptr(), &mut count) };
    if words.is_null() {
        return Vec::new();
    }
    let out = (0..count.max(0) as usize).map(|i| {
        // SAFETY: the block holds `count` pointers, each to a null-terminated word.
        unsafe {
            let word = *words.add(i);
            let length = (0..).take_while(|n| *word.add(*n) != 0).count();
            String::from_utf16_lossy(std::slice::from_raw_parts(word, length))
        }
    }).collect();
    // SAFETY: the block came from CommandLineToArgvW and is freed once.
    unsafe { LocalFree(words.cast()) };
    out
}

fn ancestors_from(pid: u32, initial: u64, max: usize, parents: &BTreeMap<u32, (u32, String)>,
                  mut inspect: impl FnMut(u32) -> Option<(u64, bool)>) -> Vec<(u32, u64)> {
    let (mut at, mut child_start) = (pid, None);
    let mut seen = BTreeSet::new();
    let mut out = Vec::new();
    while at > 1 && out.len() < max && seen.insert(at) {
        let Some((start, false)) = inspect(at).filter(|(start, _)| *start > 0) else { break };
        if (at == pid && start != initial) || child_start.is_some_and(|child| start > child) {
            break;
        }
        out.push((at, start));
        child_start = Some(start);
        let Some((parent, executable)) = parents.get(&at) else { break };
        if executable.eq_ignore_ascii_case("codex.exe") || executable.eq_ignore_ascii_case("codex") {
            break;
        }
        at = *parent;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::process::{Command, Stdio};

    #[test]
    fn a_child_process_has_this_process_as_its_live_parent() {
        // Start only our own harmless child; it waits for this test to close its input.
        let mut child = Command::new("cmd.exe").args(["/d", "/q", "/c", "set /p poolhouse_input="])
            .stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null()).spawn().expect("own child starts");
        let ancestors = process_ancestors(child.id(), 32);
        drop(child.stdin.take());
        let status = child.wait().expect("own child exits after input closes");
        assert!(!status.success(), "set /p reports end-of-input");
        assert_eq!(ancestors.first().map(|(pid, _)| *pid), Some(child.id()));
        assert_eq!(ancestors.get(1).map(|(pid, _)| *pid), Some(std::process::id()));
        assert!(ancestors.iter().all(|(_, start)| *start > 0));
    }

    #[test]
    fn unknown_process_has_no_ancestry() {
        assert!(process_ancestors(0, 32).is_empty());
        assert!(process_ancestors(u32::MAX, 32).is_empty());
        assert!(process_ancestors(std::process::id(), 0).is_empty());
    }

    #[test]
    fn recycled_parent_or_root_and_cycles_are_not_trusted() {
        let table = BTreeMap::from([(100, (200, "child.exe".into())), (200, (100, "parent.exe".into()))]);
        let times = BTreeMap::from([(100, (20, false)), (200, (30, false))]);
        assert_eq!(ancestors_from(100, 20, 32, &table, |pid| times.get(&pid).copied()), vec![(100, 20)]);
        assert!(ancestors_from(100, 10, 32, &table, |pid| times.get(&pid).copied()).is_empty());
        let same_time = |_: u32| Some((20, false));
        assert_eq!(ancestors_from(100, 20, 32, &table, same_time), vec![(100, 20), (200, 20)]);
    }

    #[test]
    fn native_harness_boundary_excludes_the_shared_desktop() {
        let table = BTreeMap::from([
            (100, (200, "python.exe".into())), (200, (300, "CodeX.Exe".into())),
            (300, (400, "explorer.exe".into())), (400, (0, "desktop.exe".into())),
        ]);
        let times = BTreeMap::from([(100, (40, false)), (200, (30, false)), (300, (20, false)), (400, (10, false))]);
        let read = |pid| times.get(&pid).copied();
        let ancestry = ancestors_from(100, 40, 32, &table, read);
        assert_eq!(ancestry, vec![(100, 40), (200, 30)]);
        assert!(!ancestry.iter().any(|(pid, _)| *pid == 300 || *pid == 400));
    }

}
