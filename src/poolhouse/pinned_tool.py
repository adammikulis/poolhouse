"""A program Poolhouse runs and does not ship: one pinned release, fetched the first time it is needed and kept.

A `Tool` is data: where it is kept and what it fetches. `ensure` checks each asset against the sha256 recorded with it (never the
one the release reports), has it format-checked and scanned (`fleet.releases.download`), unpacks it (`safenames.unpack`) and writes
the program whole. One process fetches at a time and the others use what it fetched. Nothing is run to install it, and nothing is
asked of a person.
"""

from __future__ import annotations

import shutil
import stat
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from poolhouse import files, net, provision
from poolhouse.fleet import releases
from poolhouse.http import ServerError
from poolhouse.lock import only_one
from poolhouse.log import say, warn
from poolhouse.safenames import Unsafe, unpack

__all__ = ["InstallFailed", "Program", "Tool", "ensure", "keep"]

WAIT_S = 1800.0


class InstallFailed(RuntimeError):
    """The binary could not be fetched; the message names why."""


@dataclass(frozen=True, slots=True)
class Program:
    """The file ``member`` of the asset ``asset``, of the GitHub release at ``url``, kept as ``target``."""

    url: str
    asset: str
    member: str
    target: Path
    sha256: str


@dataclass(frozen=True, slots=True)
class Tool:
    """``kept`` answers with the binary's path when it is kept here, else ''. ``programs`` names what to fetch for this machine
    and raises `InstallFailed` when nothing is pinned for it."""

    name: str
    version: str
    lock: Path
    kept: Callable[[], str]
    programs: Callable[[], Sequence[Program]]


def ensure(tool: Tool) -> str:
    """The pinned binary of ``tool``, fetched first when it is not kept. `InstallFailed` names why a fetch did not complete."""
    if binary := tool.kept():
        return binary
    programs = tool.programs()
    if refused := provision.download_refusal():
        raise InstallFailed(f"{tool.name} was not downloaded: {refused}")
    tool.lock.parent.mkdir(parents=True, exist_ok=True)
    with only_one(tool.lock, wait=True, timeout=WAIT_S, announce=warn, note=f"fetching {tool.name}"):
        if binary := tool.kept():
            return binary
        warn(f"{tool.name} is needed for the first time: downloading {tool.version} once")
        for one in programs:
            one.target.parent.mkdir(parents=True, exist_ok=True)
            keep(one.url, one.asset, one.member, one.target, sha256=one.sha256)
        return tool.kept()


def keep(url: str, want: str, member: str, target: Path, *, sha256: str) -> None:
    """Keep the file ``member`` of the asset ``want``, of the GitHub release at ``url``, as ``target``. The download is held to
    ``sha256``, the digest recorded here, never to the one the release reports. `InstallFailed` names why it was not."""
    try:
        release = net.default().json(url, net.Ask(purpose="tool releases", tries=3, headers={"Accept": "application/vnd.github+json"}))
    except (ServerError, OSError, ValueError) as why:
        raise InstallFailed(f"could not reach the release {url}: {why}") from None
    asset = next((a for a in (release.get("assets") or [] if isinstance(release, dict) else []) if a.get("name") == want), None)
    if asset is None:
        raise InstallFailed(f"the release {url} carries no {want}")
    asset = {**asset, "digest": f"sha256:{sha256}"}
    say(f"fetching {want}")
    with tempfile.TemporaryDirectory(prefix="poolhouse-tool-") as scratch:
        try:
            archive = releases.download(asset, scratch, pinned=True)
            staging = Path(scratch) / "unpacked"
            unpack(archive, staging)
        except (releases.UpdateError, Unsafe) as why:
            raise InstallFailed(f"{want} was not installed: {why}") from None
        found = next((p for p in staging.rglob(member) if p.is_file()), None)
        if found is None:
            raise InstallFailed(f"{want} holds no {member}")
        with files.writing(target, suffix=".part") as part:   # whole or absent: a kept tool is asked for without the lock
            shutil.copy2(found, part)
            part.chmod(stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
