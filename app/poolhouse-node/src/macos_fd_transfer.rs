//! Directory capability transfer; receiver must be single-threaded until CLOEXEC.
use std::fs::File;
use std::io;
use std::mem::{size_of, zeroed};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::net::UnixStream;

pub(crate) fn send_directory(socket: &UnixStream, directory: &File) -> io::Result<()> {
    if !directory.metadata()?.is_dir() { return Err(io::Error::new(io::ErrorKind::InvalidInput, "directory required")); }
    send_fds(socket, &[directory.as_raw_fd()], b'D')
}
pub(crate) fn send_fds(socket: &UnixStream, fds: &[libc::c_int], marker: u8) -> io::Result<()> {
    if fds.len() > 128 { return Err(io::Error::new(io::ErrorKind::InvalidInput, "too many descriptors")); }
    unsafe {
        let mut byte = marker; let mut iov = libc::iovec { iov_base: (&mut byte as *mut u8).cast(), iov_len: 1 };
        let space = libc::CMSG_SPACE((fds.len() * size_of::<libc::c_int>()) as u32) as usize;
        let mut ancillary = vec![0usize; (space + size_of::<usize>() - 1) / size_of::<usize>()];
        let mut msg: libc::msghdr = zeroed();
        msg.msg_iov = &mut iov; msg.msg_iovlen = 1;
        if !fds.is_empty() {
            msg.msg_control = ancillary.as_mut_ptr().cast();
            msg.msg_controllen = libc::CMSG_SPACE((fds.len() * size_of::<libc::c_int>()) as u32) as _;
            let cmsg = libc::CMSG_FIRSTHDR(&msg);
            (*cmsg).cmsg_level = libc::SOL_SOCKET; (*cmsg).cmsg_type = libc::SCM_RIGHTS;
            (*cmsg).cmsg_len = libc::CMSG_LEN((fds.len() * size_of::<libc::c_int>()) as u32) as _;
            std::ptr::copy_nonoverlapping(fds.as_ptr(), libc::CMSG_DATA(cmsg).cast(), fds.len());
        }
        loop { let n = libc::sendmsg(socket.as_raw_fd(), &msg, 0); if n == 1 { return Ok(()); } if n >= 0 { return Err(io::Error::new(io::ErrorKind::WriteZero, "directory transfer incomplete")); } let e = io::Error::last_os_error(); if e.kind() != io::ErrorKind::Interrupted { return Err(e); } }
    }
}
/// Receive only at startup in a disposable single-thread helper with no children.
/// Darwin can install descriptors whose numbers are lost on ancillary truncation;
/// that case exits the entire helper immediately so the kernel closes them.
///
/// # Safety
/// Must never be called in the node, in a multithreaded process, or after child
/// launch: malformed truncated ancillary data intentionally terminates the caller.
pub(crate) unsafe fn receive_directory(fd: libc::c_int) -> io::Result<File> {
    let file = unsafe { receive_one(fd, b'D')? };
    if !file.metadata()?.is_dir() { return Err(io::Error::new(io::ErrorKind::InvalidData, "transferred handle is not a directory")); }
    Ok(file)
}

/// Receive the private stdin socket before the helper starts any threads.
///
/// # Safety
/// The same disposable, single-threaded helper preconditions as receive_directory apply.
pub(crate) unsafe fn receive_input(fd: libc::c_int) -> io::Result<UnixStream> {
    let file = unsafe { receive_one(fd, b'I')? };
    let mut socket_type: libc::c_int = 0;
    let mut size = size_of::<libc::c_int>() as libc::socklen_t;
    if unsafe { libc::getsockopt(file.as_raw_fd(), libc::SOL_SOCKET, libc::SO_TYPE, (&mut socket_type as *mut libc::c_int).cast(), &mut size) } != 0
        || socket_type != libc::SOCK_STREAM {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "transferred input must be a stream socket"));
    }
    let stream = UnixStream::from(OwnedFd::from(file));
    stream.peer_addr()?;
    Ok(stream)
}

unsafe fn receive_one(fd: libc::c_int, marker: u8) -> io::Result<File> {
    unsafe {
        let mut byte = 0u8; let mut iov = libc::iovec { iov_base: (&mut byte as *mut u8).cast(), iov_len: 1 };
        let mut ancillary = [0usize; 32]; let mut msg: libc::msghdr = zeroed();
        msg.msg_iov = &mut iov; msg.msg_iovlen = 1;
        msg.msg_control = ancillary.as_mut_ptr().cast(); msg.msg_controllen = size_of_val(&ancillary) as _;
        let n = loop { let n = libc::recvmsg(fd, &mut msg, 0); if n >= 0 { break n; } let e = io::Error::last_os_error(); if e.kind() != io::ErrorKind::Interrupted { return Err(e); } };
        if msg.msg_flags & libc::MSG_CTRUNC != 0 { libc::_exit(86); }
        let mut owned = Vec::<OwnedFd>::new(); let mut valid = n == 1 && byte == marker && msg.msg_flags & libc::MSG_CTRUNC == 0;
        let mut cmsg = libc::CMSG_FIRSTHDR(&msg);
        while !cmsg.is_null() {
            let header_len = libc::CMSG_LEN(0) as usize; let len = (*cmsg).cmsg_len as usize;
            let start = msg.msg_control as usize;
            let end = start.saturating_add(msg.msg_controllen as usize);
            let cursor = cmsg as usize;
            if len < header_len || cursor < start || cursor > end || len > end - cursor { valid = false; break; }
            if (*cmsg).cmsg_level != libc::SOL_SOCKET || (*cmsg).cmsg_type != libc::SCM_RIGHTS || (len - header_len) % size_of::<libc::c_int>() != 0 { valid = false; }
            else {
                let count = (len - header_len) / size_of::<libc::c_int>();
                for i in 0..count {
                    let received = *libc::CMSG_DATA(cmsg).cast::<libc::c_int>().add(i);
                    let file = OwnedFd::from_raw_fd(received);
                    if libc::fcntl(received, libc::F_SETFD, libc::FD_CLOEXEC) < 0 { valid = false; }
                    owned.push(file);
                }
            }
            cmsg = libc::CMSG_NXTHDR(&msg, cmsg);
        }
        if !valid || owned.len() != 1 { return Err(io::Error::new(io::ErrorKind::InvalidData, "invalid directory transfer")); }
        Ok(File::from(owned.pop().unwrap()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_missing_extra_and_non_directory_rights() {
        let dir = File::open("/tmp").unwrap(); let file = File::open("/dev/null").unwrap();
        for descriptors in [vec![], vec![dir.as_raw_fd(), dir.as_raw_fd()], vec![file.as_raw_fd()]] {
            let (sender, receiver) = UnixStream::pair().unwrap();
            send_fds(&sender, &descriptors, b'D').unwrap();
            assert!(unsafe { receive_directory(receiver.as_raw_fd()) }.is_err());
        }
    }
    #[test]
    fn rejects_wrong_marker() {
        let (sender, receiver) = UnixStream::pair().unwrap();
        let directory = File::open("/tmp").unwrap();
        send_fds(&sender, &[directory.as_raw_fd()], b'X').unwrap();
        assert!(unsafe { receive_directory(receiver.as_raw_fd()) }.is_err());
    }
    #[test]
    fn input_requires_exactly_one_connected_stream_socket() {
        let dir = File::open("/tmp").unwrap();
        for descriptors in [vec![], vec![dir.as_raw_fd()], vec![dir.as_raw_fd(), dir.as_raw_fd()]] {
            let (sender, receiver) = UnixStream::pair().unwrap();
            send_fds(&sender, &descriptors, b'I').unwrap();
            assert!(unsafe { receive_input(receiver.as_raw_fd()) }.is_err());
        }
        let (sender, receiver) = UnixStream::pair().unwrap();
        let (input, _peer) = UnixStream::pair().unwrap();
        send_fds(&sender, &[input.as_raw_fd()], b'I').unwrap();
        let received = unsafe { receive_input(receiver.as_raw_fd()) }.unwrap();
        assert_ne!(unsafe { libc::fcntl(received.as_raw_fd(), libc::F_GETFD) } & libc::FD_CLOEXEC, 0);
    }

    #[test]
    fn received_directory_is_close_on_exec() {
        let dir = File::open("/tmp").unwrap(); let (sender, receiver) = UnixStream::pair().unwrap();
        send_directory(&sender, &dir).unwrap(); let received = unsafe { receive_directory(receiver.as_raw_fd()) }.unwrap();
        assert_ne!(unsafe { libc::fcntl(received.as_raw_fd(), libc::F_GETFD) } & libc::FD_CLOEXEC, 0);
    }
    #[test]
    fn truncated_ancillary_terminates_isolated_receiver_without_parent_leak() {
        const MARKER: &str = "POOLHOUSE_TRUNCATION_FIXTURE";
        let mode = std::env::var(MARKER).unwrap_or_default();
        if mode == "worker" {
            let dir = File::open("/tmp").unwrap(); let (sender, receiver) = UnixStream::pair().unwrap();
            send_fds(&sender, &vec![dir.as_raw_fd(); 96], b'D').unwrap();
            let _ = unsafe { receive_directory(receiver.as_raw_fd()) };
            panic!("truncated receive must terminate its helper");
        }
        let run = |mode: &str| std::process::Command::new(std::env::current_exe().unwrap())
            .args(["--exact", "macos_fd_transfer::tests::truncated_ancillary_terminates_isolated_receiver_without_parent_leak", "--nocapture"])
            .env(MARKER, mode).status().unwrap();
        if mode.is_empty() { assert!(run("coordinator").success()); return; }
        fn count_fds() -> usize { (0..4096).filter(|fd| unsafe { libc::fcntl(*fd, libc::F_GETFD) } >= 0).count() }
        let baseline = count_fds();
        for _ in 0..10 {
            assert_eq!(run("worker").code(), Some(86));
            assert_eq!(count_fds(), baseline);
        }
    }

}
