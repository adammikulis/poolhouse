"""Install signed releases over a bundled copy, once nothing is running."""

from __future__ import annotations

import contextlib
import logging
import re
import shutil
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from poolhouse import home, net, platform as host
from poolhouse.files import promote
from poolhouse.http import ServerError, ServerUnreachable
from poolhouse.httpguard import Refused
from poolhouse.lock import Busy
from poolhouse.net import provenance
from poolhouse.safenames import Unsafe, safe_filename, unpack

from . import signing, updates

__all__ = [
    "REPO",
    "Release",
    "UpdateError",
    "apply_if_newer",
    "asset_for",
    "check",
    "complete_install",
    "download",
    "download_release",
    "install",
    "platform_key",
    "restore_install",
    "watch",
]

_LOG = logging.getLogger(__name__)

REPO = "adammikulis/poolhouse"
API = "https://api.github.com/repos/{repo}/releases/latest"
TIMEOUT = 30.0

SIGNATURE_SUFFIX = ".sig"
SIGNATURE_LIMIT = 16384

COMPANIONS = ("poolhouse", "poolhouse-headless", "poolhouse.exe", "poolhouse-headless.exe")
"""What a release download holds beside the thing that is running. An update replaces the
whole install, not the one binary that happened to notice it: the daemon and the CLI on
different versions is the bug this list exists to prevent."""


class UpdateError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Release:
    version: str
    url: str
    notes: str
    assets: tuple[dict[str, Any], ...]
    checked_at: float

    def newer_than(self, version: str) -> bool:
        """False when the running version is unknown: nothing is newer than nothing."""
        if not version.strip():
            return False
        return _parse(self.version) > _parse(version)


def _parse(version: str) -> tuple[int, ...]:
    cleaned = version.strip().lstrip("vV").split("-")[0].split("+")[0]
    out = []
    for part in cleaned.split("."):
        digits = "".join(c for c in part if c.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out) or (0,)


def platform_key() -> str:
    """The asset name fragment for this machine."""
    arch = "arm64" if host.arch() == "arm64" else "x86_64"
    if sys.platform == "darwin":
        return f"macos-{arch}"
    if sys.platform == "win32":
        return f"windows-{arch}"
    return f"linux-{arch}"


def check(repo: str = REPO, *, timeout: float = TIMEOUT) -> Release:
    """Ask GitHub for the newest release."""
    try:
        body = net.default().json(API.format(repo=repo), net.Ask(
            purpose="update check", tries=3, headers={"Accept": "application/vnd.github+json"}))
    except ServerUnreachable as exc:
        raise UpdateError(f"could not reach GitHub: {exc}") from None
    except ServerError as exc:
        raise UpdateError(f"could not reach GitHub: {exc.status}") from None
    except (OSError, ValueError) as exc:
        raise UpdateError(f"could not reach GitHub: {exc}") from None
    if not isinstance(body, dict):
        raise UpdateError("GitHub answered with something that is not a release")
    return Release(
        version=str(body.get("tag_name") or "").lstrip("v"),
        url=str(body.get("html_url") or ""),
        notes=str(body.get("body") or ""),
        assets=tuple(body.get("assets") or ()),
        checked_at=time.time(),
    )


def asset_for(release: Release, key: str = "") -> dict[str, Any] | None:
    """The download for this machine, or None if the release has none."""
    key = key or platform_key()
    for asset in release.assets:
        name = str(asset.get("name", ""))
        if key in name and not name.endswith(SIGNATURE_SUFFIX):
            return asset
    return None


def download(asset: dict[str, Any], into: Path | str, *, on_progress: Any = None,
             allow_unscanned: bool = False, pinned: bool = False) -> Path:
    """Fetch one asset through the net pipeline and check it against its ``digest`` (a ``pinned`` one, which this project
    records, or the one GitHub reports for it); an asset with no digest, or a name that is not one plain file name, is
    refused before anything is fetched.

    The file is format-checked and virus-scanned; an archive that no scanner could look at is kept only with
    ``allow_unscanned``, or when it is ``pinned``, there is no scanner and no saved policy refuses it.
    """
    want = str(asset.get("digest") or "").removeprefix("sha256:").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise UpdateError(f"{asset.get('name')!r} comes with no sha256 digest to check it against")
    try:
        name = safe_filename(str(asset["name"]))
    except Unsafe as exc:
        raise UpdateError(f"the asset's name is not a usable file name: {exc}") from None
    into = Path(into).expanduser()
    into.mkdir(parents=True, exist_ok=True)
    target = into / name
    progress = (lambda done, total: on_progress(done, total)) if on_progress else None
    hooks = on_progress if isinstance(on_progress, net.Hooks) else net.Hooks(progress=progress)
    try:
        net.download(str(asset["browser_download_url"]), target, net.Want(
            sha256=want, size=int(asset.get("size") or 0), require_digest=True,
            allow_unscanned=allow_unscanned, pinned=pinned,
            max_bytes=8 << 30, purpose="release download"),
            pipeline=net.default(), hooks=hooks)
    except net.ChecksumMismatch:
        raise UpdateError("the download does not match its sha256 digest") from None
    except (net.Blocked, net.Truncated, ServerError, OSError, Refused) as exc:
        raise UpdateError(f"download failed: {exc}") from None
    return target


def download_release(release: Release, asset: dict[str, Any], into: Path | str, *,
                     on_progress: Any = None) -> Path:
    """Fetch a release asset and keep it only if its ``.sig`` verifies against the pinned key."""
    name = str(asset["name"])
    sig = next((a for a in release.assets if a.get("name") == name + SIGNATURE_SUFFIX), None)
    if sig is None:
        raise UpdateError(f"{name} has no signature, so it is not installed")
    with tempfile.TemporaryDirectory(prefix="poolhouse-sig-") as tmp:
        signature = download(sig, tmp, allow_unscanned=True).read_bytes()[:SIGNATURE_LIMIT]
    target = download(asset, into, on_progress=on_progress)
    try:
        signing.verify_file(target, signature)
    except signing.SignatureError as exc:
        target.unlink(missing_ok=True)
        provenance.sidecar(target).unlink(missing_ok=True)
        raise UpdateError(f"{name} is not installed: {exc}") from None
    return target


def install(archive: Path | str, *, app_path: Path | str | None = None, keep_backup: bool = False) -> Path:
    """Unpack a downloaded release over the running one. Returns what it replaced.

    The replacement is atomic per item: the new copy is unpacked beside the old, and only
    then swapped in, so an interrupted install leaves the working copy alone. A copy the
    Windows installer put there is left as it is: the release's installer is handed to
    `updates.relaunch`, which runs it in place of the program.
    """
    archive = Path(archive).expanduser()
    target = Path(app_path).expanduser() if app_path else updates.running_path()
    if target is None:
        raise UpdateError("cannot tell what to replace; install it by hand")

    staging = Path(tempfile.mkdtemp(prefix="poolhouse-update-", dir=str(target.parent)))
    try:
        try:
            unpack(archive, staging)
        except (Unsafe, zipfile.BadZipFile) as exc:
            raise UpdateError(f"refusing the download: {exc}") from None
        if setup := _setup_for(staging, target):
            updates.hand_to_setup(setup)
            return target
        found = _pick(staging, target.name)
        if found is None:
            raise UpdateError(f"the download has no {target.name} in it")
        _restore_modes(found)

        backup = target.with_name(target.name + ".old")
        if keep_backup and (backup.exists() or backup.is_symlink()):
            raise UpdateError("An earlier runtime backup requires recovery before another installation.")
        shutil.rmtree(backup, ignore_errors=True)
        backup.unlink(missing_ok=True)
        if target.exists():
            promote(target, backup)
        promote(found, target)
        if not keep_backup:
            shutil.rmtree(backup, ignore_errors=True)
        _replace_companions(staging, target)
        return target
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _setup_for(staging: Path, target: Path) -> Path | None:
    """The Windows installer the download carries, copied out of the download, where ``target`` is a copy that installer put there
    (its uninstaller is beside it): the window installed with it is updated by the installer, which replacing one file would not do."""
    found = next(staging.rglob("*-setup.exe"), None)
    if found is None or not (target.parent / "uninstall.exe").is_file():
        return None
    kept = home.state("update-setup")
    shutil.rmtree(kept, ignore_errors=True)
    kept.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(found, kept / found.name))


def complete_install(target: Path) -> None:
    """Remove the retained runtime backup after replacement readiness is verified."""
    backup = target.with_name(target.name + ".old")
    if backup.is_symlink():
        raise UpdateError("Runtime backup cannot be a symbolic link.")
    shutil.rmtree(backup)


def restore_install(target: Path) -> Path | None:
    """Restore the retained runtime and preserve the failed replacement beside it."""
    backup = target.with_name(target.name + ".old")
    if backup.is_symlink():
        raise UpdateError("Runtime backup cannot be a symbolic link.")
    if not backup.exists():
        return None
    retained = Path(tempfile.mkdtemp(prefix="poolhouse-failed-runtime-", dir=target.parent))
    if target.exists():
        promote(target, retained / target.name)
    promote(backup, target)
    return retained


def _replace_companions(staging: Path, target: Path) -> list[Path]:
    """The rest of the download, put beside what was just replaced.

    A headless install is two files -- ``poolhouse`` and ``poolhouse-headless`` -- from one
    zip. Replacing only the one that noticed the release leaves the CLI a version behind
    the daemon it drives, which is the shape of bug that costs an afternoon. Only names
    that are already there are replaced: this puts nothing new on a machine.
    """
    done: list[Path] = []
    for name in COMPANIONS:
        if name == target.name:
            continue
        beside = target.parent / name
        if not beside.is_file():
            continue
        new = _pick(staging, name)
        if new is None or not new.is_file():
            continue
        _restore_modes(new)
        try:
            promote(new, beside)
        except OSError:                               # a busy file on Windows; not fatal
            continue
        done.append(beside)
    return done


def _pick(staging: Path, name: str) -> Path | None:
    direct = staging / name
    if direct.exists():
        return direct
    for candidate in staging.rglob(name):
        return candidate
    return None


def _restore_modes(path: Path) -> None:
    """Zip does not carry the executable bit on every platform."""
    if path.is_file():
        path.chmod(path.stat().st_mode | 0o111)
        return
    for item in path.rglob("*"):
        if item.is_file() and (item.parent.name == "MacOS" or not item.suffix):
            item.chmod(item.stat().st_mode | 0o111)


def apply_if_newer(*,
                   admission: Callable[..., contextlib.AbstractContextManager[Any]] = contextlib.nullcontext,
                   ready: Callable[[], bool] = lambda: True,
                   restart: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Resolve a verified newer release before admitting its installation."""
    target = updates.running_path()
    if target is None:
        return {"ok": False, "installed": False,
                "error": "this copy was installed with pip; update it with pip"}
    now = updates.current_version()
    try:
        release = check()
        if not release.newer_than(now):
            return {"ok": True, "installed": False, "version": now}
        asset = asset_for(release)
        if asset is None:
            return {"ok": False, "installed": False,
                    "error": f"release {release.version} has no download for this machine"}
        with tempfile.TemporaryDirectory(prefix="poolhouse-update-") as directory:
            archive = download_release(release, asset, directory)

            def current() -> bool:
                return ready() and updates.running_path() == target and updates.current_version() == now

            if not current():
                return {"ok": True, "installed": False, "version": updates.current_version()}
            with admission(current):
                if not current():
                    return {"ok": True, "installed": False, "version": updates.current_version()}
                install(archive, app_path=target)
                result = {"ok": True, "installed": True, "version": release.version}
                if restart is not None:
                    result["restarted"] = bool(restart())
                return result
    except UpdateError as exc:
        return {"ok": False, "installed": False, "error": str(exc)}


def watch(*, wanted: Callable[[], bool], idle: Callable[[], bool],
          restart: Callable[[], Any] | None = None,
          every: float = 24 * 3600, first_after_s: float = 300.0, rounds: int = 0,
          admission: Callable[..., contextlib.AbstractContextManager[Any]] = contextlib.nullcontext) -> threading.Thread:
    """Check releases every ``every`` seconds (``rounds`` times, 0 for ever) and install them when the machine is idle."""
    bring_back = restart if restart is not None else updates.restart_after_update
    # Recorded here rather than from inside the thread: which mode this machine is in is
    # known the moment the watcher is set up, and a loop writing it on every turn is a loop
    # scribbling over shared state for no reason.
    updates.note(tracking="releases")

    def loop() -> None:
        time.sleep(first_after_s)
        seen = 0
        while not rounds or seen < rounds:
            seen += 1
            try:
                if wanted() and idle():
                    got = apply_if_newer(admission=admission, ready=lambda: wanted() and idle(),
                                         restart=bring_back)
                    updates.note(checked_at=time.time(), error=str(got.get("error") or ""))
                    if got.get("restarted"):
                        return
            except Busy:
                pass
            except Exception as exc:                  # noqa: BLE001
                _LOG.exception("Release update check failed")
                updates.note(checked_at=time.time(), error=str(exc))
            time.sleep(every)

    thread = threading.Thread(target=loop, daemon=True, name="updates")
    thread.start()
    return thread
