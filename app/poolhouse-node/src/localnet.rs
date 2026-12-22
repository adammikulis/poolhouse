//! A dial macOS may have refused for want of Local Network permission, said with the program whose permission counts.
//!
//! macOS applies the permission of the program *responsible* for a process, which is the one that started its chain of parents:
//! a node started from a terminal of an editor is judged as that editor, not as Poolhouse, even from inside Poolhouse.app. A
//! missing permission reads as `No route to host` (os error 65), which names nothing, so the message here names the program.

use std::io::{Error, ErrorKind};
use std::net::IpAddr;

/// What every such message holds, so that `reach` shows it as the fix.
pub const MARK: &str = "macOS may be refusing the local network";

/// Whether ``ip`` is an address the permission covers: private or link-local. Loopback and tailnet addresses are not.
pub fn covered(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => v4.is_private() || v4.is_link_local(),
        IpAddr::V6(v6) => v6.to_ipv4_mapped().map_or_else(|| v6.is_unique_local() || v6.is_unicast_link_local(), |v4| covered(v4.into())),
    }
}

/// The name System Settings lists for the program at ``path``: the outermost `.app` it is inside, else its file name.
pub fn program_name(path: &str) -> String {
    let parts: Vec<&str> = path.split('/').filter(|p| !p.is_empty()).collect();
    parts.iter().find_map(|p| p.strip_suffix(".app")).or_else(|| parts.last().copied()).unwrap_or_default().to_string()
}

/// The sentence for a dial of ``ip`` that failed with ``kind``, when a missing permission of ``program`` can be why.
pub fn refusal(kind: ErrorKind, ip: IpAddr, program: &str) -> Option<String> {
    if kind != ErrorKind::HostUnreachable || !covered(ip) {
        return None;
    }
    let program = if program.is_empty() { "the program that started this node" } else { program };
    Some(format!("{MARK}: this node is judged as \"{program}\", so turn \"{program}\" on in System Settings > Privacy & Security > Local Network (if it is on, check that the other device is awake on this network)"))
}

/// ``error`` from a dial of ``ip``, with the sentence of `refusal` added where it applies (macOS only).
pub fn explain(error: Error, ip: IpAddr) -> Error {
    if !cfg!(target_os = "macos") {
        return error;
    }
    match refusal(error.kind(), ip, &responsible_program()) {
        Some(said) => Error::new(error.kind(), format!("{error}. {said}")),
        None => error,
    }
}

/// The name of the program whose permissions macOS applies to this process; empty when it cannot be told.
#[cfg(target_os = "macos")]
pub fn responsible_program() -> String {
    extern "C" {
        fn responsibility_get_pid_responsible_for_pid(pid: libc::pid_t) -> libc::pid_t;
    }
    let mut path = [0u8; 4096];
    // SAFETY: both calls only read this process's own id, and the buffer's length is what is passed.
    let length = unsafe {
        let responsible = responsibility_get_pid_responsible_for_pid(libc::getpid());
        libc::proc_pidpath(responsible, path.as_mut_ptr().cast(), path.len() as u32)
    };
    usize::try_from(length).ok().and_then(|n| path.get(..n)).map(|bytes| program_name(&String::from_utf8_lossy(bytes))).unwrap_or_default()
}

/// Only macOS has the permission.
#[cfg(not(target_os = "macos"))]
pub fn responsible_program() -> String {
    String::new()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_refused_dial_of_the_local_network_names_the_program_and_the_setting() {
        let said = refusal(ErrorKind::HostUnreachable, "192.168.2.67".parse().unwrap(), "Example Editor").unwrap();
        assert!(said.starts_with(MARK) && said.contains("turn \"Example Editor\" on in System Settings > Privacy & Security > Local Network"), "{said}");
    }

    #[test]
    fn other_failures_and_addresses_outside_the_local_network_are_left_alone() {
        assert_eq!(refusal(ErrorKind::ConnectionRefused, "192.168.2.67".parse().unwrap(), "X"), None);
        assert_eq!(refusal(ErrorKind::HostUnreachable, "100.101.1.2".parse().unwrap(), "X"), None);
        assert_eq!(refusal(ErrorKind::HostUnreachable, "127.0.0.1".parse().unwrap(), "X"), None);
        assert!(covered("fe80::1".parse().unwrap()) && covered("::ffff:10.0.0.1".parse().unwrap()));
    }

    #[test]
    fn a_program_is_named_as_settings_lists_it() {
        assert_eq!(program_name("/Applications/Example Editor.app/Contents/MacOS/editor"), "Example Editor");
        assert_eq!(program_name("/Applications/A.app/Contents/Frameworks/B.app/Contents/MacOS/b"), "A");
        assert_eq!(program_name("/usr/local/bin/python3"), "python3");
    }

    #[test]
    fn this_process_has_a_responsible_program_on_macos() {
        assert_eq!(responsible_program().is_empty(), !cfg!(target_os = "macos"));
    }
}
