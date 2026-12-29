"""Fleet traffic off this machine is encrypted to the certificate the node authorizes."""

import asyncio
import contextlib
import os
import select
import socket
import ssl
import threading
import time
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from poolhouse import http, macauth
from poolhouse.client import sdk
from poolhouse.fleet import service_pool, tls
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.daemon import ALL_INTERFACES, load_or_create_token
from poolhouse.fleet.framing import Limited, LimitedServer
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.onboard.lan import primary_ip
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.fleet.service_pool import Pool
from poolhouse.windows_private import problem as windows_problem, restrict


@pytest.fixture(autouse=True)
def forget_pins():
    yield
    http._PINNED.clear()


def lan_address(*, real=False):
    """Where the daemon is reached: loopback, which pins and verifies a certificate the same; ``real`` is this machine's LAN address."""
    if not real:
        return "127.0.0.1"
    address = primary_ip()
    if not address or address.startswith("127."):
        pytest.skip("this machine has no address other than loopback")
    return address


@pytest.fixture
def service_authority(tmp_path, monkeypatch):
    """PLUMBING ONLY: the node's replies about the pool's compute services are canned at its wire (`service_pool.node_health.call`), so
    a test can add and remove services at will; the TLS, the daemons and the request signing around them are real."""
    client = tls.identity(tmp_path / "client", "client")
    monkeypatch.setattr(tls, "local", lambda: client)
    rows = [{"device": "1" * 64, "name": "client", "endpoint": "https://127.0.0.1:9444",
             "cert": client.der.hex(), "fingerprint": client.fingerprint, "generation": "1" * 32, "service": "compute", "role": "owner"}]
    server_nodes = {}
    def node(state, method, params=None):
        if method == "pool_status":
            return {"pool": "a" * 32, "fingerprint": server_nodes.get(str(state), "1" * 64)}
        if method == "service_members":
            return {"pool": "a" * 32, "services": [{"pool": "a" * 32, **row} for row in rows]}
        selected = [row for row in rows if row["fingerprint"] == params["fingerprint"]]
        if not selected:
            raise ValueError("service not authorized")
        return {"pool": "a" * 32, **selected[0]}
    monkeypatch.setattr(service_pool.node_health, "call", node)
    return rows, server_nodes


def serve(tmp_path, ident, authority, *, name="d", host="127.0.0.1", **daemon):
    root = tmp_path / name
    (root / "files").mkdir(parents=True)
    runner = JobRunner(root)
    owner = load_or_create_token(root)
    pool = Pool(root / "node")
    handler = make_handler(Daemon(runner, root / "files", owner, name=name, members=pool,
                                 service_identity=lambda: ident, **daemon))
    httpd = LimitedServer((host, 0), handler, tls=tls.member_context(ident, pool))
    rows, nodes = authority
    device = str(len(rows) + 1) * 64
    rows.append({"device": device, "name": name, "endpoint": f"https://127.0.0.1:{httpd.server_port}",
                 "cert": ident.der.hex(), "fingerprint": ident.fingerprint, "generation": "2" * 32, "service": "compute", "role": "owner"})
    nodes[str(pool.state)] = device
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = Pool().secret(ident.fingerprint)
    return httpd, runner, token


def stop(httpd, runner):
    runner.shutdown()
    httpd.shutdown()
    httpd.server_close()


# -- the certificate -------------------------------------------------------------------


def test_a_daemon_makes_a_certificate_once_and_keeps_it(tmp_path):
    first = tls.identity(tmp_path / "tls", "box")
    again = tls.identity(tmp_path / "tls", "box")
    assert again.der == first.der and first.fingerprint == again.fingerprint
    for path in (first.keyfile, tmp_path / "tls"):
        if os.name == "nt":
            assert windows_problem(path) == ""
        else:
            assert path.stat().st_mode & 0o077 == 0


def test_public_certificate_context_never_loads_a_client_identity(tmp_path, monkeypatch):
    ident = tls.identity(tmp_path / "tls", "box")

    def forbidden(*args, **kwargs):
        pytest.fail('Public certificate verification must not access a private identity')

    class PublicContext(ssl.SSLContext):
        load_cert_chain = forbidden

    monkeypatch.setattr(tls, 'local', forbidden)
    monkeypatch.setattr(tls, 'identity', forbidden)
    for _ in range(2):
        context = tls.certificate_context(ident.beacon, context_type=PublicContext)
        assert isinstance(context, PublicContext)
        assert context.minimum_version == ssl.TLSVersion.TLSv1_3
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is False
        assert len(context.get_ca_certs(binary_form=True)) == 1


def test_member_context_retains_explicit_private_identity_after_public_context(tmp_path, monkeypatch):
    ident = tls.identity(tmp_path / "tls", "box")
    loaded = []

    class MemberContext(ssl.SSLContext):
        def load_cert_chain(self, certfile, keyfile):
            loaded.append((certfile, keyfile))
            super().load_cert_chain(certfile, keyfile)

    monkeypatch.setattr(tls, 'local', lambda: pytest.fail('An explicit identity must not resolve another'))
    context = tls.pinned_context(ident.beacon, who=ident, context_type=MemberContext)
    assert isinstance(context, MemberContext)
    assert loaded == [(str(ident.certfile), str(ident.keyfile))]


@pytest.mark.skipif(os.name != "nt", reason="native Windows access control")
def test_a_private_key_granted_to_another_account_is_refused(tmp_path):
    import ntsecuritycon
    import win32security

    ident = tls.identity(tmp_path / "tls", "box")
    descriptor = win32security.GetNamedSecurityInfo(
        str(ident.keyfile), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION)
    acl = descriptor.GetSecurityDescriptorDacl()
    everyone = win32security.CreateWellKnownSid(win32security.WinWorldSid)
    acl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_GENERIC_READ, everyone)
    try:
        win32security.SetNamedSecurityInfo(
            str(ident.keyfile), win32security.SE_FILE_OBJECT, win32security.DACL_SECURITY_INFORMATION,
            None, None, acl, None)
        with pytest.raises(tls.TlsUnavailable, match="another account"):
            tls.identity(tmp_path / "tls", "box")
    finally:
        restrict(ident.keyfile)


@pytest.mark.skipif(os.name != "nt", reason="native Windows junctions")
def test_a_junction_identity_directory_is_refused_without_writing_a_key(tmp_path):
    import subprocess

    target = tmp_path / "target"
    target.mkdir()
    junction = tmp_path / "tls"
    created = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(target)],
                             capture_output=True, check=False)
    assert created.returncode == 0, created.stderr
    try:
        with pytest.raises(tls.TlsUnavailable, match="reparse point"):
            tls.identity(junction, "box")
        assert list(target.iterdir()) == []
    finally:
        junction.rmdir()


def test_a_certificate_close_to_its_end_is_made_again(tmp_path):
    now = time.time()
    old = tls.identity(tmp_path / "tls", "box", now=now - 70 * 86400, days=90)
    assert tls.identity(tmp_path / "tls", "box", now=now - 70 * 86400, days=90).der == old.der
    fresh = tls.identity(tmp_path / "tls", "box", now=now, days=90)
    assert fresh.der != old.der and fresh.not_after > now + 80 * 86400


def test_a_certificate_made_by_openssl_serves_just_as_well(tmp_path, monkeypatch, service_authority):
    import shutil

    if shutil.which("openssl") is None:
        pytest.skip("no openssl on this machine")
    monkeypatch.setattr(tls, "_with_cryptography", lambda *a: (_ for _ in ()).throw(ImportError()))
    ident = tls.identity(tmp_path / "tls", "viaopenssl")
    httpd, runner, token = serve(tmp_path, ident, service_authority)
    try:
        member = Member(f"https://127.0.0.1:{httpd.server_port}", token)
        http.pin(f"127.0.0.1:{httpd.server_port}", tls.pinned_context(ident.beacon))
        assert member.health()["ok"] is True
    finally:
        stop(httpd, runner)


def test_with_neither_cryptography_nor_openssl_the_error_says_what_to_install(tmp_path,
                                                                              monkeypatch):
    monkeypatch.setattr(tls, "_with_cryptography", lambda *a: (_ for _ in ()).throw(ImportError()))
    monkeypatch.setattr(tls.shutil, "which", lambda *_: None)
    with pytest.raises(tls.TlsUnavailable, match="fleet-tls"):
        tls.identity(tmp_path / "tls", "box")


@pytest.mark.parametrize("cancellable", [False, True])
def test_an_exact_pin_holds_whether_or_not_the_request_can_be_cancelled(tmp_path, cancellable):
    ident = tls.identity(tmp_path / "tls", "box")
    asked = []

    class Answering(BaseHTTPRequestHandler):
        timeout = 5

        def do_GET(self):
            asked.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    server = http.Server(("127.0.0.1", 0), Answering)
    # each connection shakes hands in its own thread, so a client that gives up never stalls the accept loop
    server.socket = tls.server_context(ident).wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        context = tls.certificate_context(ident.beacon, context_type=tls.ExactContext)
        context.expected_der = ident.der
        options = http.Options(tls_context=context)
        url = f"https://127.0.0.1:{server.server_port}/held"

        def scope():
            return http.cancel_scope(http.Cancellation()) if cancellable else contextlib.nullcontext()

        with scope(), http.open_stream(url, options=options) as response:
            assert response.read() == b"ok"
        context.expected_der = b"another device's certificate"
        with scope(), pytest.raises(http.ServerUnreachable, match="not the enrolled one"):
            http.open_stream(url, options=options)
        assert asked == ["/held"], "no request reaches a device that is not the enrolled one"
        with socket.create_connection(server.server_address[:2]) as raw, \
                context.wrap_socket(raw, do_handshake_on_connect=False) as early, \
                pytest.raises(ssl.SSLError, match="not been checked"):
            early.sendall(b"GET / HTTP/1.1\r\n\r\n")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@contextlib.contextmanager
def wire_server(ident, *, answer=b"", injected=b"", half_close=False):
    """A TLS server that keeps every byte the client put on the wire (``wire``) and what it read of it over TLS (``heard``).
    ``injected`` is written to the plain socket after the handshake, outside TLS; ``answer`` over TLS after a whole request.
    With ``half_close`` the server shuts its sending side after the handshake and goes on reading."""
    seen = SimpleNamespace(wire=bytearray(), heard=bytearray())
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(5)
    seen.address = listener.getsockname()[:2]

    def run():
        with contextlib.suppress(OSError):
            connection = listener.accept()[0]
            with connection:
                connection.settimeout(5)
                incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
                channel = tls.server_context(ident).wrap_bio(incoming, outgoing, server_side=True)
                secured = answered = False
                while block := connection.recv(65536):
                    seen.wire += block
                    incoming.write(block)
                    with contextlib.suppress(ssl.SSLError):   # more is wanted, or these bytes are not TLS
                        if not secured:
                            channel.do_handshake()
                            secured = True
                            connection.sendall(outgoing.read() + injected)
                            if half_close:
                                connection.shutdown(socket.SHUT_WR)
                        while piece := channel.read(65536):
                            seen.heard += piece
                    if answer and not answered and b"\r\n\r\n" in seen.heard:
                        channel.write(answer)
                        answered = True
                    if pending := outgoing.read():   # even an empty send fails once this side is shut
                        connection.sendall(pending)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        yield seen
    finally:
        thread.join(timeout=10)
        listener.close()


def while_shutting_down(monkeypatch, then):
    """Run ``then`` where a second thread using a TLS socket would be: at the plain socket's shutdown, which
    `ssl.SSLSocket.shutdown` reaches only after dropping the TLS object. ``then``'s outcome is returned in a list."""
    real, outcome = socket.socket.shutdown, []

    def shutdown(sock, how):
        if isinstance(sock, ssl.SSLSocket) and not outcome:
            try:
                then(sock)
            except Exception as exc:  # noqa: BLE001 - the outcome is what the test asserts
                outcome.append(exc)
            else:
                outcome.append(None)
        real(sock, how)

    monkeypatch.setattr(socket.socket, "shutdown", shutdown, raising=False)
    return outcome


def exact_context(ident):
    context = tls.certificate_context(ident.beacon, context_type=tls.ExactContext)
    context.expected_der = ident.der
    return context


def _sendfile(sock, tmp_path):
    source = tmp_path / "rows"
    source.write_bytes(b"SECRET")
    with source.open("rb") as file:
        sock.sendfile(file)


@pytest.mark.parametrize("send", [
    lambda sock, _: sock.send(b"SECRET"), lambda sock, _: sock.sendall(b"SECRET"), lambda sock, _: sock.write(b"SECRET"),
    lambda sock, _: sock.sendto(b"SECRET", sock.getpeername()), _sendfile,
], ids=["send", "sendall", "write", "sendto", "sendfile"])
def test_a_pinned_socket_sends_nothing_in_the_clear_once_its_tls_is_gone(tmp_path, monkeypatch, send):
    ident = tls.identity(tmp_path / "tls", "box")
    with wire_server(ident) as server:
        outcome = while_shutting_down(monkeypatch, lambda sock: send(sock, tmp_path))
        with socket.create_connection(server.address) as raw, exact_context(ident).wrap_socket(raw) as pinned:
            pinned.shutdown(socket.SHUT_RDWR)
    assert b"SECRET" not in server.wire
    assert isinstance(outcome[0], ssl.SSLError), outcome


@pytest.mark.parametrize("receive", [
    lambda sock: sock.recv(6), lambda sock: sock.recv_into(bytearray(6)), lambda sock: sock.read(6),
    lambda sock: sock.recvfrom(6),
], ids=["recv", "recv_into", "read", "recvfrom"])
def test_a_pinned_socket_takes_nothing_in_the_clear_once_its_tls_is_gone(tmp_path, monkeypatch, receive):
    ident = tls.identity(tmp_path / "tls", "box")

    def take(sock):
        assert select.select([sock], [], [], 5)[0], "bytes are waiting on the plain socket"
        return receive(sock)

    with wire_server(ident, injected=b"FORGED") as server:
        outcome = while_shutting_down(monkeypatch, take)
        with socket.create_connection(server.address) as raw, exact_context(ident).wrap_socket(raw) as pinned:
            assert select.select([pinned], [], [], 5)[0]
            pinned.shutdown(socket.SHUT_RDWR)
    assert isinstance(outcome[0], ssl.SSLError), outcome


@pytest.mark.parametrize("use", [
    lambda sock: sock.read(1), lambda sock: sock.write(b"x"), lambda sock: sock.send(b"x"),
    lambda sock: sock.recv(1), lambda sock: sock.recv_into(bytearray(1)),
], ids=["read", "write", "send", "recv", "recv_into"])
def test_a_pinned_socket_moves_nothing_before_the_leaf_is_checked(tmp_path, use):
    ident = tls.identity(tmp_path / "tls", "box")
    with wire_server(ident) as server, socket.create_connection(server.address) as raw, \
            exact_context(ident).wrap_socket(raw, do_handshake_on_connect=False) as early, \
            pytest.raises(ssl.SSLError, match="not been checked"):
        use(early)
    assert server.wire == b""


def test_a_pinned_context_gives_no_memory_bio(tmp_path):
    context = exact_context(tls.identity(tmp_path / "tls", "box"))
    with pytest.raises(ssl.SSLError, match="sockets only"):
        context.wrap_bio(ssl.MemoryBIO(), ssl.MemoryBIO())


@pytest.mark.parametrize(("ends", "said"), [
    (lambda control, sock: control.set(), None),
    (lambda control, sock: sock.close(), "during the handshake"),
], ids=["cancelled", "closed"])
def test_a_pinned_connection_ended_as_its_handshake_ends_is_an_ordinary_failed_request(tmp_path, monkeypatch, ends, said):
    ident = tls.identity(tmp_path / "tls", "box")
    control, real = http.Cancellation(), ssl.SSLSocket.do_handshake

    def then_ended(sock, block=False):
        real(sock, block)
        ends(control, sock)

    with wire_server(ident) as server:
        monkeypatch.setattr(ssl.SSLSocket, "do_handshake", then_ended)
        url = f"https://127.0.0.1:{server.address[1]}/held"
        with http.cancel_scope(control), pytest.raises(http.ServerUnreachable, match=said):
            http.open_stream(url, options=http.Options(tls_context=exact_context(ident)))
    assert server.heard == b""


def test_cancelling_a_request_sends_nothing_in_the_clear(tmp_path, monkeypatch):
    """Any context, pinned or not: the cancel is another thread's, and a send may be running."""
    ident = tls.identity(tmp_path / "tls", "box")
    control = http.Cancellation()
    with wire_server(ident, answer=b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nab") as server:
        outcome = while_shutting_down(monkeypatch, lambda sock: sock.sendall(b"SECRET"))
        options = http.Options(tls_context=tls.certificate_context(ident.beacon))
        with http.cancel_scope(control):
            response = http.open_stream(f"https://127.0.0.1:{server.address[1]}/held", options=options)
        control.set()
        response.close()
    assert outcome == [None]
    assert b"SECRET" not in server.wire and b"SECRET" in server.heard


def test_a_cancel_after_the_server_shut_its_side_leaves_the_tls_on(tmp_path, monkeypatch):
    """macOS then refuses to shut both directions at once, and ``close`` drops the TLS object under a running send."""
    ident = tls.identity(tmp_path / "tls", "box")
    control, real, sent = http.Cancellation(), socket.socket._real_close, []

    def closing(sock):   # where a send on another thread is once ``close`` has dropped the TLS object
        if isinstance(sock, ssl.SSLSocket) and not sent:
            sent.append(sock)
            with contextlib.suppress(OSError):
                sock.sendall(b"SECRET")
        real(sock)

    with wire_server(ident, half_close=True) as server, socket.create_connection(server.address) as raw, \
            tls.certificate_context(ident.beacon).wrap_socket(raw) as secured:
        assert secured.recv(1) == b"", "the server has shut its side and still reads"
        monkeypatch.setattr(socket.socket, "_real_close", closing)
        control.bind(secured)
        control.set()
        left = secured.cipher(), secured.fileno()
        with pytest.raises(OSError):
            secured.sendall(b"SECRET")
    assert b"SECRET" not in server.wire
    assert left[0] and left[1] >= 0, "the TLS object stays, and the descriptor is the owner's to free"


@contextlib.contextmanager
def tls_pair(ident):
    """Both ends of one handshaken TLS connection over loopback."""
    with socket.create_server(("127.0.0.1", 0)) as listener, \
            socket.create_connection(listener.getsockname()[:2], timeout=5) as plain:
        accepted = listener.accept()[0]
        accepted.settimeout(5)
        with tls.server_context(ident).wrap_socket(accepted, server_side=True, do_handshake_on_connect=False) as server:
            shake = threading.Thread(target=server.do_handshake)
            shake.start()
            with tls.certificate_context(ident.beacon).wrap_socket(plain) as client:
                shake.join(timeout=5)
                yield server, client


def test_the_header_deadline_hangs_up_without_sending_in_the_clear(tmp_path, monkeypatch):
    with tls_pair(tls.identity(tmp_path / "tls", "box")) as (server, client):
        outcome = while_shutting_down(monkeypatch, lambda sock: sock.sendall(b"SECRET"))
        Limited._hang_up(SimpleNamespace(connection=server))
        wire = bytearray()
        while block := socket.socket.recv(client, 65536):   # as it came, not through TLS
            wire += block
    assert outcome == [None]
    assert b"SECRET" not in wire


def test_an_sdk_body_closed_under_a_read_gives_that_read_no_raw_bytes(tmp_path, monkeypatch):
    with tls_pair(tls.identity(tmp_path / "tls", "box")) as (server, client):
        server.sendall(b"SECRET")
        assert select.select([client], [], [], 5)[0]
        read = []
        outcome = while_shutting_down(monkeypatch, lambda sock: read.append(sock.recv(6)))
        response = SimpleNamespace(fp=SimpleNamespace(raw=SimpleNamespace(_sock=client)), close=lambda: None)
        asyncio.run(sdk._Body(response).aclose())
    assert outcome == [None]
    assert read == [b"SECRET"]


def test_closing_an_sdk_body_frees_no_descriptor_under_its_connection(tmp_path):
    path = tmp_path / "unrelated"
    path.write_bytes(b"UNTOUCHED")
    with tls_pair(tls.identity(tmp_path / "tls", "box")) as (_server, client):
        client.settimeout(None)
        response = SimpleNamespace(fp=SimpleNamespace(raw=SimpleNamespace(_sock=client)),
                                   close=lambda: None)   # the owner has not closed it yet
        asyncio.run(sdk._Body(response).aclose())
        number = os.open(path, os.O_RDWR)
        try:
            with contextlib.suppress(OSError):
                client.sendall(b"SECRET")
        finally:
            os.close(number)
    assert path.read_bytes() == b"UNTOUCHED"


def test_closing_an_sdk_body_ends_a_read_that_is_waiting_and_then_closes_it(tmp_path):
    with tls_pair(tls.identity(tmp_path / "tls", "box")) as (server, client):
        client.settimeout(20)
        server.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n")
        response = HTTPResponse(client)
        response.begin()
        client.close()   # as urllib does once the response holds the file

        async def run():
            reading = asyncio.create_task(asyncio.to_thread(response.read1, 4096))
            await asyncio.sleep(0.3)
            began = time.monotonic()
            await sdk._Body(response).aclose()
            with contextlib.suppress(OSError):   # the read ends, with no bytes or with the error of a shut socket
                assert await reading == b""
            assert time.monotonic() - began < 5

        asyncio.run(run())
        assert response.fp is None and client.fileno() == -1, "the owner's close freed the descriptor"


# -- talking to it ----------------------------------------------------------------------


def test_a_pinned_member_is_served_over_tls_and_the_request_is_signed_inside_it(tmp_path, service_authority):
    ident = tls.identity(tmp_path / "tls", "d")
    httpd, runner, token = serve(tmp_path, ident, service_authority)
    try:
        port = httpd.server_port
        http.pin(f"{lan_address()}:{port}", tls.pinned_context(ident.beacon))
        member = Member(f"https://{lan_address()}:{port}", token)
        assert member.health()["name"] == "d"
        assert member.jobs() == []
    finally:
        stop(httpd, runner)


def test_a_certificate_other_than_the_pinned_one_is_refused(tmp_path, service_authority):
    ident = tls.identity(tmp_path / "real", "d")
    impostor = tls.identity(tmp_path / "impostor", "d")
    httpd, runner, token = serve(tmp_path, impostor, service_authority)
    try:
        port = httpd.server_port
        http.pin(f"{lan_address()}:{port}", tls.pinned_context(ident.beacon))
        with pytest.raises(http.ServerUnreachable):
            http.request_json(f"https://{lan_address()}:{port}/health", options=http.Options(token=token))
    finally:
        stop(httpd, runner)


def test_a_certificate_that_has_been_rotated_since_the_beacon_is_refused(tmp_path, service_authority):
    old = tls.identity(tmp_path / "tls", "d", now=time.time() - 70 * 86400, days=90)
    renewed = tls.identity(tmp_path / "tls", "d", days=90)
    assert renewed.der != old.der
    httpd, runner, token = serve(tmp_path, renewed, service_authority)
    try:
        port = httpd.server_port
        http.pin(f"{lan_address()}:{port}", tls.pinned_context(old.beacon))
        with pytest.raises(http.ServerUnreachable):
            http.request_json(f"https://{lan_address()}:{port}/health", options=http.Options(token=token))
        http.pin(f"{lan_address()}:{port}", tls.pinned_context(renewed.beacon))
        assert Member(f"https://{lan_address()}:{port}", token).health()["ok"]
    finally:
        stop(httpd, runner)


def test_an_expired_certificate_is_refused_even_when_it_is_the_pinned_one(tmp_path, service_authority):
    expired = tls.identity(tmp_path / "tls", "d", now=time.time() - 200 * 86400, days=90)
    httpd, runner, token = serve(tmp_path, expired, service_authority)
    try:
        port = httpd.server_port
        http.pin(f"{lan_address()}:{port}", tls.pinned_context(expired.beacon))
        with pytest.raises(MemberError, match="unreachable"):
            Member(f"https://{lan_address()}:{port}", token).health()
    finally:
        stop(httpd, runner)


def test_a_member_that_was_never_pinned_is_not_trusted_on_sight(tmp_path, service_authority):
    ident = tls.identity(tmp_path / "tls", "d")
    httpd, runner, token = serve(tmp_path, ident, service_authority)
    try:
        service_authority[0].pop()
        with pytest.raises(PermissionError, match="current node-authorized"):
            Member(f"https://{lan_address()}:{httpd.server_port}", token).health()
    finally:
        stop(httpd, runner)


@pytest.mark.lan_network
def test_plain_http_from_another_machine_is_dropped_but_this_machine_may_use_it(tmp_path, service_authority):
    ident = tls.identity(tmp_path / "tls", "d")
    httpd, runner, _ = serve(tmp_path, ident, service_authority, host=ALL_INTERFACES)
    try:
        port = httpd.server_port
        with socket.create_connection((lan_address(real=True), port), timeout=5) as sock:
            sock.sendall(b"GET /health HTTP/1.0\r\n\r\n")
            with contextlib.suppress(ConnectionResetError):
                assert sock.recv(100) == b""
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(b"GET /health HTTP/1.0\r\n\r\n")
            assert sock.recv(12).startswith(b"HTTP/1.")
    finally:
        stop(httpd, runner)


def test_a_request_signed_for_one_pool_is_refused_by_another_over_tls(tmp_path, service_authority):
    ident = tls.identity(tmp_path / "tls", "d")
    httpd, runner, token = serve(tmp_path, ident, service_authority)
    try:
        port = httpd.server_port
        context = tls.pinned_context(ident.beacon)
        other = macauth.derive(b"another-pools-key-of-32-bytes!")
        http.pin(f"{lan_address()}:{port}", context)
        with pytest.raises(http.ServerError, match="401"):
            http.request_json(f"https://{lan_address()}:{port}/jobs", options=http.Options(token=other))
        # the daemon's own request, replayed byte for byte on a second connection
        url = f"https://{lan_address()}:{port}/jobs"
        sent = macauth.sign(token, "GET", url, None)
        raw = (f"GET /jobs HTTP/1.1\r\nHost: {lan_address()}:{port}\r\nAuthorization: "
               f"{sent['Authorization']}\r\nConnection: close\r\n\r\n").encode()
        replies = []
        for _ in range(2):
            with socket.create_connection((lan_address(), port), timeout=5) as sock, \
                    context.wrap_socket(sock) as secure:
                secure.sendall(raw)
                replies.append(int(secure.recv(20).split()[1]))
        assert replies == [200, 401]
    finally:
        stop(httpd, runner)
