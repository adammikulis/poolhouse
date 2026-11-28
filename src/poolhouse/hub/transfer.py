"""Downloading a model from a Hugging Face endpoint, resumably, with progress, into the Hub cache.

Files land in the standard Hugging Face hub cache (`poolhouse.hub.hfstore`: ``blobs/``, ``snapshots/<commit>/``,
``refs/``), one copy per machine whichever tool fetched it; ``dest`` names a plain folder instead.

``pull`` takes ``hf:owner/repo/file.gguf`` (every shard of that build comes down),
``hf:owner/repo:Q4_K_M`` or a folder-less file reference. Safetensors references
retrieve the complete snapshot folder; GGUF references return the first file.
A dropped or stalled connection is taken up again within the same pull (`poolhouse.net.download`); a pull
ended by a cancel, a crash or a connection that stays down continues from the bytes already on disk.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from poolhouse import errors, home, http, hub, lock, net
from poolhouse.hub import admission, hfstore, naming, remote
from poolhouse.hub.remote import GatedRepo, NotFound, RemoteFile
from poolhouse.net.download import staged_part
from poolhouse.units import human_bytes

logger = logging.getLogger(__name__)

CHUNK = 1 << 20
_UNFETCHED = (OSError, remote.RemoteError, http.ServerError, net.Blocked)
"""What fetching a model's vision projector fails with without failing the pull of the model."""
MARGIN = 256 * 1024 * 1024
"""Free space left over after a download."""

__all__ = [
    "CancelToken",
    "Cancelled",
    "ChecksumMismatch",
    "GatedRepo",
    "NotEnoughSpace",
    "NotFound",
    "Progress",
    "base_folder",
    "held_snapshot",
    "plan",
    "pull",
    "snapshot",
]


class Cancelled(Exception):
    """The caller's token was set. The partial file is kept for the next pull."""


class NotEnoughSpace(OSError, errors.Error):
    """The destination disk cannot hold the download."""


class ChecksumMismatch(OSError, errors.Error):
    """A finished file's sha256 is not the one the endpoint lists."""


class CancelToken:
    """A flag a UI thread sets to stop a pull running on another."""

    def __init__(self) -> None:
        self._flag = threading.Event()

    def cancel(self) -> None:
        self._flag.set()

    @property
    def cancelled(self) -> bool:
        return self._flag.is_set()


@dataclass(frozen=True, slots=True)
class Progress:
    """One progress report. ``phase`` is waiting, downloading, verifying or done; the byte
    counts cover every file of the pull, ``file_bytes`` the current one."""

    ref: str
    phase: str
    file: str
    file_index: int
    files_total: int
    done_bytes: int
    total_bytes: int
    file_bytes: int = 0
    file_total: int = 0
    bytes_per_second: float = 0.0

    @property
    def fraction(self) -> float:
        return self.done_bytes / self.total_bytes if self.total_bytes else 0.0


Report = Callable[[Progress], None]


@dataclass(frozen=True, slots=True)
class _Target:
    """One file of a pull: where its bytes are written, and the snapshot path linked to them (none
    when it is written in a plain folder)."""

    file: RemoteFile
    final: Path
    link: Path | None = None


def _targets(parsed: remote.Ref, chosen: list[RemoteFile],
             dest: str | Path | None) -> tuple[Path, list[_Target]]:
    """The folder the files can be read from, and where each goes: a plain ``dest`` folder, or the
    Hub cache's ``blobs/`` with a link in ``snapshots/<commit>/`` for the commit ``parsed`` is resolved to."""
    if dest is not None:
        folder = home.expand(dest)
        return folder, [_Target(f, folder / f.path) for f in chosen]
    root = hfstore.repo_root(parsed.repo)
    folder = root / "snapshots" / parsed.commit
    return folder, [_Target(f, root / "blobs" / hfstore.blob_name(f), folder / f.path)
                    for f in chosen]


def plan(ref: str | remote.Ref, *, check=None) -> tuple[remote.Ref, list[RemoteFile]]:
    """The reference parsed, resolved to its commit, and the files it means, listed at that commit.

    A reference naming a repository only is resolved to the largest build under 85% of
    this machine's room when it is known, else to ``Q4_K_M``.
    """
    parsed = remote.resolve(remote.parse(ref) if isinstance(ref, str) else ref, check=check)
    listed = remote.listing(parsed.repo, parsed.commit, check=check)
    chosen = remote.members(listed, parsed)
    if not chosen and not parsed.file and not parsed.quant:
        chosen = _default_build(listed)
    if not chosen:
        held = sorted({f.build for f in listed if f.path.lower().endswith(".gguf")
                       and not f.companion})
        raise NotFound(f"{parsed.repo} has no {parsed.file or parsed.quant or 'model file'}"
                       + (f"; it holds {', '.join(held)}" if held else ""))
    return parsed, chosen


def _default_build(listed: list[RemoteFile]) -> list[RemoteFile]:
    models = [f for f in listed if f.path.lower().endswith(".gguf") and not f.companion]
    builds: dict[str, list[RemoteFile]] = {}
    for one in models:
        builds.setdefault(one.build, []).append(one)
    room = hub.room()
    fits = [b for b in builds.values() if not room or sum(f.size for f in b) < room * 0.85]
    pool = fits or list(builds.values())
    if not pool:
        return []
    named = [b for b in pool if "Q4_K_M" in b[0].path.upper()]
    pick = named[0] if named else max(pool, key=lambda b: sum(f.size for f in b))
    return sorted(pick, key=lambda f: f.path)


def _url(parsed: remote.Ref, one: RemoteFile) -> str:
    quoted = urllib.parse.quote(one.path)
    return f"{remote.endpoint()}/{parsed.repo}/resolve/{parsed.commit}/{quoted}"


class _Meter:
    """Bytes done across the whole pull, reported at most ten times a second."""

    def __init__(self, ref: str, total: int, count: int, report: Report | None) -> None:
        self.ref, self.total, self.count, self.report = ref, total, count, report
        self.base, self.index, self.last, self.began = 0, 0, 0.0, time.monotonic()
        self.resumed = 0
        self.step = 0
        self.cancel: CancelToken | None = None
        self.note = ""

    def send(self, phase: str, one: RemoteFile, got: int, *, force: bool = False) -> None:
        now = time.monotonic()
        step = (self.base + got) // CHUNK
        if not self.report or (not force and now - self.last < 0.1 and step == self.step):
            return
        self.last, self.step = now, step
        speed = (self.base + got - self.resumed) / max(now - self.began, 1e-6)
        self.report(Progress(self.ref, phase, one.path, self.index, self.count,
                             self.base + got, self.total, got, one.size, speed))

    def without(self, one: RemoteFile, last: RemoteFile) -> None:
        """Leave ``one``, which could not be had, out of the pull, and report it done at ``last``, the file that was."""
        self.total, self.count = self.total - one.size, self.count - 1
        self.index = self.count - 1
        self.send("done", last, 0, force=True)


def _kind(path: str) -> str:
    low = path.lower()
    return "gguf" if low.endswith(".gguf") else "safetensors" if low.endswith(".safetensors") else ""


def _by_object_id(one: RemoteFile) -> Callable[[Path, dict[str, str]], str] | None:
    """The check of a small file the Hub lists by its object id only, which has no sha256 to pin."""
    if one.sha256 or not one.oid:
        return None
    return lambda path, _headers: ("" if hfstore.git_blob_sha1(path, one.size) == one.oid
                                   else f"{one.path} differs from the object id the Hub lists")


def _want(parsed: remote.Ref, one: RemoteFile, auth: str, note: str = "") -> net.Want:
    return net.Want(kind=_kind(one.path), sha256=one.sha256, size=one.size, token=auth,
                    max_bytes=int(one.size * 1.001) + MARGIN if one.size else 1 << 41,
                    purpose="model download", verify=_by_object_id(one), reputation=False,
                    pin_notes=admission.notes(parsed.repo, parsed.commit, one.path, note))


def _fetch(parsed: remote.Ref, one: RemoteFile, final: Path, meter: _Meter) -> None:
    cancel = meter.cancel
    url, auth = _url(parsed, one), remote.token()
    meter.resumed += _staged(url, final)
    def phase(name: str) -> None:
        meter.send(name, one, _staged(url, final) if name == "waiting" else one.size, force=True)

    hooks = net.Hooks(cancel=cancel, progress=lambda done, _t: meter.send("downloading", one, done),
                      phase=phase)
    want = _want(parsed, one, auth, meter.note)
    try:
        try:
            net.download(url, final, want, pipeline=net.default(), hooks=hooks)
        except net.ChecksumMismatch:
            logger.warning("%s of %s: the bytes were not the sha256 %s lists; fetching it once more",
                           one.path, parsed.repo, remote.endpoint_host())
            net.download(url, final, want, pipeline=net.default(), hooks=hooks)
    except net.Truncated as exc:
        if cancel and cancel.cancelled:
            raise Cancelled(one.path) from exc
        raise OSError(f"{one.path}: {exc}; pull again to continue") from exc
    except http.ServerError as exc:
        if exc.status in (401, 403):
            raise GatedRepo(remote.hint(parsed.repo, exc.status)) from exc
        if exc.status == 404:
            raise NotFound(f"{parsed.repo} has no {one.path}") from exc
        raise
    except net.ChecksumMismatch as exc:
        raise ChecksumMismatch(
            f"{one.path}: sha256 differs from the one {remote.endpoint()} lists, twice; the bytes were deleted "
            f"and nothing was kept") from exc


def _staged(url: str, final: Path) -> int:
    part = staged_part(url, final)
    return part.stat().st_size if part.exists() else 0


def _lock_for(final: Path) -> Path:
    return home.cache("pulls", hashlib.sha256(str(final).encode()).hexdigest()[:24] + ".lock")


def _present(final: Path, one: RemoteFile) -> bool:
    try:
        return final.stat().st_size == one.size
    except OSError:
        return False


def _remaining(parsed: remote.Ref, target: _Target) -> int:
    """Bytes still to come for a file: all of them, less what a partial file holds."""
    if _present(target.final, target.file):
        return 0
    return max(0, target.file.size - _staged(_url(parsed, target.file), target.final))


def _space(folder: Path, need: int) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(folder).free
    if free < need + MARGIN:
        raise NotEnoughSpace(
            f"{folder} has {human_bytes(free)} free; this needs {human_bytes(need)} "
            f"and {human_bytes(MARGIN)} to spare")


def pull(ref: str, dest: str | Path | None = None, on_progress: Report | None = None,
         cancel: CancelToken | None = None, *,
         trust: admission.Trust | None = None) -> Path:
    """Download ``ref`` and return its GGUF file or safetensors folder, in the Hub cache's snapshot.

    ``dest`` writes plain files into that folder instead of the cache. Every shard of a sharded build comes
    down; files already complete are kept. Raises `NotFound`, `GatedRepo`, `NotEnoughSpace`, `ChecksumMismatch`
    (bytes that are not the listed sha256, deleted and fetched once more first), `DigestChanged`, `NotAllowed` or
    `Cancelled`; a cancelled or failed pull leaves ``<file>.part`` for the next pull to continue. ``trust`` says who
    asked (`admission.Trust`, the process's by default); nobody is asked. The vision projector the same commit
    lists comes with a GGUF build, counted in the same progress; one that cannot be fetched is said in the log.
    """
    run = _Run(on_progress, cancel, admission.checked(trust))
    run.check()
    parsed = remote.resolve(remote.parse(ref), check=run.check)
    if parsed.file.lower().endswith(".safetensors"):
        files = remote.listing(parsed.repo, parsed.commit, check=run.check)
        if parsed.file not in {one.path for one in files}:
            raise NotFound(f"{parsed.repo} has no {parsed.file}")
        return _snapshot_files(parsed, files, dest, run)
    try:
        parsed, chosen = plan(parsed, check=run.check)
    except NotFound:
        if parsed.quant or parsed.file:
            raise
        files = remote.listing(parsed.repo, parsed.commit, check=run.check)
        names = {one.path for one in files}
        if "config.json" not in names or not any(name.lower().endswith(".safetensors")
                                                   for name in names):
            raise
        return _snapshot_files(parsed, files, dest, run)
    seeing = None if chosen[0].companion else _projector(parsed, chosen[0].name, run)
    every = chosen if seeing is None else [*chosen, seeing]
    meter = _Meter(parsed.text, sum(f.size for f in every), len(every), run.report)
    folder = _bring(parsed, chosen, dest, run, meter)
    if seeing is not None:
        try:
            _bring(parsed, [seeing], dest, run, meter)
        except _UNFETCHED as exc:
            _no_projector(parsed, exc)
            meter.without(seeing, chosen[-1])
    return folder / chosen[0].path


def _projector(parsed: remote.Ref, model: str, run: _Run) -> RemoteFile | None:
    """The vision projector of ``model`` that ``parsed``'s commit lists, or None; the model stands without it."""
    try:
        listed = remote.listing(parsed.repo, parsed.commit, check=run.check)
    except _UNFETCHED as exc:
        _no_projector(parsed, exc)
        return None
    names = [one.name for one in listed if one.path.lower().endswith(".gguf")]
    return remote.projector([one for one in listed if naming.projector_fits(one.name, model, names)])


def _no_projector(parsed: remote.Ref, why: Exception) -> None:
    logger.warning("the vision projector of %s was not fetched, so it reads no pictures until it is pulled again: %s", parsed.repo, why)


@dataclass(frozen=True, slots=True)
class _Run:
    """What the caller of a pull asked for besides the files."""

    report: Report | None = None
    cancel: CancelToken | None = None
    trust: admission.Trust | None = None

    def check(self) -> None:
        """Cancel the actual next operation; trusted token properties may raise unchanged."""
        if self.cancel is not None and self.cancel.cancelled:
            raise Cancelled("The model transfer was cancelled")


def _admitted(parsed: remote.Ref, chosen: list[RemoteFile], run: _Run) -> tuple[str, list[RemoteFile]]:
    """What is unusual about ``chosen`` (`admission.admit`) and the files to fetch. When the Hub lists other bytes than
    the file kept from this commit, the commit is listed once more in case the answer was a stale one; the second
    answer is the one used, and if it says the same the refusal stands."""
    try:
        return admission.admit(parsed, chosen, run.trust, check=run.check), chosen
    except admission.DigestChanged:
        again = {f.path: f for f in remote.listing(parsed.repo, parsed.commit, check=run.check)}
        fresh = [again.get(f.path, f) for f in chosen]
        return admission.admit(parsed, fresh, run.trust, check=run.check), fresh


def _bring(parsed: remote.Ref, chosen: list[RemoteFile], dest: str | Path | None,
           run: _Run, meter: _Meter | None = None) -> Path:
    """Fetch what is missing of ``chosen`` and return the folder the files can be read from. ``meter`` counts them among the files of a pull
    reported as one; without it they are the whole pull."""
    run.check()
    folder, targets = _targets(parsed, chosen, dest)
    root = folder.resolve()
    for one in chosen:
        relative = Path(one.path)
        if (relative.is_absolute() or ".." in relative.parts
                or not (folder / relative.parent).resolve().is_relative_to(root)):
            raise ValueError(f"Unsafe model file path: {one.path}")
    note = ""
    if any(not _present(t.final, t.file) for t in targets):
        note, chosen = _admitted(parsed, chosen, run)
        folder, targets = _targets(parsed, chosen, dest)
    run.check()
    _space(targets[0].final.parent, sum(_remaining(parsed, t) for t in targets))
    meter = meter or _Meter(parsed.text, sum(f.size for f in chosen), len(chosen), run.report)
    meter.cancel, meter.note = run.cancel, note
    for target in targets:
        target.final.parent.mkdir(parents=True, exist_ok=True)
        with lock.held(_lock_for(target.final), check=run.check):
            if not _present(target.final, target.file):
                _fetch(parsed, target.file, target.final, meter)
        run.check()
        if target.link:
            hfstore.link(target.link, target.final)
        meter.base += target.file.size
        meter.send("done" if meter.index == meter.count - 1 else "downloading", target.file, 0,
                   force=True)
        meter.index += 1
    run.check()
    if dest is None:
        hfstore.point_ref(parsed.repo, parsed.revision, folder.name)
    return folder


PICKLES = (".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle", ".h5", ".msgpack", ".npy", ".npz")


def snapshot(repo: str, revision: str = "main", on_progress: Report | None = None,
             cancel: CancelToken | None = None, *, dest: str | Path | None = None,
             trust: admission.Trust | None = None) -> Path:
    """Every file of ``repo`` but its pickle-based weights, in the Hub cache (or ``dest``);
    returns the snapshot folder. For a repository that holds safetensors, fetched as ``trust`` says (`pull`)."""
    run = _Run(on_progress, cancel, trust=admission.checked(trust))
    run.check()
    parsed = remote.resolve(remote.Ref(repo, "", "", revision), check=run.check)
    return _snapshot_files(parsed, remote.listing(repo, parsed.commit, check=run.check), dest, run)


def _snapshot_files(parsed: remote.Ref, files: list[RemoteFile], dest: str | Path | None,
                    run: _Run) -> Path:
    chosen = [f for f in files
              if not f.path.lower().endswith(PICKLES) and not f.name.startswith(".git")]
    if not chosen:
        raise NotFound(f"{parsed.repo} has no files")
    return _bring(parsed, chosen, dest, run)


def base_folder(base: str, *, trust: admission.Trust | None = None) -> str:
    """A base model to train from, as a folder: ``base`` when it is one on this machine, else the snapshot of the
    repository (``hf:owner/repo`` or ``owner/repo``) pulled as ``trust`` says (`pull`)."""
    if Path(base).expanduser().is_dir():
        return str(Path(base).expanduser())
    return str(snapshot(base.removeprefix("hf:"), trust=trust))


def held_snapshot(repo: str) -> Path | None:
    """The Hub cache's snapshot of ``repo`` that ``refs/main`` names, else its newest one, when
    it is on this machine; nothing is fetched."""
    root = hfstore.repo_root(repo)
    commit = hfstore.main_commit(repo)
    if commit and (root / "snapshots" / commit).is_dir():
        return root / "snapshots" / commit
    found = sorted((d for d in (root / "snapshots").glob("*") if d.is_dir()),
                   key=lambda d: d.stat().st_mtime)
    return found[-1] if found else None
