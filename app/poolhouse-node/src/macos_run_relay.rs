//! Provisional framed transport for a run-owned control channel.
//!
//! A successful relay only proves possession of the channel, which a child can
//! delegate. It does not prove descendant cleanup or authorize a broker grant.
use std::io::{self, Read, Write};

pub const MAX_FRAME: usize = 1_048_576;

/// Forward one broker-protocol frame without interpreting its payload.
/// Clean EOF is distinguished from a truncated or oversized frame.
pub fn forward_frame(reader: &mut impl Read, writer: &mut impl Write) -> io::Result<bool> {
    let mut header = [0u8; 4];
    loop {
        match reader.read(&mut header[..1]) {
            Ok(0) => return Ok(false),
            Ok(1) => break,
            Ok(_) => unreachable!(),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
    reader.read_exact(&mut header[1..])?;
    let len = u32::from_be_bytes(header) as usize;
    if len > MAX_FRAME { return Err(io::Error::new(io::ErrorKind::InvalidData, "run channel frame exceeds limit")); }
    let mut payload = vec![0; len];
    reader.read_exact(&mut payload)?;
    writer.write_all(&header)?;
    writer.write_all(&payload)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn real_socket_frame_is_forwarded_without_modification() {
        use std::os::unix::net::UnixStream;
        let (mut sender, mut incoming) = UnixStream::pair().unwrap();
        let (mut outgoing, mut receiver) = UnixStream::pair().unwrap();
        let message = br#"{"type":"challenge","id":"id","nonce":"00"}"#;
        sender.write_all(&(message.len() as u32).to_be_bytes()).unwrap();
        sender.write_all(message).unwrap();
        assert!(forward_frame(&mut incoming, &mut outgoing).unwrap());
        let mut actual = vec![0; message.len() + 4]; receiver.read_exact(&mut actual).unwrap();
        assert_eq!(&actual[..4], &(message.len() as u32).to_be_bytes());
        assert_eq!(&actual[4..], message);
    }
    #[test]
    fn eof_truncation_and_oversize_are_distinct() {
        assert!(!forward_frame(&mut &b""[..], &mut Vec::new()).unwrap());
        let mut output = Vec::new();
        assert_eq!(forward_frame(&mut &b"\0\0"[..], &mut output).unwrap_err().kind(), io::ErrorKind::UnexpectedEof);
        assert!(output.is_empty());
        assert_eq!(forward_frame(&mut &((MAX_FRAME as u32 + 1).to_be_bytes())[..], &mut output).unwrap_err().kind(), io::ErrorKind::InvalidData);
        assert!(output.is_empty());
        assert_eq!(forward_frame(&mut &b"\0\0\0\x02x"[..], &mut output).unwrap_err().kind(), io::ErrorKind::UnexpectedEof);
        assert!(output.is_empty());
    }
}
