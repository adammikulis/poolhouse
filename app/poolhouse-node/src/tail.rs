//! Poolhouse's own Tailscale node inside this process: the Rust side of the library `app/poolhouse-tail` builds. It is only a
//! way to reach a device; who may do what is decided by pool membership and the node's own TLS, as on a local network.

use std::ffi::{c_char, c_int, c_longlong, c_void, CStr, CString};
use std::io;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use libloading::Library;
use serde_json::Value;

use crate::error::{Error, Result};

type Failure = *mut *mut c_char;

/// The library's functions (`cshared/main.go`). The library stays loaded for the life of the process: a Go runtime cannot be
/// unloaded.
struct Api {
    start: unsafe extern "C" fn(*const c_char, *const c_char, *const c_char, *const c_char, Failure) -> c_longlong,
    status: unsafe extern "C" fn(c_longlong, Failure) -> *mut c_char,
    listen: unsafe extern "C" fn(c_longlong, c_int, Failure) -> c_longlong,
    accept: unsafe extern "C" fn(c_longlong, Failure) -> c_longlong,
    dial: unsafe extern "C" fn(c_longlong, *const c_char, c_int, Failure) -> c_longlong,
    caller: unsafe extern "C" fn(c_longlong, c_longlong, Failure) -> *mut c_char,
    read: unsafe extern "C" fn(c_longlong, *mut c_void, c_int, Failure) -> c_int,
    write: unsafe extern "C" fn(c_longlong, *const c_void, c_int, Failure) -> c_int,
    close: unsafe extern "C" fn(c_longlong, Failure) -> c_int,
    set_interfaces: unsafe extern "C" fn(*const c_char, Failure) -> c_int,
    free: unsafe extern "C" fn(*mut c_char),
}

impl Api {
    fn load(path: &Path) -> Result<Api> {
        let missing = |error: libloading::Error| Error::Invalid(format!("the Tailscale library did not load: {error}"));
        // SAFETY: the library is the one `tail_build.py` builds; its initialiser starts the Go runtime and nothing else.
        let library: &'static Library = Box::leak(Box::new(unsafe { Library::new(path) }.map_err(missing)?));
        macro_rules! symbol {
            ($name:literal) => {
                // SAFETY: the types of `Api` are the C signatures the library exports under these names.
                *unsafe { library.get($name) }.map_err(missing)?
            };
        }
        Ok(Api {
            start: symbol!(b"ph_tail_start\0"),
            status: symbol!(b"ph_tail_status\0"),
            listen: symbol!(b"ph_tail_listen\0"),
            accept: symbol!(b"ph_tail_accept\0"),
            dial: symbol!(b"ph_tail_dial\0"),
            caller: symbol!(b"ph_tail_caller\0"),
            read: symbol!(b"ph_tail_read\0"),
            write: symbol!(b"ph_tail_write\0"),
            close: symbol!(b"ph_tail_close\0"),
            set_interfaces: symbol!(b"ph_tail_set_interfaces\0"),
            free: symbol!(b"ph_tail_free\0"),
        })
    }

    /// The text the library returned, which is then freed.
    fn take(&self, owned: *mut c_char) -> String {
        if owned.is_null() {
            return String::new();
        }
        // SAFETY: a non-null string from the library is NUL-terminated and belongs to the caller until freed here.
        unsafe {
            let text = CStr::from_ptr(owned).to_string_lossy().into_owned();
            (self.free)(owned);
            text
        }
    }

    fn call<T>(&self, run: impl FnOnce(Failure) -> T, failed: impl FnOnce(&T) -> bool) -> Result<T> {
        let mut failure: *mut c_char = std::ptr::null_mut();
        let out = run(&mut failure);
        let why = self.take(failure);
        if failed(&out) {
            return Err(Error::Invalid(format!("Tailscale: {why}")));
        }
        Ok(out)
    }

    fn json(&self, run: impl FnOnce(Failure) -> *mut c_char) -> Result<Value> {
        let text = self.take(self.call(run, |out| out.is_null())?);
        serde_json::from_str(&text).map_err(|error| Error::Invalid(format!("Tailscale answered {error}")))
    }
}

/// A number the library names a node, listener or connection by; dropping it closes what it names.
struct Handle {
    api: Arc<Api>,
    number: c_longlong,
}

impl Handle {
    fn open(api: &Arc<Api>, run: impl FnOnce(Failure) -> c_longlong) -> Result<Handle> {
        let number = api.call(run, |number| *number < 0)?;
        Ok(Handle { api: api.clone(), number })
    }
}

impl Drop for Handle {
    fn drop(&mut self) {
        // SAFETY: the number came from the library; closing it twice is refused there.
        unsafe { (self.api.close)(self.number, std::ptr::null_mut()) };
    }
}

fn text(value: &str) -> Result<CString> {
    CString::new(value).map_err(|_| Error::Invalid("a NUL byte in a text for Tailscale".into()))
}

fn milliseconds(of: Duration) -> c_int {
    c_int::try_from(of.as_millis()).unwrap_or(c_int::MAX)
}

/// Hands the library the network interfaces (`ph_tail_set_interfaces`), which Android keeps from it.
pub fn set_interfaces(library: &Path, json: &str) -> Result<()> {
    let api = Api::load(library)?;
    let json = text(json)?;
    // SAFETY: a NUL-terminated string that outlives the call.
    api.call(|failure| unsafe { (api.set_interfaces)(json.as_ptr(), failure) }, |code| *code < 0)?;
    Ok(())
}

/// This device on the tailnet.
pub struct Tail(Handle);

impl Tail {
    /// Loads `library` and starts the node that keeps its state in `state`. `control` is empty for Tailscale's own server, and
    /// `auth_key` empty when a person signs in with the link in `status`.
    pub fn start(library: &Path, state: &Path, device: &str, control: &str, auth_key: &str) -> Result<Tail> {
        let api = Arc::new(Api::load(library)?);
        let state = text(state.to_str().ok_or_else(|| Error::Invalid("the state folder is not UTF-8".into()))?)?;
        let (device, control, auth_key) = (text(device)?, text(control)?, text(auth_key)?);
        // SAFETY: four NUL-terminated strings that outlive the call.
        let node = Handle::open(&api, |failure| unsafe {
            (api.start)(state.as_ptr(), device.as_ptr(), control.as_ptr(), auth_key.as_ptr(), failure)
        })?;
        Ok(Tail(node))
    }

    /// `state`, `sign_in_url`, `dns_name`, `addresses`, `key_expires`, `expired`.
    pub fn status(&self) -> Result<Value> {
        // SAFETY: the node's own number.
        self.0.api.json(|failure| unsafe { (self.0.api.status)(self.0.number, failure) })
    }

    pub fn listen(&self, port: u16) -> Result<TailListener> {
        // SAFETY: the node's own number.
        Ok(TailListener(Handle::open(&self.0.api, |failure| unsafe {
            (self.0.api.listen)(self.0.number, c_int::from(port), failure)
        })?))
    }

    /// Connects to `host:port` of a tailnet address or `.ts.net` name.
    pub fn dial(&self, address: &str, within: Duration) -> Result<TailStream> {
        let address = text(address)?;
        // SAFETY: the node's own number and a NUL-terminated string that outlives the call.
        Ok(TailStream(Handle::open(&self.0.api, |failure| unsafe {
            (self.0.api.dial)(self.0.number, address.as_ptr(), milliseconds(within), failure)
        })?))
    }

    /// Who Tailscale says is at the far end. For logs and limits; it admits nobody.
    pub fn caller(&self, stream: &TailStream) -> Result<Value> {
        // SAFETY: the node's and the connection's own numbers.
        self.0.api.json(|failure| unsafe { (self.0.api.caller)(self.0.number, stream.0.number, failure) })
    }
}

pub struct TailListener(Handle);

impl TailListener {
    /// Ends a waiting `accept`.
    pub fn close(&self) {
        // SAFETY: the listener's own number; closing it again is refused there.
        unsafe { (self.0.api.close)(self.0.number, std::ptr::null_mut()) };
    }

    /// Waits for the next connection.
    pub fn accept(&self) -> Result<TailStream> {
        // SAFETY: the listener's own number.
        Ok(TailStream(Handle::open(&self.0.api, |failure| unsafe { (self.0.api.accept)(self.0.number, failure) })?))
    }
}

/// A connection over the tailnet: a byte stream the node's TLS runs inside.
pub struct TailStream(Handle);

/// A read or write the library ended: -2 is a passed deadline.
fn moved(api: &Api, run: impl FnOnce(Failure) -> c_int) -> io::Result<usize> {
    let mut failure: *mut c_char = std::ptr::null_mut();
    let count = run(&mut failure);
    let why = api.take(failure);
    match usize::try_from(count) {
        Ok(count) => Ok(count),
        Err(_) if count == -2 => Err(io::Error::new(io::ErrorKind::TimedOut, why)),
        Err(_) => Err(io::Error::other(why)),
    }
}

impl TailStream {
    /// Ends a waiting read or write.
    pub fn close(&self) {
        // SAFETY: the connection's own number; closing it again is refused there.
        unsafe { (self.0.api.close)(self.0.number, std::ptr::null_mut()) };
    }
}

impl io::Read for &TailStream {
    fn read(&mut self, buffer: &mut [u8]) -> io::Result<usize> {
        let length = c_int::try_from(buffer.len()).unwrap_or(c_int::MAX);
        if length == 0 {
            return Ok(0);
        }
        // SAFETY: the library writes at most `length` bytes into `buffer`.
        moved(&self.0.api, |failure| unsafe { (self.0.api.read)(self.0.number, buffer.as_mut_ptr().cast(), length, failure) })
    }
}

impl io::Write for &TailStream {
    fn write(&mut self, buffer: &[u8]) -> io::Result<usize> {
        let length = c_int::try_from(buffer.len()).unwrap_or(c_int::MAX);
        // SAFETY: the library reads at most `length` bytes of `buffer`.
        moved(&self.0.api, |failure| unsafe { (self.0.api.write)(self.0.number, buffer.as_ptr().cast(), length, failure) })
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}
