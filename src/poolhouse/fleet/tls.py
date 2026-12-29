"""Transport security for fleet traffic: a self-signed certificate per daemon, pinned by the
machines that talk to it.

A device makes its own certificate (`identity`) and is that certificate: it is pinned at joining
and listed in the node's authorized compute services (`fleet.service_pool`), it is what the device presents as a
client and what its daemon serves. A client trusts the one certificate it was told to and no
other (`pinned_context`): no certificate authority and no first-use trust. A server asks every
client for its certificate and completes the handshake only with one that is a member
(`member_context`); a member that is revoked afterwards is refused at its next request.

Nothing turns this off: a link off this machine is TLS 1.3 or it is not made.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import os
import shutil
import socket
import ssl
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from poolhouse import home
from poolhouse.files import write_json
from poolhouse.windows_private import problem as windows_problem, restrict

__all__ = ["Identity", "Members", "TlsUnavailable", "device_directory", "identity", "local",
           "member_context", "pinned_context", "present", "server_context"]

VALID_DAYS = 3650
"""A device certificate is an identity pinned by the people it was joined with, not a session
credential: it lasts ten years and a replacement is a new join."""
RENEW_DAYS = 30
INSTALL = "pip install 'poolhouse[fleet-tls]' (the cryptography package), or put openssl on PATH"


class TlsUnavailable(RuntimeError):
    """No way to make a certificate here."""


@dataclass(frozen=True, slots=True)
class Identity:
    """A daemon's certificate and key on disk, and the certificate as members receive it."""

    certfile: Path
    keyfile: Path
    der: bytes
    not_after: float

    @property
    def beacon(self) -> str:
        """The certificate for a beacon: base64 of its DER."""
        return base64.b64encode(self.der).decode()

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.der).hexdigest()


def _with_cryptography(name: str, now: float, days: float) -> tuple[bytes, bytes]:
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    who = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name[:60] or "poolhouse")])
    start = dt.datetime.fromtimestamp(now - 3600, dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(who).issuer_name(who)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(start).not_valid_after(start + dt.timedelta(days=days, hours=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, content_commitment=False,
                key_encipherment=False, data_encipherment=False, key_agreement=False,
                crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM),
            key.private_bytes(serialization.Encoding.PEM,
                              serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


def _with_openssl(name: str, days: float) -> tuple[bytes, bytes]:
    exe = shutil.which("openssl")
    if exe is None:
        raise TlsUnavailable(f"cannot make a certificate: {INSTALL}")
    with tempfile.TemporaryDirectory() as tmp:
        cert, key = Path(tmp, "c.pem"), Path(tmp, "k.pem")
        done = subprocess.run(
            [exe, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
             "-nodes", "-keyout", str(key), "-out", str(cert), "-days", str(max(1, int(days))),
             "-subj", f"/CN={''.join(c for c in name if c.isalnum() or c in '-.') or 'poolhouse'}",
             "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
             "-addext", "keyUsage=critical,digitalSignature,keyCertSign"],
            capture_output=True, text=True, timeout=60, check=False)
        if done.returncode != 0:
            raise TlsUnavailable(f"openssl could not make a certificate: {done.stderr[-300:]}")
        return cert.read_bytes(), key.read_bytes()


def _make(name: str, now: float, days: float) -> tuple[bytes, bytes]:
    try:
        return _with_cryptography(name, now, days)
    except ImportError:
        return _with_openssl(name, days)


def _plain(path: Path) -> None:
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (os.name == "nt" and
                info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise TlsUnavailable(f"TLS path is a symlink or Windows reparse point: {candidate}")


def _private(path: Path, mode: int) -> None:
    _plain(path)
    if os.name == "nt":
        restrict(path)
        if reason := windows_problem(path):
            raise TlsUnavailable(f"TLS path {path} {reason}")
    else:
        path.chmod(mode)


def identity(root: Path, name: str, *, now: float | None = None,
             days: float = VALID_DAYS, renew_days: float = RENEW_DAYS) -> Identity:
    """Return this daemon's certificate and account-private key, renewing near expiry."""
    now = time.time() if now is None else now
    _plain(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    _private(root, 0o700)
    certfile, keyfile, meta = root / "cert.pem", root / "key.pem", root / "cert.json"
    for path in (certfile, keyfile, meta):
        _plain(path)
    if keyfile.exists():
        reason = (windows_problem(keyfile) if os.name == "nt" else
                  "permits another account" if keyfile.stat().st_mode & 0o077 else "")
        if reason:
            raise TlsUnavailable(f"TLS private key {keyfile} {reason}")
    with contextlib.suppress(OSError, ValueError, KeyError):
        held = json.loads(meta.read_text())
        if float(held["not_after"]) - now > renew_days * 86400 and keyfile.is_file():
            pem = certfile.read_text()
            return Identity(certfile, keyfile, ssl.PEM_cert_to_DER_cert(pem),
                            float(held["not_after"]))
    cert_pem, key_pem = _make(name, now, days)
    der = ssl.PEM_cert_to_DER_cert(cert_pem.decode())
    for path, data in ((keyfile, key_pem), (certfile, cert_pem)):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        _private(path, 0o600)
    not_after = now + days * 86400
    write_json(meta, {"not_after": not_after, "fingerprint": hashlib.sha256(der).hexdigest()})
    return Identity(certfile, keyfile, der, not_after)


def server_context(ident: Identity) -> ssl.SSLContext:
    """The context a listener answers TLS clients with, asking none for a certificate: TLS 1.3
    or nothing. Joining and installing use it, since their clients are not members yet."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(str(ident.certfile), str(ident.keyfile))
    return ctx


def _partial(ctx: ssl.SSLContext) -> None:
    """Trust a self-signed certificate that is itself listed as the anchor."""
    ctx.verify_flags = (ctx.verify_flags | ssl.VERIFY_X509_PARTIAL_CHAIN) & ~ssl.VERIFY_X509_STRICT


class Members(Protocol):
    """What `member_context` reads from the node's authorized compute services."""

    def stamp(self) -> Hashable: ...

    def certs_pem(self) -> str: ...


def member_context(ident: Identity, members: Members, *, required: bool = False, fresh_s: float = 0.0) -> Callable[[], ssl.SSLContext]:
    """A daemon's server context: TLS 1.3, and a client that presents a certificate must present
    a member's. The context is made again whenever the record changes, so a device that is
    revoked fails its next handshake; a client with no certificate still completes the
    handshake (a phone, a browser) and is held to its own credential by the request check,
    unless a certificate is ``required``. The record is read again only ``fresh_s`` after the last reading."""
    built: list[Any] = [None, None, 0.0]
    guard = threading.Lock()

    def current() -> ssl.SSLContext:
        with guard:
            if built[1] is not None and time.monotonic() < built[2]:
                return built[1]
        stamp, until = members.stamp(), time.monotonic() + fresh_s
        with guard:
            built[2] = until
            if built[1] is None or built[0] != stamp:
                ctx = server_context(ident)
                ctx.verify_mode = ssl.CERT_REQUIRED if required else ssl.CERT_OPTIONAL
                _partial(ctx)
                if pem := members.certs_pem():
                    ctx.load_verify_locations(cadata=pem)
                built[:2] = [stamp, ctx]
            return built[1]

    return current


_PRESENTED: Identity | None = None


def present(ident: Identity | None) -> None:
    """Say which identity this process shows as a client from now on (a daemon says its own)."""
    global _PRESENTED
    _PRESENTED = ident


def device_directory() -> Path:
    """Where this machine's own identity lives."""
    return home.state("onboard", "tls")


def local() -> Identity:
    """This machine's identity: the one it presents as a client, made on first use."""
    return _PRESENTED or identity(device_directory(), socket.gethostname())


def _no_flags(flags: int) -> None:
    if flags:
        raise ValueError('non-zero flags are not allowed on a TLS socket')


class _ExactSocket(ssl.SSLSocket):
    """Checks the leaf it was shown as the handshake ends, whoever starts it (a cancellable request starts its own), and
    moves bytes only through TLS after that. `ssl.SSLSocket`'s own `sendall`, `recv` and the rest use the plain socket
    once the TLS object is gone (a shutdown or close, on this thread or another), which would send or take in the clear."""

    checked = False

    def do_handshake(self, block: bool = False) -> None:
        try:
            super().do_handshake(block)
            shown = self.getpeercert(binary_form=True)
        except AttributeError as exc:   # another thread's cancel took the TLS object meanwhile
            raise ssl.SSLError('The connection closed during the handshake.') from exc
        expected = self.context.expected_der
        if not expected or not hmac.compare_digest(shown, expected):
            self.close()
            raise ssl.SSLError('The certificate is not the enrolled one.')
        self.checked = True

    def _over_tls(self, move: Callable[..., Any], *args: Any) -> Any:
        if not self.checked:
            raise ssl.SSLError('The certificate has not been checked.')
        try:
            return move(*args)
        except (ValueError, AttributeError) as exc:
            if self._sslobj is not None:
                raise
            raise ssl.SSLError('The connection is closed.') from exc

    def read(self, len: int = 1024, buffer=None):
        return self._over_tls(super().read, len, buffer)

    def write(self, data) -> int:
        return self._over_tls(super().write, data)

    def send(self, data, flags: int = 0) -> int:
        _no_flags(flags)
        return self.write(data)

    def sendall(self, data, flags: int = 0) -> None:
        _no_flags(flags)
        with memoryview(data) as view, view.cast('B') as rest:
            sent = 0
            while sent < len(rest):
                sent += self.send(rest[sent:])

    def sendfile(self, file, offset: int = 0, count: int | None = None) -> int:
        return self._sendfile_use_send(file, offset, count)

    def recv(self, buflen: int = 1024, flags: int = 0) -> bytes:
        _no_flags(flags)
        return self.read(buflen)

    def recv_into(self, buffer, nbytes: int | None = None, flags: int = 0) -> int:
        _no_flags(flags)
        if nbytes is None:
            with memoryview(buffer) as view:
                nbytes = view.nbytes or 1024
        return self.read(nbytes, buffer)

    def sendto(self, *args: Any) -> int:
        raise ssl.SSLError('A pinned connection has no datagram calls.')

    recvfrom = recvfrom_into = sendto


class ExactContext(ssl.SSLContext):
    """A fixed holder checks the exact enrolled leaf before any application bytes."""

    expected_der: bytes = b''
    sslsocket_class = _ExactSocket

    def wrap_bio(self, incoming, outgoing, server_side=False, server_hostname=None, session=None):
        """A memory BIO has no point where the leaf is checked, so a pinned context gives none."""
        raise ssl.SSLError('A pinned context wraps sockets only.')


def certificate_context(cert: str, *, context_type: type[ssl.SSLContext] = ssl.SSLContext) -> ssl.SSLContext:
    """Trust the public certificate without loading or creating a client identity."""
    pem = ssl.DER_cert_to_PEM_cert(base64.b64decode(cert))
    ctx = context_type(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_REQUIRED
    _partial(ctx)
    ctx.load_verify_locations(cadata=pem)
    return ctx


def pinned_context(cert: str, *, who: Identity | None = None,
                   context_type: type[ssl.SSLContext] = ssl.SSLContext) -> ssl.SSLContext:
    """Trust the certificate and present ``who`` (this machine's identity unless said)."""
    ctx = certificate_context(cert, context_type=context_type)
    with contextlib.suppress(TlsUnavailable, OSError):
        caller = who or local()
        ctx.load_cert_chain(str(caller.certfile), str(caller.keyfile))
    return ctx
