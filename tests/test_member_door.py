"""A daemon started with no flag answers the members of its pool, and nobody else, while this device is in one; two real nodes.

The members' address is stood in for by 127.0.0.2, so nothing here listens on the network. PLUMBING ONLY: the model server the daemon
starts is the canned protocol server (it marks every reply `[CANNED RESPONSE, NOT A MODEL]`); no model runs.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import http.client
import ssl
import sys
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from service_kit import node_binary, two_nodes  # noqa: F401  (fixtures)
from test_member_models import NAME, asked, until

from poolhouse import lan as lan_policy, node_health
from poolhouse.board.service_binding import Keeper
from poolhouse.fleet import (
    daemon as fleet_daemon,
    daemon_control,
    service_pool,
    tls,
    windows_firewall,
)
from poolhouse.fleet.daemon import LOOPBACK, DaemonOptions, DaemonRuntime
from poolhouse.fleet.serving import Hosting, ServeSettings
from poolhouse.ownership import lease_file
from poolhouse.serve import LlamaServerBackend, ServerManager
from poolhouse.testing.canned import CANNED_MARKER, canned_binary
from tests.kit.gguf import write_gguf

pytest_plugins = ["serve_node"]
MEMBERS_AT, MOVED_TO = "127.0.0.2", "127.0.0.3"


@contextlib.contextmanager
def running(nodes, tmp_path, monkeypatch, *, model=False):
    """The first device's daemon as an installed service starts it, with no flag; its address on the network is ``address[0]``."""
    if sys.platform == "darwin":
        pytest.skip("macOS gives the loopback interface no second address")
    address = [MEMBERS_AT]
    monkeypatch.setattr(lan_policy, "allowed", lambda: True)
    monkeypatch.setattr(fleet_daemon, "primary_ip", lambda: address[0])
    monkeypatch.setattr(windows_firewall, "check", lambda: True)
    root = tmp_path / "daemon"
    (root / "models").mkdir(parents=True)
    runtime = DaemonRuntime(DaemonOptions(root=root, port=0, web=False, compute_service=Keeper))
    runtime.configure()
    runtime.services()
    runtime.members = service_pool.Pool(nodes.a.state)
    runtime.identity = lambda: nodes.ida
    manager = keeper = None
    try:
        if model:
            found = write_gguf(root / "models" / NAME, {"general.architecture": "llama", "llama.context_length": 8192})
            manager = ServerManager(LlamaServerBackend(binary=canned_binary(tmp_path)), state_file=lease_file())
            runtime.hosting = Hosting(root, runtime.serving, manager=manager)
            runtime.hosting.start(found, ServeSettings(context=4096))
        runtime.initialize_listener()
        runtime.control = daemon_control.create(runtime)
        threading.Thread(target=runtime.httpd.serve_forever, daemon=True).start()
        keeper = runtime.keep_service()
        yield runtime, keeper, address
    finally:
        if keeper is not None:
            keeper.close()
        if hasattr(runtime, "httpd"):
            runtime.httpd.shutdown()
            runtime.httpd.server_close()
            runtime.control.close()
        if manager is not None:
            runtime.hosting.close()
            manager.broker.stop_all()


def reached_at(nodes, runtime):
    """Where the second device's node says the first one is called, once both nodes know each other's service."""
    assert Keeper(nodes.b.state, lambda: nodes.idb, lambda: service_pool.ASKS_ONLY).check()
    wanted = f"https://{MEMBERS_AT}:{runtime.httpd.server_address[1]}"

    def listed():
        for device in nodes.devices:
            device.call("sync_now", token=device.token)
        rows = service_pool.Pool(nodes.b.state).services()
        return any(row.fingerprint == nodes.ida.fingerprint and row.endpoint == wanted for row in rows)

    assert until(listed), service_pool.Pool(nodes.b.state).services()
    nodes.settle()


def opened(port, context, *, host=MEMBERS_AT, path="/jobs"):
    """The status one unsigned request gets over TLS; OSError when the listener does not take the connection."""
    conn = http.client.HTTPSConnection(host, port, context=context, timeout=10)
    try:
        conn.request("GET", path)
        return conn.getresponse().status
    except http.client.HTTPException as exc:
        raise OSError(str(exc)) from exc
    finally:
        conn.close()


def showing(identity=None):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    if identity is not None:
        context.load_cert_chain(str(identity.certfile), str(identity.keyfile))
    return context


def issued_by(member, root):
    """A certificate the member's own key signed for another key: it chains to a member's, and is nobody's service."""
    key = ec.generate_private_key(ec.SECP256R1())
    signer = serialization.load_pem_private_key(member.keyfile.read_bytes(), password=None)
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "child")]))
            .issuer_name(x509.load_der_x509_certificate(member.der).subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(hours=1))
            .not_valid_after(now + dt.timedelta(days=1)).sign(signer, hashes.SHA256()))
    certfile, keyfile = root / "child.pem", root / "child.key"
    certfile.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    keyfile.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return tls.Identity(certfile, keyfile, cert.public_bytes(serialization.Encoding.DER), 0.0)


def test_a_member_uses_the_model_of_a_daemon_started_with_no_flag(two_nodes, serve_leases, tmp_path, monkeypatch):  # noqa: F811
    from poolhouse import member_model

    with running(two_nodes, tmp_path, monkeypatch, model=True) as (runtime, _keeper, _address):
        assert runtime.listening == LOOPBACK
        reached_at(two_nodes, runtime)
        [name] = [row.name for row in service_pool.Pool(two_nodes.b.state).services() if row.fingerprint == two_nodes.ida.fingerprint]
        monkeypatch.setattr(node_health, "default_state", lambda: two_nodes.b.state)   # this process now is the second device
        monkeypatch.setattr(tls, "local", lambda: two_nodes.idb)
        with member_model.used(name, say=lambda _line: None) as taken:
            assert asked(taken.base_url).startswith(CANNED_MARKER)


@pytest.mark.redteam
def test_the_members_listener_gives_anybody_else_nothing(two_nodes, tmp_path, monkeypatch):  # noqa: F811
    with running(two_nodes, tmp_path, monkeypatch) as (runtime, _keeper, _address):
        reached_at(two_nodes, runtime)
        port = runtime.httpd.server_address[1]
        assert opened(port, showing(two_nodes.idb)) == 401, "a member gets as far as signing its request"
        stranger = tls.identity(tmp_path / "stranger", "stranger")
        for who in (None, stranger, issued_by(two_nodes.idb, tmp_path)):
            for path in ("/health", "/favicon.ico", "/jobs", "/ui/"):
                with pytest.raises(OSError):
                    opened(port, showing(who), path=path)
        plain = http.client.HTTPConnection(MEMBERS_AT, port, timeout=10)
        with contextlib.closing(plain), pytest.raises((OSError, http.client.HTTPException)):
            plain.request("GET", "/health")
            plain.getresponse()
        here = http.client.HTTPConnection(LOOPBACK, port, timeout=10)
        with contextlib.closing(here):
            here.request("GET", "/health")
            assert here.getresponse().status == 200, "this machine's own listener is as it was"


def test_the_listener_is_open_only_while_the_device_is_in_a_pool(two_nodes, tmp_path, monkeypatch):  # noqa: F811
    real = service_pool.Pool.pool_id
    with running(two_nodes, tmp_path, monkeypatch) as (runtime, keeper, address):
        reached_at(two_nodes, runtime)
        port, member = runtime.httpd.server_address[1], showing(two_nodes.idb)
        assert opened(port, member) == 401
        monkeypatch.setattr(service_pool.Pool, "pool_id", lambda self, *, or_unfounded=False: "")   # the node's word for no pool
        assert keeper.check() is False
        with pytest.raises(OSError):
            opened(port, member)
        monkeypatch.setattr(service_pool.Pool, "pool_id", real)
        address[0] = MOVED_TO
        assert keeper.check() is True
        assert opened(port, member, host=MOVED_TO) == 401, "it follows the address this machine has now"
        with pytest.raises(OSError):
            opened(port, member)
        keeper.close()
        with pytest.raises(OSError):
            opened(port, member, host=MOVED_TO)


def test_a_device_that_takes_no_calls_is_refused_with_what_to_do(two_nodes, tmp_path):  # noqa: F811
    from poolhouse import member_model

    for device, identity in zip(two_nodes.devices, two_nodes.ids, strict=True):
        assert Keeper(device.state, lambda held=identity: held, lambda: service_pool.ASKS_ONLY).check()
    two_nodes.settle()
    with pytest.raises(member_model.Unavailable, match="while Poolhouse runs there"):
        member_model.find(two_nodes.fingerprint(two_nodes.b))
