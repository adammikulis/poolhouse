"""Project publication, hostile archives and verified checkouts."""

import hashlib
import io
import json
import runpy
import stat
import threading
import zipfile
from types import SimpleNamespace

import pytest

from poolhouse import macauth
from poolhouse.files import read_json
from poolhouse.fleet import project_client, project_source as source, projects
from poolhouse.fleet.api import Daemon, make_handler
from poolhouse.fleet.jobs import JobRunner
from poolhouse.fleet.project_client import catalogue, receive
from poolhouse.fleet.projects import ProjectRegistry, bootstrap, lan_host
from poolhouse.fleet.remote import Member
from poolhouse.http import Server, ServerError
from poolhouse.net import git

IDENTIFIER = "a" * 32


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    git.run(["init"], cwd=root)
    (root / "run.sh").write_bytes(b"#!/bin/sh\necho hello\n")
    (root / ".gitignore").write_text("ignored.txt\n")
    (root / "ignored.txt").write_text("private\n")
    (root / ".env").write_text("PRIVATE=private\n")
    git.run(["add", "--", "run.sh", ".gitignore", ".env"], cwd=root)
    git.run(["-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "commit", "-m", "fixture"], cwd=root)
    return root


def test_index_snapshot_preserves_lf_and_excludes_private_files(repository):
    (repository / "run.sh").write_bytes(b"changed\r\n")
    manifest, packed = source.build(repository, IDENTIFIER)
    _, contents = source.verify(packed, IDENTIFIER, manifest["source_hash"])
    assert contents["run.sh"] == b"#!/bin/sh\necho hello\n"
    assert ".env" not in contents and "ignored.txt" not in contents
    assert manifest["revision"] == git.run(["rev-parse", "HEAD"], cwd=repository).stdout.strip()


@pytest.mark.parametrize("name", ["../bad", "/root", "a\\b", "AUX.txt", "a:stream", "a//b", "a. /b"])
def test_refuses_hostile_source_names(name):
    with pytest.raises(source.ProjectError):
        source.safe_name(name)


def archive(names):
    entries = [{"path": name, "size": 1, "sha256": hashlib.sha256(b"x").hexdigest(),
                "executable": False} for name in names]
    digest = source._hash(entries)
    manifest = {"kind": "tracked-source", "project_id": IDENTIFIER, "files": entries,
                "source_hash": digest, "size_bytes": len(entries)}
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as packed:
        packed.writestr("manifest.json", json.dumps(manifest))
        for name in names:
            packed.writestr("files/" + name, b"x")
    return output.getvalue(), digest


@pytest.mark.parametrize("names", [["Readme", "README"], ["a", "a/b"], [".git/config"], [".aws/config"]])
def test_archive_rejected_before_checkout(names, tmp_path):
    packed, digest = archive(names)
    base = tmp_path / "checkouts"
    with pytest.raises(source.ProjectError):
        source.checkout(packed, IDENTIFIER, digest, base)
    assert not base.exists()


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR])
def test_archive_rejects_links_and_special_files(mode, tmp_path):
    packed, digest = archive(["safe.txt"])
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(packed)) as original, zipfile.ZipFile(output, "w") as hostile:
        for info in original.infolist():
            if info.filename.startswith("files/"):
                info.external_attr = (mode | 0o644) << 16
            hostile.writestr(info, original.read(info.filename))
    with pytest.raises(source.ProjectError):
        source.checkout(output.getvalue(), IDENTIFIER, digest, tmp_path / "checkout")
    assert not (tmp_path / "checkout").exists()


def test_digest_tampering_is_rejected_before_checkout(tmp_path):
    packed, digest = archive(["safe.txt"])
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(packed)) as original, zipfile.ZipFile(output, "w") as hostile:
        for info in original.infolist():
            hostile.writestr(info, b"y" if info.filename.startswith("files/") else original.read(info.filename))
    with pytest.raises(source.ProjectError, match="digest"):
        source.checkout(output.getvalue(), IDENTIFIER, digest, tmp_path / "checkout")
    assert not (tmp_path / "checkout").exists()


def test_checkout_uses_verified_blobs_without_filters(repository, tmp_path):
    (repository / ".gitattributes").write_text("*.sh filter=malicious\n")
    git.run(["add", "--", ".gitattributes"], cwd=repository)
    manifest, packed = source.build(repository, IDENTIFIER)
    result = source.checkout(packed, IDENTIFIER, manifest["source_hash"], tmp_path / "checkout",
                             origin={"source_machine": "pc", "source_host": "https://pc:8770"})
    assert (result / "run.sh").read_bytes() == b"#!/bin/sh\necho hello\n"
    assert read_json(result / ".poolhouse-project.json", {}) == {
        "kind": "project-checkout", "project_id": IDENTIFIER, "source_hash": manifest["source_hash"],
        "source": {"machine": "pc", "host": "https://pc:8770"}}
    assert git.run(["status", "--porcelain"], cwd=result).stdout.strip() == "?? .poolhouse-project.json"


def test_registry_requires_explicit_selection_and_unshare_closes_source(repository, tmp_path):
    registry = ProjectRegistry(tmp_path / "daemon", "pc")
    registry.discover((repository,))
    with pytest.raises(source.ProjectError):
        registry.share(str(repository))
    project = registry.share(registry.candidates()[0]["id"])
    assert registry.snapshot(project.id, project.source_hash)
    registry.unshare(project.id)
    with pytest.raises(source.ProjectError):
        registry.snapshot(project.id, project.source_hash)


def test_unshare_during_share_prevents_publish(repository, tmp_path):
    """Unshare during an in-progress share prevents the share from publishing."""
    registry = ProjectRegistry(tmp_path / "daemon", "pc")
    registry.discover((repository,))
    project = registry.share(registry.candidates()[0]["id"])
    
    unshare_completed = threading.Event()
    share_started = threading.Event()
    original_build = source.build
    
    def slow_build(root, identifier):
        share_started.set()
        unshare_completed.wait()
        return original_build(root, identifier)
    
    source.build = slow_build
    try:
        share_error = [None]
        
        def do_share():
            try:
                registry.share(registry.candidates()[0]["id"])
            except source.ProjectError as e:
                share_error[0] = e
        
        share_thread = threading.Thread(target=do_share)
        share_thread.start()
        share_started.wait()
        registry.unshare(project.id)
        unshare_completed.set()
        share_thread.join()
    finally:
        source.build = original_build
    
    # The share should have failed
    assert share_error[0] is not None
    assert "unshared while" in str(share_error[0])
    # The project should still be unshared
    assert not registry.get(project.id).shared
    with pytest.raises(source.ProjectError):
        registry.snapshot(project.id, project.source_hash)


def test_unshare_during_first_share_prevents_publish(repository, tmp_path):
    """Unshare during the first share (when project was never shared) still prevents publishing."""
    registry = ProjectRegistry(tmp_path / "daemon", "pc")
    registry.discover((repository,))
    project_id = registry.candidates()[0]["id"]
    
    unshare_completed = threading.Event()
    share_started = threading.Event()
    original_build = source.build
    
    def slow_build(root, identifier):
        share_started.set()
        unshare_completed.wait()
        return original_build(root, identifier)
    
    source.build = slow_build
    try:
        share_error = [None]
        
        def do_share():
            try:
                registry.share(project_id)
            except source.ProjectError as e:
                share_error[0] = e
        
        share_thread = threading.Thread(target=do_share)
        share_thread.start()
        share_started.wait()
        
        # Unshare fails because project was never shared, but bumps generation
        with pytest.raises(source.ProjectError, match="not shared here"):
            registry.unshare(project_id)
        
        unshare_completed.set()
        share_thread.join()
    finally:
        source.build = original_build
    
    # The share should have failed
    assert share_error[0] is not None
    assert "unshared while" in str(share_error[0])
    assert not registry.get(project_id).shared




def test_http_source_requires_auth_and_transfers_verified_checkout(repository, tmp_path):
    registry = ProjectRegistry(tmp_path / "daemon", "pc")
    registry.discover((repository,))
    project = registry.share(registry.candidates()[0]["id"])
    runner = JobRunner(tmp_path / "jobs")
    token = macauth.derive(b"p" * 32)
    server = Server(("127.0.0.1", 0), make_handler(Daemon(runner, tmp_path, token, projects=registry)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with pytest.raises(ServerError):
            catalogue(Member(base, "wrong-token"))
        assert catalogue(Member(base, token))["projects"][0]["id"] == project.id
        result = receive(Member(base, token), project.id, tmp_path / "received")
        assert (result / "run.sh").read_bytes().startswith(b"#!/bin/sh\n")
        assert read_json(result / ".poolhouse-project.json", {})["source"] == {"machine": "pc", "host": base}
        registry.unshare(project.id)
        with pytest.raises(source.ProjectError):
            receive(Member(base, token), project.id, tmp_path / "received-again")
    finally:
        server.shutdown()
        server.server_close()
        runner.shutdown()


@pytest.mark.parametrize("payload", [{"action": "share", "candidate_id": "../../etc"},
                                    {"action": "unknown", "candidate_id": "x"}])
def test_ui_project_share_refuses_arbitrary_paths(repository, tmp_path, payload):
    registry = ProjectRegistry(tmp_path / "daemon", "pc")
    registry.discover((repository,))
    answers = []
    signed_in = SimpleNamespace(projects=registry, credentialed=lambda cookie: True)
    request = SimpleNamespace(ui=signed_in, cookie="", path="/ui/projects", method="POST",
                              body=lambda: payload, send=lambda *args: answers.append(args))
    assert project_client.route(request)
    assert answers[0][0] == 400 and registry.list() == []


def test_git_blob_cannot_be_an_option_or_oversized(repository):
    with pytest.raises(git.GitFailed):
        git.blobs(["--help"], cwd=repository, limit=10, total=10)
    digest = git.run(["rev-parse", "HEAD:run.sh"], cwd=repository).stdout.strip()
    with pytest.raises(git.GitFailed):
        git.blobs([digest], cwd=repository, limit=1, total=1)


def test_standalone_bootstrap_contains_verified_checkout_helpers(repository, tmp_path):
    manifest, packed = source.build(repository, IDENTIFIER)
    script = tmp_path / "bootstrap.py"
    script.write_bytes(bootstrap())
    namespace = runpy.run_path(str(script))
    target = namespace["checkout"](packed, IDENTIFIER, manifest["source_hash"], tmp_path / "bootstrapped")
    assert (target / "run.sh").read_bytes() == b"#!/bin/sh\necho hello\n"


@pytest.mark.parametrize("address", ["", "127.0.0.1", "0.0.0.0", "224.1.2.3", "8.8.8.8", "::1"])  # noqa: S104
def test_lan_host_refuses_non_network_addresses(monkeypatch, address):
    monkeypatch.delenv("POOLHOUSE_WSL_NETWORK", raising=False)
    monkeypatch.setattr(projects, "primary_ip", lambda: address)
    assert lan_host(8770) == ""


@pytest.mark.parametrize("address, expected", [("192.168.40.2", "192.168.40.2"), ("fd00::2", "[fd00::2]")])
def test_lan_host_uses_current_route_address(monkeypatch, address, expected):
    monkeypatch.delenv("POOLHOUSE_WSL_NETWORK", raising=False)
    monkeypatch.setattr(projects, "primary_ip", lambda: address)
    assert lan_host(8770) == f"https://{expected}:8770"


def test_wsl_lan_host_uses_authenticated_bridge_address(monkeypatch):
    monkeypatch.setenv("POOLHOUSE_WSL_NETWORK", json.dumps({"address": ["192.168.2.59", 4321]}))
    assert lan_host(8770) == "https://192.168.2.59:8770"
    monkeypatch.setenv("POOLHOUSE_WSL_NETWORK", json.dumps({"address": ["127.0.0.1", 4321]}))
    assert lan_host(8770) == ""
