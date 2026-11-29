"""Model files this machine holds, and getting one it does not."""

from __future__ import annotations

import copy
import hashlib
import os
import re
import secrets
import shutil
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from poolhouse import files, hub, lock
from poolhouse.files import promote
from poolhouse.httpguard import Refused
from poolhouse.hub import hfstore
from poolhouse.hub.remote import RemoteError
from poolhouse.log import say
from poolhouse.net import sniff
from poolhouse.safenames import Unsafe, safe_filename

from . import model_components
from .download_progress import Transfer
from .model_library import library
from . import model_sharing
from .weights import ModelError, is_beside, reference

if TYPE_CHECKING:
    from .remote import Member

__all__ = [
    "CHUNK",
    "Downloads",
    "Getting",
    "Model",
    "ModelTransfer",
    "Models",
    "caches",
    "draft_beside",
    "holding",
    "sized",
]

CHUNK = 1 << 20

MIN_SIZE = 1 << 20
# A download in progress writes continuously, so a part file untouched for this
# long belongs to one that stopped.
STALE_PART_S = 3600.0


@dataclass(frozen=True, slots=True)
class VerifiedReference:
    """Observed Hub-pinned bytes, never publication cleanup ownership."""

    source: str
    object_id: str
    sha256: str


@dataclass(frozen=True, slots=True)
class Model:
    name: str
    path: Path
    size: int
    modified: float
    verified_reference: VerifiedReference | None = None

    def public(self) -> dict[str, Any]:
        return {"name": self.name, "size": self.size, "modified": self.modified}


class ModelTransfer(hub.CancelToken):
    """Trusted transfer observer; no request body may supply these callbacks.

    Ordinary downloads report only. Preparation supplies its actual current/cancel check
    and uses public Hub references with no member key. Member pulls check delivered chunks;
    they do not provide current checks at each DNS/redirect connection boundary.
    """

    def __init__(self, *, progress=None, note=None, current=None) -> None:
        super().__init__()
        self._progress, self._note, self._current = progress, note, current

    def check(self) -> bool:
        if self._current is not None and self._current() is not True:
            raise PermissionError("The model transfer is no longer authorized")
        if super().cancelled:
            raise hub.Cancelled("The model transfer was cancelled")
        return True

    @property
    def cancelled(self) -> bool:
        self.check()
        return False

    def progress(self, done: int, total: int) -> None:
        self.check()
        if self._progress is not None:
            self._progress(done, total)
        self.check()

    def note(self, text: str) -> None:
        self.check()
        if self._note is not None:
            self._note(text)
        self.check()


WEIGHTS = (".gguf", ".safetensors")


def holding(directory: Path | str) -> tuple[int, int]:
    """How many weight files (GGUF, safetensors) are under ``directory``, and their bytes,
    read through symlinks."""
    files = total = 0
    todo = [str(Path(directory).expanduser())]
    while todo:
        try:
            with os.scandir(todo.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            todo.append(entry.path)
                            continue
                        if entry.name.lower().endswith(WEIGHTS) and entry.is_file():
                            files += 1
                            total += Path(entry.path).stat().st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return files, total


def caches(root: Path | str) -> list[tuple[Path, int, int]]:
    """Each model root that exists on this machine, with its weight-file count and bytes."""
    out = []
    for where in hub.default_roots(root):
        if where.is_dir():
            files, total = holding(where)
            out.append((where, files, total))
    return out


def sized(count: int) -> str:
    """Bytes as a person reads them: ``86.2G``, ``412M``."""
    if count >= 2**30:
        return f"{count / 2**30:.1f}G"
    return f"{count / 2**20:.0f}M"


def _require_weights(path: Path, name: str, stamp: Path | None = None) -> None:
    """Delete ``path`` and raise unless it is the weights file ``name`` claims to be."""
    low = name.lower()
    if low.endswith(sniff.PICKLE_SUFFIXES):
        problems: tuple[str, ...] = ("pickle-based weights are not accepted",)
    else:
        problems = sniff.sniff(path, sniff.expected_kind(low) or "model").problems
    if problems:
        path.unlink(missing_ok=True)
        if stamp is not None:
            stamp.unlink(missing_ok=True)
        raise ModelError(f"{name}: not a usable weights file ({'; '.join(problems)})")


@dataclass
class Models:
    """The model files on this machine."""

    roots: list[Path]
    store: Path
    sources: Callable[[], str] = lambda: "both"
    _digests: dict[tuple[str, tuple[int, ...]], str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.store = Path(self.store).expanduser()
        self.roots = [Path(r).expanduser() for r in self.roots]

    def all(self) -> list[Model]:
        seen: dict[str, Model] = {}
        for path in self._paths():
            if hub.DRAFT_MARK in path.suffixes or is_beside(path.name) or path.name in seen:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size >= MIN_SIZE:
                seen[path.name] = Model(path.name, path, stat.st_size, stat.st_mtime)
        return sorted(seen.values(), key=lambda m: m.name.lower())

    def listed(self, name: str) -> Model | None:
        """The model :meth:`all` lists under exactly that name, or ``None``. A name from a
        request is only ever compared with the listing, never opened as a path."""
        wanted = name.strip()
        return next((row for row in self.all() if row.name == wanted), None)

    def named(self, name: str) -> Model | None:
        """The model a request names: the one the listing holds under exactly that name, else the weights file of exactly that filename
        under the model folders (a component or a draft). The name is only ever compared with what is held, never opened as a path."""
        return self.listed(name) or self._held_file(name.strip())

    def find(self, name: str) -> Model | None:
        """The model file this machine holds under that name or at that path, or ``None``. For the owner's own words only: a name that
        came with a request goes to `named`."""
        found = hub.located(name.strip(), roots=self.roots, loose=True, min_size=MIN_SIZE)
        if found is None:
            return None
        stat = found.stat()
        return Model(found.name, found, stat.st_size, stat.st_mtime)

    def library(self) -> list[dict[str, Any]]:
        """Grouped installed models for the person-facing library."""
        return library(self.roots)

    def library_model(self, path: str) -> Model | None:
        """A complete supported primary model at its exact discovered path."""
        row = next((row for row in self.library() if row['path'] == path and row['servable']), None)
        return Model(Path(path).name, Path(path), row['size_bytes'], row['mtime']) if row else None

    def find_draft(self, name: str) -> Model | None:
        """A draft by its exact filename, directly in a model folder. Drafts are fetched, never listed; a path is no filename."""
        if name != Path(name).name:
            return None
        for root in self.roots:
            path = root / name
            if hub.DRAFT_MARK not in path.suffixes or not path.is_file() or not self._sendable(path):
                continue
            stat = path.stat()
            return Model(path.name, path, stat.st_size, stat.st_mtime)
        return None

    def digest(self, model: Model, *, check=None, object_id='') -> str:
        """Hash one retained actual file; reuse only an unchanged full identity."""
        if check is not None:
            check()
        if (not isinstance(object_id, str) or (object_id and re.fullmatch(r'[a-f0-9]{40}|[a-f0-9]{64}', object_id) is None)):
            raise ModelError('The expected model object identity is invalid')
        target = model.path.resolve(strict=True)
        with os.fdopen(os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ModelError('The selected model is not a regular file')
            identity = files.stat_signature(info)
            key = (str(target), identity)
            found = self._digests.get(key)
            digest = hashlib.sha256()
            native = hashlib.sha1(usedforsecurity=False) if len(object_id) == 40 else None
            if native is not None:
                native.update(b'blob %d\0' % info.st_size)
            if found is None or object_id:
                while block := stream.read(CHUNK):
                    if check is not None:
                        check()
                    digest.update(block)
                    if native is not None:
                        native.update(block)
            if check is not None:
                check()
            if (model.path.resolve(strict=True) != target
                    or files.stat_signature(os.fstat(stream.fileno())) != identity
                    or files.stat_signature(target.stat(follow_symlinks=False)) != identity):
                raise ModelError('The selected model changed while its bytes were checked')
            result = digest.hexdigest() if object_id else found or digest.hexdigest()
            if object_id and (native.hexdigest() if native is not None else result) != object_id:
                raise ModelError('The selected model does not match its verified reference')
            if check is not None:
                check()
            self._digests[key] = result
            return result

    def public(self, limit: int = 24) -> list[dict[str, Any]]:
        """What goes in the beacon. Names and sizes only -- a beacon is a UDP packet,
        and a full path is needless disclosure."""
        return [m.public() for m in self.all()[:limit]]

    def inventory(self) -> list[dict[str, Any]]:
        """Complete model listings and installed component metadata."""
        return [{**m.public(), **model_components.inventory(m.path)} for m in self.all()]

    def beacon(self, limit: int = 24) -> dict[str, Any]:
        """The models for the beacon, and how many this machine holds. A member reads the
        ones past ``limit`` from ``/models``."""
        held = self.all()
        return {"models": [m.public() for m in held[:limit]],
                "components": [c for model in held[:4] for c in model_components.inventory(model.path)["components"]],
                "models_total": len(held)}

    # -- getting one ----------------------------------------------------
    def where(self, name: str, *, timeout_s: float = 10.0) -> list[tuple[Member, int]]:
        """Pool members whose node-authorized compute service holds a model. (member, size)."""
        from .remote import NO_SERVICES, Member

        needle = name.strip().lower()
        try:
            members = Member.discover(timeout=timeout_s)
        except NO_SERVICES:
            return []                      # the node authorizes no pool service: no LAN holder
        out = []
        for member in members:
            device = member.beacon.device if member.beacon else {}
            for row in [*(device.get("models") or []), *(device.get("components") or [])]:
                if needle in str(row.get("name", "")).lower():
                    out.append((member, int(row.get("size") or 0)))
                    break
        return out

    def ensure(self, name: str, *, source: str = "",
               transfer: ModelTransfer | None = None, autodownload: bool = True) -> Model:
        """Obtain one exact filename under the existing shared target lock."""
        transfer = transfer or ModelTransfer()
        transfer.check()
        try:
            filename = safe_filename(name)
            if Path(filename).suffix.lower() not in hub.WEIGHT_SUFFIXES:
                raise ModelError("Choose an exact model weights filename")
        except Unsafe as exc:
            raise ModelError(str(exc)) from None
        self.store.mkdir(parents=True, exist_ok=True)
        target_lock = self.store / ('.download-' + hashlib.sha256(filename.encode()).hexdigest() + '.lock')
        with lock.held(target_lock, check=transfer.check):
            return self._obtain(filename, source, transfer, autodownload)

    _apart: Path | None = None

    def for_another_device(self, files_root: Path) -> Models:
        """This store as another device sees and asks it: only what `model_sharing.sendable` allows, ``files_root`` left out."""
        view = copy.copy(self)
        view._apart = files_root
        return view

    def _sendable(self, path: Path) -> bool:
        return self._apart is None or model_sharing.sendable(path, self.roots, self._apart)

    def _paths(self) -> list[Path]:
        return [path for path in hub.weight_paths(self.roots) if self._sendable(path)]

    def _held_file(self, name: str) -> Model | None:
        """An exact installed weights filename, including explicit companion downloads."""
        for path in self._paths():
            if path.name != name:
                continue
            try:
                info = path.stat()
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_size >= MIN_SIZE:
                return Model(path.name, path, info.st_size, info.st_mtime)
        return None

    def _obtain(self, name: str, source: str,
                transfer: ModelTransfer, autodownload: bool) -> Model:
        found = self._held_file(name)
        transfer.check()
        if found and not source:
            return found
        policy = self.sources()
        if policy not in ("internet", "lan", "both"):
            raise ModelError("Choose Internet only, LAN only, or Both before downloading models.")
        if found:
            if not autodownload:
                raise ModelError('The remote model reference is unverified, and automatic downloading is off')
            if policy == 'lan':
                raise ModelError('Select the current installed model; its remote reference cannot be verified with LAN only')
            pulled = self._internet_blob(source, transfer)
            sha256 = self.digest(found, check=transfer.check, object_id=pulled.name)
            return replace(found, verified_reference=VerifiedReference(source, pulled.name, sha256))
        if not autodownload:
            raise ModelError(f"{name} is not on this machine, and automatic downloading is off")
        if policy != "internet":
            for member, _size in self.where(name):
                transfer.note(f"Copying {name} from {member.name}")
                try:
                    return self._from_member(name, member, transfer)
                except PermissionError:
                    raise
                except (ModelError, OSError):
                    transfer.check()
        if policy == "lan":
            raise ModelError(f"No machine on your LAN has {name}; Internet downloads are disabled.")
        if not source:
            raise ModelError(f"no machine on this network has {name}, and no download was given")
        transfer.note(f"Downloading {name}")
        return self._from_internet(name, source, transfer)

    def _from_member(self, name: str, member: Member, transfer: ModelTransfer | None) -> Model:
        transfer = transfer or ModelTransfer()
        transfer.check()
        holds = member.models()
        transfer.check()
        holds += [component for row in list(holds) for component in row.get("components", [])]
        match = next((row for row in holds if row.get('name') == name), None)
        if match is None:
            raise ModelError(f"{member.name} no longer has {name}")
        try:
            fname = safe_filename(name)
        except Unsafe as exc:
            raise ModelError(str(exc)) from None
        if Path(fname).suffix.lower() not in hub.WEIGHT_SUFFIXES:
            raise ModelError(f"{fname!r} is not a weights file")
        self.store.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='.incoming-', dir=self.store) as staging:
            staged = Path(staging) / fname
            transfer.check()
            member.pull(name, staged, on_progress=transfer.progress, route="/models/")
            transfer.check()
            _require_weights(staged, fname)
            info = staged.stat()
            model = Model(fname, staged, info.st_size, info.st_mtime)
            digest = self.digest(model, check=transfer.check)
            return self._publish(staged, self.store / fname, digest, '', transfer)

    def _internet_blob(self, source: str, transfer: ModelTransfer) -> Path:
        """Resolve and obtain the actual guarded Hub pin once per transfer."""
        transfer.check()
        try:
            ref = reference(source, check=transfer.check)
            transfer.check()
            pulled = hub.pull(ref, on_progress=lambda got: transfer.progress(got.done_bytes, got.total_bytes),
                              cancel=transfer).resolve()
            transfer.check()
            return pulled
        except PermissionError:
            raise
        except (RemoteError, Refused, OSError, ValueError) as exc:
            transfer.check()
            raise ModelError(str(exc)) from None

    def _from_internet(self, name: str, source: str, transfer: ModelTransfer) -> Model:
        """Use the existing pinned/scanned Hub transfer and no-replace model publication."""
        self.store.mkdir(parents=True, exist_ok=True)
        pulled = self._internet_blob(source, transfer)
        return self._publish(pulled, self.store / safe_filename(name), pulled.name, source, transfer)

    def _publish(self, source: Path, target: Path, digest: str,
                 origin: str, transfer: ModelTransfer) -> Model:
        """Hold original publication ownership through metadata and final current proof."""
        with hfstore.Placement(source, target, digest, current=transfer.check) as placement:
            if placement.publish() != 'new':
                raise ModelError('The model target changed during transfer; refresh its inventory')
            transfer.check()
            if origin:
                model_components.remember(target, origin)
            transfer.check()
            info = target.stat(follow_symlinks=False)
            model = Model(target.name, target, info.st_size, info.st_mtime)
            verified = (VerifiedReference(origin, digest, self.digest(model, check=transfer.check, object_id=digest))
                        if origin else None)
            info = placement.commit()
            return Model(target.name, target, info.st_size, info.st_mtime, verified)

    def ensure_draft(self, model: Model, source: str, *,
                     on_progress: Callable[[int, int], None] | None = None) -> Path:
        """Fetch the small model that guesses ahead for ``model``, beside it.

        Taken from a machine on this network if one holds it, as the model itself is.
        """
        beside = model.path.with_suffix(hub.DRAFT_MARK + model.path.suffix)
        if beside.is_file():
            return beside
        policy = self.sources()
        if policy not in ("internet", "lan", "both"):
            raise ModelError("Choose download sources before getting an MTP head.")
        if policy != "internet" and self._draft_from_members(model, beside, on_progress):
            return beside
        if policy == "lan":
            raise ModelError("No machine on your LAN has this MTP head; Internet downloads are disabled.")
        got = self._from_internet(beside.name, source, ModelTransfer(progress=on_progress))
        if got.path != beside:
            promote(got.path, beside)
        return beside

    def _draft_from_members(self, model: Model, beside: Path, on_progress: Any) -> bool:
        """Ask the machines holding ``model`` for the draft that sits beside it."""
        from .remote import MemberError

        for member, _size in self.where(model.name):
            try:
                member.pull(
                    beside.name, beside, on_progress=on_progress, route="/models/")
            except (MemberError, OSError):
                continue
            return True
        return False

    def remove(self, name: str) -> bool:
        found = self.find(name)
        if found is None or self.store not in found.path.parents:
            return False
        found.path.unlink(missing_ok=True)
        return True

    def unfinished(self, *, stale_s: float = STALE_PART_S) -> list[dict[str, Any]]:
        """Part files left by downloads that stopped, newest first."""
        import time

        if not self.store.exists():
            return []
        now = time.time()
        out = []
        for path in self.store.glob("*.part"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if now - stat.st_mtime < stale_s:
                continue
            out.append({"name": path.name, "size": stat.st_size,
                        "modified": stat.st_mtime})
        out.sort(key=lambda r: r["modified"], reverse=True)
        return out

    def discard(self, name: str = "") -> list[str]:
        """Delete a part file and what it recorded, or every stale one. Returns names."""
        wanted = [r["name"] for r in self.unfinished()] if not name else [Path(name).name]
        gone = []
        for part in wanted:
            path = self.store / part
            if path.suffix != ".part" or self.store not in path.parents:
                continue
            if not path.exists():
                continue
            path.unlink(missing_ok=True)
            Path(str(path) + ".from").unlink(missing_ok=True)
            gone.append(part)
        return gone

    def free_gb(self) -> float:
        try:
            self.store.mkdir(parents=True, exist_ok=True)
            return round(shutil.disk_usage(self.store).free / 2**30, 1)
        except OSError:
            return 0.0


def draft_beside(model: Path) -> Path | None:
    """The small model kept next to ``model`` to guess ahead with, if one was got."""
    beside = model.with_suffix(hub.DRAFT_MARK + model.suffix)
    linked = model_components.linked(model, "mtp")
    info = model_components.record(model).get("components", {}).get("mtp", {})
    if linked and info.get("packaging") == "separate":
        return linked
    return beside if beside.is_file() else None




@dataclass
class Getting:
    """One model being fetched, and how far it has got."""

    id: str
    name: str
    source: str = ""
    state: str = "getting"          # getting | done | failed
    note: str = ""
    done: int = 0
    total: int = 0
    error: str = ""
    started_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    phase: str = "model"
    transfer: Transfer = field(default_factory=Transfer)
    pending_draft: bool = False
    components: list[dict] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "source": self.source,
                "state": self.state, "note": self.note, "done": self.done,
                "total": self.total, "error": self.error,
                "started_at": self.started_at, "finished_at": self.finished_at,
                "phase": self.phase, "speed_bps": self.transfer.speed,
                "eta_s": (self.transfer.eta if self.state == "getting"
                          and not self.pending_draft else None)}


class Downloads:
    """Model fetches running in the background, so a big one does not hold a request."""

    KEEP_S = 300.0

    def __init__(self, models: Models, *, slots: int = 1) -> None:
        self.models = models
        self.getting: dict[str, Getting] = {}
        self._lock = threading.Lock()
        self._sem = threading.Semaphore(slots)

    def start(self, name: str, *, source: str = "",
              autodownload: bool = True, components: list[dict] | None = None) -> Getting:
        with self._lock:
            for row in self.getting.values():
                if row.state == "getting" and row.name == name:
                    if row.source != source or row.components != (components or []):
                        raise ModelError('This exact model already has a different transfer in progress')
                    return row
            row = Getting(id=f"{int(time.time())}-{secrets.token_hex(3)}",
                          name=name, source=source, pending_draft=bool(components),
                          components=copy.deepcopy(components or []))
            self.getting[row.id] = row
        threading.Thread(target=self._run, args=(row, autodownload),
                         daemon=True, name=f"get-{row.id}").start()
        return row

    def _run(self, row: Getting, autodownload: bool) -> None:
        with self._sem:
            try:
                offset = 0
                last = 0.0

                def progress(done: int, total: int) -> None:
                    nonlocal last
                    row.transfer.update(done, total)
                    row.done = offset + done
                    row.total = offset + total if total else 0
                    now = time.monotonic()
                    if now - last >= 1 or done == total:
                        say(f"  {row.note or row.name}: {row.transfer.text()}")
                        last = now

                def note(text: str) -> None:
                    row.note = text
                    say(f"  {text}")

                got = self.models.ensure(row.name, source=row.source,
                                         transfer=ModelTransfer(progress=progress, note=note),
                                         autodownload=autodownload)
                offset = got.size
                for offer in row.components:
                    if offer["name"] == got.name and offer["packaging"] == "integrated":
                        model_components.link(got.path, got.path, offer)
                        row.pending_draft = False
                        continue
                    kind = offer["kind"]
                    row.phase = kind
                    row.pending_draft = False
                    row.transfer = Transfer()
                    row.total = offset + offer.get("size_bytes", 0)
                    note(f"Downloading {kind} for {got.name}")
                    companion = self.models.ensure(offer["name"], source=offer["ref"],
                                                   transfer=ModelTransfer(progress=progress, note=note), autodownload=autodownload)
                    model_components.link(got.path, companion.path, offer)
                    offset += companion.size
                    if offer["packaging"] == "integrated":
                        got = companion
                    row.pending_draft = False
                row.state = "done"
                row.name = got.name
                row.done = row.total = offset or got.size
                row.note = "Model and selected components ready" if row.components else "Model ready"
                say(f"  {row.note}: {row.name}")
            except Exception as exc:                  # noqa: BLE001
                row.state = "failed"
                row.error = str(exc)
            finally:
                row.finished_at = time.time()

    def active(self) -> list[Getting]:
        """Everything still running, plus anything that finished recently."""
        now = time.time()
        with self._lock:
            for key in [k for k, r in self.getting.items()
                        if r.finished_at and now - r.finished_at > self.KEEP_S]:
                del self.getting[key]
            rows = sorted(self.getting.values(), key=lambda r: r.started_at)
        return rows

