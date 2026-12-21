//! A node inside Poolhouse.app is its own responsible program on macOS, whatever started it.
//!
//! macOS applies its privacy permissions (Local Network among them) to the program *responsible* for a process, which by
//! default is the one that started the chain of parents: a node started from an editor's terminal was judged as that editor,
//! and Poolhouse's own permission did not apply. The node therefore spawns itself again in place (same process, same
//! standard streams), disclaiming its parents, so every way of starting it gives the same program.
//!
//! As its own program it has none of its starter's access to folders such as Documents, so nothing at start may read one:
//! the project of the directory it was started in is worked out first, while the starter's access still applies, handed over
//! as `--project-key`, and the node moves to its state directory.

/// The argument that says this image was already spawned as its own program, so it is not spawned again.
pub const OWNED: &str = "--own-identity";
/// The project key worked out before the node was spawned again (`projectid::project_of` gives keys, not names).
pub const PROJECT_KEY: &str = "--project-key";

/// Whether the process of the executable ``exe``, with ``args``, for which macOS holds ``responsible`` responsible, is to be
/// spawned again: only a node inside an app bundle (the identity a permission can be given to), and only once.
pub fn wanted(exe: &str, args: &[String], responsible: i64, me: i64) -> bool {
    exe.contains(".app/Contents/MacOS/") && responsible > 0 && responsible != me && !args.iter().any(|a| a == OWNED)
}

/// ``args`` for the new image: marked, and for `run` with the project settled (``project`` is what the starting directory gave).
pub fn handed_over(args: &[String], project: Option<&str>) -> Vec<String> {
    let mut out = args.to_vec();
    let named = |name: &str| args.iter().any(|a| a == name);
    if args.first().is_some_and(|a| a == "run") && !named("--project") && !named("--no-project") {
        match project {
            Some(key) => out.extend([PROJECT_KEY.to_string(), key.to_string()]),
            None => out.push("--no-project".into()),
        }
    }
    out.push(OWNED.into());
    out
}

/// The process macOS holds responsible for ``pid``; 0 when it cannot be told.
#[cfg(target_os = "macos")]
pub fn responsible_pid(pid: libc::pid_t) -> libc::pid_t {
    extern "C" {
        fn responsibility_get_pid_responsible_for_pid(pid: libc::pid_t) -> libc::pid_t;
    }
    // SAFETY: the call takes a process id and returns one.
    unsafe { responsibility_get_pid_responsible_for_pid(pid) }.max(0)
}

/// Replace this process image with the same executable, ``args`` and environment, responsible for itself, working in
/// ``folder``. Returns only when that could not be done.
#[cfg(target_os = "macos")]
pub fn spawn_in_place(exe: &std::path::Path, args: &[String], folder: &std::path::Path) -> std::io::Error {
    use std::ffi::CString;
    use std::os::unix::ffi::OsStrExt;
    extern "C" {
        fn responsibility_spawnattrs_setdisclaim(attr: *mut libc::posix_spawnattr_t, disclaim: libc::c_int) -> libc::c_int;
    }
    let words = std::iter::once(exe.as_os_str().as_bytes()).chain(args.iter().map(String::as_bytes));
    let Ok(words) = words.map(CString::new).collect::<Result<Vec<_>, _>>() else {
        return std::io::Error::other("an argument holds a NUL byte");
    };
    let mut argv: Vec<*mut libc::c_char> = words.iter().map(|w| w.as_ptr().cast_mut()).chain([std::ptr::null_mut()]).collect();
    // The starter's directory may be one the new program has no access to.
    if std::env::set_current_dir(folder).is_err() {
        if let Err(e) = std::env::set_current_dir("/") {
            return e;
        }
    }
    // SAFETY: the attributes are initialised before use and destroyed after; `argv` is null-terminated and points into
    // `words`, which outlives the call; the environment is this process's own.
    let code = unsafe {
        let mut attr: libc::posix_spawnattr_t = std::mem::zeroed();
        let mut code = libc::posix_spawnattr_init(&mut attr);
        if code == 0 {
            code = libc::posix_spawnattr_setflags(&mut attr, libc::POSIX_SPAWN_SETEXEC as libc::c_short);
            if code == 0 {
                code = responsibility_spawnattrs_setdisclaim(&mut attr, 1);
            }
            if code == 0 {
                code = libc::posix_spawn(std::ptr::null_mut(), words[0].as_ptr(), std::ptr::null(), &attr, argv.as_mut_ptr(), *libc::_NSGetEnviron());
            }
            libc::posix_spawnattr_destroy(&mut attr);
        }
        code
    };
    std::io::Error::from_raw_os_error(code)
}

#[cfg(test)]
mod tests {
    use super::*;

    const BUNDLED: &str = "/x/Poolhouse.app/Contents/MacOS/poolhouse-node";

    fn args(words: &[&str]) -> Vec<String> {
        words.iter().map(|w| w.to_string()).collect()
    }

    #[test]
    fn only_a_bundled_node_judged_as_another_program_is_spawned_again_and_once() {
        assert!(wanted(BUNDLED, &args(&["run"]), 7, 9));
        assert!(!wanted(BUNDLED, &args(&["run"]), 9, 9));
        assert!(!wanted(BUNDLED, &args(&["run"]), 0, 9));
        assert!(!wanted(BUNDLED, &args(&["run", OWNED]), 7, 9));
        assert!(!wanted("/x/target/debug/poolhouse-node", &args(&["run"]), 7, 9));
    }

    #[test]
    fn the_project_of_the_starting_directory_is_handed_over() {
        assert_eq!(handed_over(&args(&["run", "--lan"]), Some("ab")), args(&["run", "--lan", PROJECT_KEY, "ab", OWNED]));
        assert_eq!(handed_over(&args(&["run"]), None), args(&["run", "--no-project", OWNED]));
        assert_eq!(handed_over(&args(&["run", "--project", "p"]), Some("ab")), args(&["run", "--project", "p", OWNED]));
        assert_eq!(handed_over(&args(&["probe"]), None), args(&["probe", OWNED]));
    }
}
