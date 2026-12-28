"""The training daemon: real HTTP, real subprocesses, real files.

Nothing here is mocked. The failures this module exists to prevent are
process-shaped and transport-shaped -- a second job started on a busy GPU, a
SIGTERM that never arrives, an upload path that escapes its root -- and a
mocked socket or a fake Popen reproduces none of them.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import ClassVar

import pytest

from poolhouse.files import sha256_file
from poolhouse.fleet.daemon import load_or_create_token
from poolhouse.fleet.device import device_report
from poolhouse.fleet.files import DIGEST_HEADER, safe_relpath
from poolhouse.fleet.jobs import DaemonError, JobRunner
from poolhouse.fleet.remote import Member, MemberError
from poolhouse.fleet.settings import Settings
from poolhouse.http import Options, ServerError, request_bytes
from tests.command_support import any_command
from tests.kit.daemon import member_daemon
from tests.kit.ports import free_port
from tests.kit.waiting import wait_until


@pytest.fixture
def daemon(tmp_path):
    root = tmp_path / "traind"
    files = root / "files"
    files.mkdir(parents=True)
    token = load_or_create_token(root)
    with member_daemon(JobRunner(root), files, token, command=any_command) as client:
        yield client, root, files, token


# -- path safety ---------------------------------------------------------
@pytest.mark.parametrize("bad", [
    "../etc/passwd", "a/../../b", "/etc/passwd", "..", "a/../..",
])
def test_path_traversal_is_refused(tmp_path, bad):
    """'Upload a dataset' and 'overwrite anything on the box' must not differ
    only by how you spell the path."""
    with pytest.raises(DaemonError):
        safe_relpath(tmp_path, bad)


def test_symlink_escape_is_refused(tmp_path):
    """String-filtering '..' misses this one: a symlink inside the file root
    pointing outward is a write-anywhere primitive."""
    root = tmp_path / "files"
    root.mkdir()
    (root / "escape").symlink_to(tmp_path)
    with pytest.raises(DaemonError):
        safe_relpath(root, "escape/outside.bin")


def test_ordinary_nested_paths_are_allowed(tmp_path):
    got = safe_relpath(tmp_path, "data/packed/train.npy")
    assert got == (tmp_path / "data" / "packed" / "train.npy").resolve()


def test_a_dot_names_the_root_itself(tmp_path):
    assert safe_relpath(tmp_path, ".") == tmp_path.resolve()


# -- auth ----------------------------------------------------------------
def test_health_needs_no_token(daemon):
    client, *_ = daemon
    assert Member(client.base_url, "").health()["ok"] is True


def test_health_rejects_a_supplied_invalid_credential(daemon):
    client, *_ = daemon
    with pytest.raises(MemberError, match="401"):
        Member(client.base_url, "forged-token").health()


def test_the_favicon_is_a_204_without_a_token(daemon):
    import http.client

    client, *_ = daemon
    conn = http.client.HTTPConnection(client.base_url.removeprefix("http://"), timeout=5)
    conn.request("GET", "/favicon.ico")
    got = conn.getresponse()
    assert got.status == 204 and got.read() == b""
    conn.close()


def test_everything_else_requires_the_token(daemon):
    client, _, _, _ = daemon
    bad = Member(client.base_url, "not-the-token")
    with pytest.raises(MemberError) as e:
        bad.jobs()
    assert "401" in str(e.value)


# -- jobs ----------------------------------------------------------------
def test_job_runs_and_reports_success(daemon):
    client, _root, _files, _ = daemon
    job = client.submit([sys.executable, "-c", "print('hello from the gpu box')"])
    done = client.wait(job["id"], poll_s=0.2, timeout_s=30)
    assert done["state"] == "done"
    assert done["returncode"] == 0
    assert "hello from the gpu box" in client.log(job["id"])


def test_failing_job_is_reported_as_failed(daemon):
    client, *_ = daemon
    job = client.submit([sys.executable, "-c", "import sys; sys.exit(3)"])
    done = client.wait(job["id"], poll_s=0.2, timeout_s=30)
    assert done["state"] == "failed"
    assert done["returncode"] == 3


def test_a_job_that_cannot_start_is_failed_with_why(daemon, tmp_path):
    client, *_ = daemon
    job = client.submit([str(tmp_path / "no-such-program")])
    done = client.wait(job["id"], poll_s=0.2, timeout_s=30)
    assert done["state"] == "failed" and done["returncode"] == -1
    assert client.log(job["id"]).startswith("failed to start:")


@pytest.mark.slow
def test_only_one_job_runs_at_a_time(daemon):
    """A GPU is not shareable: two jobs contend, both get slower, and the
    slowdown is silent. The second must queue, not compete."""
    client, *_ = daemon
    a = client.submit([sys.executable, "-c", "import time; time.sleep(2.5)"])
    b = client.submit([sys.executable, "-c", "print('second')"])
    time.sleep(0.8)
    assert client.job(a["id"])["state"] == "running"
    assert client.job(b["id"])["state"] == "queued"
    assert client.health()["busy"] is True
    client.wait(b["id"], poll_s=0.2, timeout_s=40)
    assert client.job(a["id"])["state"] == "done"


def test_stop_sends_sigterm_so_a_checkpointing_loop_can_save(daemon, tmp_path):
    """A loop that checkpoints on SIGTERM loses nothing when stopped. If the
    daemon sent SIGKILL, everything since the last checkpoint would be gone."""
    marker = tmp_path / "saved.txt"
    script = (
        "import signal, sys, time\n"
        f"open({str(marker)!r}, 'w').close\n"
        "def h(s, f):\n"
        f"    open({str(marker)!r}, 'w').write('checkpointed')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, h)\n"
        "time.sleep(30)\n"
    )
    client, *_ = daemon
    job = client.submit([sys.executable, "-c", script])
    time.sleep(1.2)
    client.stop(job["id"])
    deadline = time.time() + 20
    while time.time() < deadline and not marker.exists():
        time.sleep(0.2)
    assert marker.exists(), "process never received SIGTERM"
    assert marker.read_text() == "checkpointed"


@pytest.mark.slow
def test_stopping_a_queued_job_dequeues_it(daemon):
    client, *_ = daemon
    a = client.submit([sys.executable, "-c", "import time; time.sleep(2)"])
    b = client.submit([sys.executable, "-c", "print('never')"])
    time.sleep(0.5)
    client.stop(b["id"])
    assert client.job(b["id"])["state"] == "stopped"
    client.wait(a["id"], poll_s=0.2, timeout_s=30)
    assert "never" not in client.log(b["id"])


def test_empty_argv_is_rejected(daemon):
    client, *_ = daemon
    with pytest.raises(MemberError):
        client.submit([])


def test_unknown_job_is_404(daemon):
    client, *_ = daemon
    with pytest.raises(MemberError) as e:
        client.job("nope")
    assert "404" in str(e.value)


# -- metrics -------------------------------------------------------------
def test_metrics_stream_incrementally(daemon):
    client, _root, files, _ = daemon
    job = client.submit([sys.executable, "-c", "import time; time.sleep(1.5)"])
    mp = files / "jobs" / job["id"] / "metrics.jsonl"
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps({"step": 1}) + "\n")
    rows, nxt = client.metrics(job["id"])
    assert rows == [{"step": 1}] and nxt == 1
    with mp.open("a") as fh:
        fh.write(json.dumps({"step": 2}) + "\n")
    rows2, nxt2 = client.metrics(job["id"], since=nxt)
    assert rows2 == [{"step": 2}] and nxt2 == 2
    client.wait(job["id"], poll_s=0.2, timeout_s=30)


# -- files ---------------------------------------------------------------
def test_push_and_pull_round_trip(daemon, tmp_path):
    client, _, files, _ = daemon
    src = tmp_path / "data.bin"
    payload = bytes(range(256)) * 5000        # ~1.2MB
    src.write_bytes(payload)
    client.push(src, "data/packed/train.npy")
    assert (files / "data" / "packed" / "train.npy").read_bytes() == payload
    out = client.pull("data/packed/train.npy", tmp_path / "back.bin")
    assert out.read_bytes() == payload


def test_push_is_chunked_for_large_files(daemon, tmp_path):
    """A 2GB dataset over a home network gets interrupted; chunked transfer is
    what makes resuming possible at all."""
    client, _, files, _ = daemon
    src = tmp_path / "big.bin"
    src.write_bytes(b"x" * (20 << 20))        # 20MB -> multiple 8MB chunks
    seen: list[tuple[int, int]] = []
    client.push(src, "big.bin", on_progress=lambda a, b: seen.append((a, b)))
    assert len(seen) >= 3
    assert (files / "big.bin").stat().st_size == 20 << 20


def test_pull_of_a_missing_file_is_404(daemon, tmp_path):
    client, *_ = daemon
    with pytest.raises(MemberError) as e:
        client.pull("no/such.bin", tmp_path / "x.bin")
    assert "404" in str(e.value)


def test_upload_cannot_escape_the_file_root(daemon, tmp_path):
    client, _, files, _ = daemon
    src = tmp_path / "evil.bin"
    src.write_bytes(b"pwn")
    with pytest.raises(MemberError):
        client.push(src, "../escaped.bin")
    assert not (files.parent / "escaped.bin").exists()


# -- file transfer: memory must not track file size ----------------------
def _peak_rss_mb(fn):
    """Run fn while sampling this process's RSS. Returns (result, delta_MB)."""
    import threading

    import psutil

    def rss_mb() -> float:
        return psutil.Process(os.getpid()).memory_info().rss / 2**20

    base = rss_mb()
    peak = [base]
    stop = threading.Event()

    def watch():
        while not stop.is_set():
            peak[0] = max(peak[0], rss_mb())
            time.sleep(0.02)

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    try:
        result = fn()
    finally:
        stop.set()
        t.join(timeout=2)
    return result, peak[0] - base


BIG_MB = 64


def test_downloading_does_not_load_the_file_into_memory(daemon, tmp_path):
    """A gigabyte checkpoint must not cost a gigabyte to serve.

    read_bytes() made memory a function of file size; on a resumed pull the
    extra slice made it twice the file size, on the same box that was running
    the training job the checkpoint came from.
    """
    client, _root, files, _ = daemon
    big = files / "big.bin"
    big.write_bytes(os.urandom(1 << 20) * BIG_MB)

    out = tmp_path / "fresh.bin"
    _, grew = _peak_rss_mb(lambda: client.pull("big.bin", out))
    assert out.stat().st_size == BIG_MB << 20
    assert grew < BIG_MB / 2, f"a {BIG_MB}MB download grew RSS by {grew:.0f}MB"


def test_a_resumed_download_does_not_cost_twice_the_file(daemon, tmp_path):
    client, _root, files, _ = daemon
    big = files / "big.bin"
    payload = os.urandom(1 << 20) * BIG_MB
    big.write_bytes(payload)

    out = tmp_path / "resumed.bin"
    # Interrupted at 1MB, exactly as a dropped transfer leaves things.
    part = out.with_suffix(out.suffix + ".part")
    part.write_bytes(payload[: 1 << 20])

    _, grew = _peak_rss_mb(lambda: client.pull("big.bin", out))
    assert out.read_bytes() == payload, "resume must reassemble the exact file"
    assert grew < BIG_MB / 2, f"a resumed {BIG_MB}MB download grew RSS by {grew:.0f}MB"


def test_progress_is_reported_while_downloading_not_after(daemon, tmp_path):
    """A callback that fires once, at the end, is not progress."""
    client, _root, files, _ = daemon
    (files / "big.bin").write_bytes(os.urandom(1 << 20) * 32)
    seen: list[tuple[int, int]] = []
    client.pull("big.bin", tmp_path / "out.bin", on_progress=lambda d, t: seen.append((d, t)))
    assert len(seen) > 1, f"progress fired {len(seen)} time(s)"
    assert [d for d, _ in seen] == sorted(d for d, _ in seen), "must not go backwards"
    assert seen[-1][0] == seen[-1][1] == 32 << 20


def test_a_stale_oversized_part_is_refused_not_spliced(daemon, tmp_path):
    """A .part bigger than the remote file belongs to a different file."""
    client, _root, files, _ = daemon
    (files / "small.bin").write_bytes(b"x" * 1000)
    out = tmp_path / "small.bin"
    out.with_suffix(".bin.part").write_bytes(b"y" * 5000)
    with pytest.raises(MemberError, match="delete it and pull again"):
        client.pull("small.bin", out)
    assert not out.exists(), "a refused pull must not produce a file"


def test_a_part_that_is_already_complete_finishes_without_redownloading(daemon, tmp_path):
    client, _root, files, _ = daemon
    payload = b"z" * 4096
    (files / "done.bin").write_bytes(payload)
    out = tmp_path / "done.bin"
    out.with_suffix(".bin.part").write_bytes(payload)
    assert client.pull("done.bin", out).read_bytes() == payload
    assert not out.with_suffix(".bin.part").exists()


def test_an_explicit_range_end_is_honoured(daemon, tmp_path):
    """bytes=start-end must return that window, not everything after start."""
    client, _root, files, _ = daemon
    (files / "r.bin").write_bytes(bytes(range(256)))
    status, body, _ = client._request("GET", "/files/r.bin",
                                      options=Options(headers={"Range": "bytes=10-19"}))
    assert status == 206
    assert body == bytes(range(10, 20)), f"got {len(body)} bytes"


def test_a_suffix_range_is_refused_rather_than_mis_served(daemon):
    client, _root, files, _ = daemon
    (files / "s.bin").write_bytes(b"abcdefghij")
    with pytest.raises(MemberError, match="suffix ranges"):
        client._request("GET", "/files/s.bin", options=Options(headers={"Range": "bytes=-5"}))


# -- integrity -----------------------------------------------------------
def test_a_round_trip_declares_and_confirms_a_digest(daemon, tmp_path):
    client, _root, _files, _ = daemon
    src = tmp_path / "data.npy"
    src.write_bytes(os.urandom(1 << 20))
    reply = client.push(src, "data.npy")
    assert reply["sha256"] == sha256_file(src), "upload must report what it stored"
    out = client.pull("data.npy", tmp_path / "back.npy")
    assert out.read_bytes() == src.read_bytes()


def test_an_upload_that_does_not_match_its_digest_is_discarded(daemon, tmp_path):
    """The bytes arrived intact by luck or not at all -- either way, refuse."""
    client, _root, files, _ = daemon
    payload = b"the real payload" * 64
    with pytest.raises(MemberError, match="checksum mismatch"):
        client._request("PUT", "/files/bad.bin", data=payload, options=Options(headers={
            "Content-Range": f"bytes 0-{len(payload)-1}/{len(payload)}",
            "X-Poolhouse-Complete": "1",
            "X-Poolhouse-SHA256": "00" * 32,
        }))
    assert not (files / "bad.bin").exists(), "a rejected upload must leave nothing"
    assert not (files / "bad.bin.part").exists(), \
        "the partial must go too: resuming from corrupt bytes keeps them forever"


def test_a_correct_digest_on_upload_is_accepted(daemon, tmp_path):
    client, _root, files, _ = daemon
    payload = b"the real payload" * 64
    status, body, _ = client._request("PUT", "/files/good.bin", data=payload, options=Options(headers={
        "Content-Range": f"bytes 0-{len(payload)-1}/{len(payload)}",
        "X-Poolhouse-Complete": "1",
        "X-Poolhouse-SHA256": hashlib.sha256(payload).hexdigest().upper(),
    }))
    assert status == 200, body
    assert (files / "good.bin").read_bytes() == payload


def test_a_download_whose_bytes_do_not_match_the_digest_is_discarded(daemon, tmp_path):
    """Corruption the length check cannot see: right size, wrong bytes.

    Rewritten in place with size and mtime preserved, so the daemon still
    advertises the digest of the original -- which is exactly the shape of a
    file that rotted on disk, or of bytes mangled in transit.
    """
    client, _root, files, _ = daemon
    target = files / "ckpt.bin"
    original = os.urandom(4096)
    target.write_bytes(original)

    first = client.pull("ckpt.bin", tmp_path / "first.bin")
    assert first.read_bytes() == original

    st = target.stat()
    target.write_bytes(b"\x00" * len(original))       # same length, different bytes
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))

    out = tmp_path / "second.bin"
    with pytest.raises(MemberError, match="checksum mismatch"):
        client.pull("ckpt.bin", out)
    assert not out.exists(), "a corrupt download must not be promoted"
    assert not out.with_suffix(".bin.part").exists()


def test_a_resumed_download_verifies_the_bytes_it_did_not_fetch(daemon, tmp_path):
    """The prefix came from an earlier call; no single response vouches for it."""
    client, _root, files, _ = daemon
    payload = os.urandom(8192)
    (files / "resume.bin").write_bytes(payload)
    out = tmp_path / "resume.bin"
    # A .part whose length is plausible but whose content is wrong.
    out.with_suffix(".bin.part").write_bytes(b"\xff" * 2048)
    with pytest.raises(MemberError, match="checksum mismatch"):
        client.pull("resume.bin", out)
    assert not out.exists()


def test_the_digest_cache_notices_a_rewritten_file(daemon, tmp_path):
    client, _root, files, _ = daemon
    target = files / "moving.bin"
    target.write_bytes(b"a" * 100)
    assert client.pull("moving.bin", tmp_path / "a.bin").read_bytes() == b"a" * 100
    time.sleep(0.01)
    target.write_bytes(b"b" * 200)           # different size and mtime
    assert client.pull("moving.bin", tmp_path / "b.bin").read_bytes() == b"b" * 200


# -- slots ---------------------------------------------------------------
@pytest.fixture
def multi_daemon(tmp_path):
    """A daemon with room for three jobs at once, the way a prep box is configured."""
    root = tmp_path / "traind"
    files = root / "files"
    files.mkdir(parents=True)
    runner = JobRunner(root, slots=3)
    with member_daemon(runner, files, load_or_create_token(root), command=any_command) as client:
        yield client, runner


def test_slots_let_several_jobs_run_at_once(multi_daemon):
    """The one-job rule exists for GPU contention. A box tokenizing text has none, and
    serialising four shards onto it wastes three quarters of the machine."""
    client, runner = multi_daemon
    for i in range(3):
        client.submit([sys.executable, "-c", "import time; time.sleep(3)"], name=f"j{i}")

    assert wait_until(lambda: runner.status()["free"] == 0, what=runner.status)
    status = runner.status()
    assert len(status["running"]) == 3
    assert status["slots"] == 3


@pytest.mark.slow
def test_stopping_one_job_does_not_kill_its_neighbour(multi_daemon, tmp_path):
    """Stopping one ready child leaves its neighbour running until released."""
    client, runner = multi_daemon
    script = (
        "import sys, time\nfrom pathlib import Path\n"
        "ready, release = map(Path, sys.argv[1:])\n"
        "ready.touch()\n"
        "while not release.exists(): time.sleep(0.01)\n"
    )
    keep_ready, keep_release = tmp_path / "keep.ready", tmp_path / "keep.release"
    doomed_ready, doomed_release = tmp_path / "doomed.ready", tmp_path / "doomed.release"
    keep = client.submit([sys.executable, "-c", script, str(keep_ready), str(keep_release)], name="keep")
    doomed = client.submit([sys.executable, "-c", script, str(doomed_ready), str(doomed_release)], name="doomed")
    try:
        assert wait_until(lambda: keep_ready.exists() and doomed_ready.exists(), what=runner.status)
        assert len(runner.status()["running"]) == 2
        client.stop(doomed["id"])

        assert wait_until(lambda: client.job(doomed["id"])["state"] == "stopped", what=client.jobs)
        assert client.job(keep["id"])["state"] == "running"
        keep_release.touch()
        assert wait_until(lambda: client.job(keep["id"])["state"] == "done", timeout=15)
    finally:
        keep_release.touch()
        doomed_release.touch()


def test_the_default_is_still_one_job_at_a_time(daemon):
    """Raising the limit must be a decision someone made, not a default they inherited."""
    client, *_ = daemon
    assert client.health()["slots"] == 1


def test_a_slot_count_below_one_is_refused(tmp_path):
    with pytest.raises(DaemonError, match="at least 1"):
        JobRunner(tmp_path, slots=0)


def test_listing_jobs_survives_a_submit_landing_mid_poll(multi_daemon):
    """Iterating runner.jobs directly races a submit and raises 'dictionary changed size
    during iteration', which reaches the caller as a 500 on a route that cannot fail."""
    client, _ = multi_daemon
    stop = threading.Event()
    errors: list[Exception] = []

    def submit_forever():
        while not stop.is_set():
            try:
                client.submit([sys.executable, "-c", ""], name="churn")
            except Exception as exc:                  # noqa: BLE001
                errors.append(exc)
            time.sleep(0.005)

    writer = threading.Thread(target=submit_forever, daemon=True)
    writer.start()
    try:
        for _ in range(60):
            client.jobs()
    finally:
        stop.set()
        writer.join(timeout=5)
    assert not errors, errors


# -- transfer edge cases -------------------------------------------------
def test_pushing_an_empty_file_works(daemon, tmp_path):
    """A prep shard that filtered to nothing is an empty file, and it is a real result.
    The upload loop never runs for zero bytes, so the reply was read before it was set."""
    client, _root, files, _token = daemon
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")

    client.push(empty, "empty.bin")

    assert (files / "empty.bin").exists()
    assert (files / "empty.bin").read_bytes() == b""


def test_resuming_an_upload_whose_part_vanished_is_refused(daemon, tmp_path):
    """Seeking past the end of a fresh file writes a run of zeros, which then fails the
    digest check as 'checksum mismatch' -- sending the uploader after a corruption that
    never happened. The truth is that there is nothing here to resume from."""
    client, _root, files, _token = daemon
    with pytest.raises(MemberError) as exc:
        client._request("PUT", "/files/gap.bin", data=b"tail",
                        options=Options(headers={"Content-Range": "bytes 4096-4099/4100",
                                 "X-Poolhouse-Complete": "1"}))
    assert "416" in str(exc.value)
    assert "resume" in str(exc.value)
    assert not (files / "gap.bin.part").exists()


def test_head_reports_size_and_digest_without_sending_the_body(daemon):
    """Data-locality scoring asks "do you already hold this exact file". Answering that
    by downloading it defeats the purpose of asking."""
    client, _root, files, _token = daemon
    (files / "known.bin").write_bytes(b"x" * 5000)

    status, body, headers = client._request("HEAD", "/files/known.bin")

    assert status == 200
    assert body == b""
    assert headers["Content-Length"] == "5000"
    assert headers[DIGEST_HEADER] == sha256_file(files / "known.bin")


def test_the_daemon_advertises_what_the_probe_reports(tmp_path):
    """End to end: a box with a card is one that was given a probe that can see it."""
    root = tmp_path / "traind"
    (root / "files").mkdir(parents=True)
    token = load_or_create_token(root)
    with member_daemon(JobRunner(root), root / "files", token, "rtx", lambda: device_report(lambda: {"cuda": True, "gpu": "RTX 3090 Ti"}),
                       command=any_command) as member:
        health = member.health()

    assert health["gpu"] == "RTX 3090 Ti"
    assert health["cuda"] is True
    assert health["slots"] == 1


def test_health_answers_with_the_name_the_machine_has_now(tmp_path):
    """Renaming a running machine changes what /health says, without a restart."""
    root = tmp_path / "traind"
    (root / "files").mkdir(parents=True)
    token = load_or_create_token(root)
    called = ["hollowbrook"]
    with member_daemon(JobRunner(root), root / "files", token, lambda: called[0], command=any_command) as client:
        before = client.health()["name"]
        called[0] = "quillhaven"
        after = client.health()["name"]

    assert before == "hollowbrook"
    assert after == "quillhaven"


@pytest.mark.slow
def test_serve_forever_prefers_the_settings_name_over_the_hostname(tmp_path):
    """A daemon started without --name serves the name stored in settings."""

    root = tmp_path / "traind"
    (root / "files").mkdir(parents=True)
    Settings(name="briarcombe-loop").save(root / "settings.json")
    port = free_port()
    repo = Path(__file__).resolve().parent.parent
    env = {**os.environ, "PYTHONPATH": str(repo / "src"), "PYTHONUNBUFFERED": "1"}
    log = tmp_path / "traind.out"
    fh = log.open("wb")
    proc = subprocess.Popen(
        [sys.executable, "-m", "poolhouse.cli.daemon",
         "--root", str(root), "--host", "127.0.0.1", "--port", str(port),
         "--no-web"],
        env=env, stdout=fh, stderr=subprocess.STDOUT)
    client = Member(f"http://127.0.0.1:{port}", "")
    deadline = time.time() + 20
    health = None
    try:
        while time.time() < deadline:
            try:
                health = client.health()
                break
            except MemberError:
                if proc.poll() is not None:
                    pytest.fail(f"traind died:\n{log.read_text(errors='replace')}")
                time.sleep(0.1)
        else:
            pytest.fail(f"traind never answered /health:\n{log.read_text(errors='replace')}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        fh.close()

    assert health is not None and health["name"] == "briarcombe-loop"
    assert health["name"] != socket.gethostname()


def test_a_job_can_write_something_the_coordinator_can_actually_pull(daemon):
    """The README's own example -- pull("jobs/<id>/ckpt/...") -- used to 404, because
    job directories sat BESIDE the file root rather than under it. A checkpoint you
    waited three hours for being unreachable is a bad way to learn that."""
    client, _root, _files, _ = daemon
    job = client.submit([sys.executable, "-c",
                         "import os, pathlib; "
                         "d = pathlib.Path(os.environ['POOLHOUSE_JOB_DIR']) / 'ckpt'; "
                         "d.mkdir(parents=True, exist_ok=True); "
                         "(d / 'model.safetensors').write_bytes(b'weights')"])
    client.wait(job["id"], poll_s=0.1, timeout_s=30)

    got = client.pull(f"jobs/{job['id']}/ckpt/model.safetensors",
                      Path(tempfile.mkdtemp()) / "model.safetensors")

    assert got.read_bytes() == b"weights"


def test_a_job_is_told_where_fetchable_is(daemon):
    """Without POOLHOUSE_FILES_ROOT a job has to guess, and a caller who passes cwd
    makes the guess wrong -- landing the artifact where nothing can see it."""
    client, _root, files, _ = daemon
    job = client.submit([sys.executable, "-c",
                         "import os, pathlib; "
                         "pathlib.Path(os.environ['POOLHOUSE_OUT']).mkdir(parents=True, exist_ok=True); "
                         "(pathlib.Path(os.environ['POOLHOUSE_OUT']) / 'where.txt')"
                         ".write_text(os.environ['POOLHOUSE_FILES_ROOT'])"])
    client.wait(job["id"], poll_s=0.1, timeout_s=30)

    said = (files / "jobs" / job["id"] / "out" / "where.txt").read_text()
    assert Path(said).resolve() == files.resolve()


def test_a_job_runs_in_the_file_root_by_default(daemon):
    """A job that does not name a working directory must land where pushed files are,
    or every relative path a caller gives it is wrong."""
    client, _root, files, _ = daemon
    (files / "pushed.txt").write_text("here")
    job = client.submit([sys.executable, "-c",
                         "import pathlib,os; "
                         "pathlib.Path(os.environ['POOLHOUSE_OUT']).mkdir(parents=True, exist_ok=True); "
                         "(pathlib.Path(os.environ['POOLHOUSE_OUT'])/'saw.txt')"
                         ".write_text(pathlib.Path('pushed.txt').read_text())"])
    client.wait(job["id"], poll_s=0.1, timeout_s=30)

    assert client.job(job["id"])["state"] == "done", client.log(job["id"])
    assert (files / "jobs" / job["id"] / "out" / "saw.txt").read_text() == "here"


# -- speech --------------------------------------------------------------
class TestSpeechOverTheNetwork:
    """A machine with no whisper sends audio to one that has it. The engine here is a fake,
    because what the route has to get right is the credential, the bytes and the shape that
    comes back -- not the model."""

    @pytest.fixture(autouse=True)
    def registered(self, monkeypatch):
        from poolhouse import speech as package
        from poolhouse.speech import ProviderHealth, Registry, Segment, Transcript

        class Ears:
            name = "fake"
            heard: ClassVar[list[int]] = []

            def probe(self):
                return ProviderHealth.ok("fake")

            def start(self):
                return None

            def stop(self):
                return None

            def transcribe(self, audio, *, language=None):
                Ears.heard.append(len(audio))
                return Transcript(text="the fleet is up", language=language or "en",
                                  duration_s=0.1, model="fake",
                                  segments=(Segment("the fleet is up", 0.0, 0.1),))

        Ears.heard = []
        registry: Registry = Registry(kind="asr")
        registry.register("fake", Ears)
        monkeypatch.setattr(package, "ASR", registry)
        self.ears = Ears

    def a_clip(self) -> bytes:
        from poolhouse.media import wav

        return wav.encode(b"\x00\x00" * 1600, sample_rate=16000)

    def test_a_member_transcribes_audio_it_is_sent(self, daemon, tmp_path):
        client, *_ = daemon
        clip = tmp_path / "clip.wav"
        clip.write_bytes(self.a_clip())
        got = client.transcribe(clip, language="en")
        assert got.text == "the fleet is up" and got.model == "fake"
        assert got.segments[0].end_s == 0.1
        assert self.ears.heard == [len(self.a_clip())], "the whole file crossed the wire"

    def test_raw_bytes_need_no_file(self, daemon):
        client, *_ = daemon
        assert client.transcribe(self.a_clip()).text == "the fleet is up"

    def test_the_route_needs_the_credential(self, daemon, tmp_path):
        client, *_ = daemon
        clip = tmp_path / "clip.wav"
        clip.write_bytes(self.a_clip())
        bad = Member(client.base_url, "not-the-token")
        with pytest.raises(MemberError, match="401"):
            bad.transcribe(clip)

    def test_a_member_says_which_engines_it_has(self, daemon):
        client, *_ = daemon
        assert client.speech()["asr"]["auto"] == "fake"

    def test_listing_engines_needs_the_credential(self, daemon):
        client, *_ = daemon
        with pytest.raises(MemberError, match="401"):
            Member(client.base_url, "not-the-token").speech()

    def test_a_member_with_no_engine_answers_503_rather_than_hanging_up(self, daemon, monkeypatch):
        from poolhouse import speech as package
        from poolhouse.speech import Registry

        monkeypatch.setattr(package, "ASR", Registry(kind="asr"))
        client, *_ = daemon
        with pytest.raises(MemberError, match="503"):
            client.transcribe(self.a_clip())


def test_a_job_does_not_inherit_the_daemons_tokens_and_keys(daemon, monkeypatch):
    client, *_ = daemon
    monkeypatch.setenv("SOME_SERVICE_API_KEY", "daemon-secret")
    monkeypatch.setenv("ORDINARY_SETTING", "kept")
    job = client.submit([sys.executable, "-c",
                         "import os; print(os.environ.get('SOME_SERVICE_API_KEY'),"
                         " os.environ.get('ORDINARY_SETTING'))"])
    client.wait(job["id"], poll_s=0.2, timeout_s=30)
    assert "None kept" in client.log(job["id"])




@pytest.mark.redteam
@pytest.mark.parametrize("path", ["/jobs/..", "/jobs/%2e%2e", "/jobs/../private.txt",
                                      "/jobs/unknown/log", "/jobs/unknown/metrics",
                                      "/jobs/unknown/log?tail=not-a-number"])
def test_job_reads_refuse_unknown_or_traversing_identifiers(daemon, path):
    client, root, _files, token = daemon
    secret = b"private-job-boundary-fixture"
    (root.parent / "private.txt").write_bytes(secret)
    with pytest.raises(ServerError) as refused:
        request_bytes(client.base_url + path, options=Options(token=token, timeout=2))
    assert refused.value.status in (400, 403, 404)
    assert secret.decode() not in refused.value.body
    with pytest.raises(ServerError) as unsigned:
        request_bytes(client.base_url + path, options=Options(timeout=2))
    assert unsigned.value.status == 401
