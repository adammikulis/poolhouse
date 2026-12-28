"""Local project metadata and explicit source publication."""

from __future__ import annotations

import errno
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path

from poolhouse import paths, runtime_git
from poolhouse.activity import source_snapshot
from poolhouse.asked import Asked
from poolhouse.files import read_json, write_json, writing
from poolhouse.home import DEFAULT_NAME
from poolhouse.net import git
from poolhouse.redact import secrets

from . import project_source as source, runtime_wheel, wsl_startup
from .onboard.lan import primary_ip
from .wsl_network import ENV as BRIDGE_ENV


def local_candidates() -> tuple[Path, ...]:
    """Return local checkout candidates including installed source provenance."""
    found = (paths.source_checkout(), Path.cwd(), runtime_wheel.source_checkout())
    return tuple(one for one in found if one is not None)


def local_root(value: str) -> Path:
    """Validate a local path and translate Windows drive paths inside WSL."""
    if (not isinstance(value, str) or not value or len(value) > 2048
            or any(ord(c) < 32 for c in value) or value.startswith(("\\\\", "//"))):
        raise source.ProjectError("Choose an absolute local project path")
    if re.match(r"^[A-Za-z]:[\\/]", value) and wsl_startup.guest():
        try:
            value = subprocess.run(["wslpath", "-a", "-u", value], capture_output=True,
                                   text=True, timeout=5, check=True).stdout.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            raise source.ProjectError("Windows project path could not be resolved in WSL") from exc
        if len(value) > 2048 or any(ord(c) < 32 for c in value):
            raise source.ProjectError("Choose an absolute local project path")
    root = Path(value)
    if not root.is_absolute():
        raise source.ProjectError("Choose an absolute local project path")
    return root


def lan_host(port: int) -> str:
    """Return the daemon address reachable through its Windows bridge or LAN interface."""
    address = primary_ip()
    if configured := os.environ.get(BRIDGE_ENV):
        try:
            address = json.loads(configured)["address"][0]
            parsed = ipaddress.ip_address(address)
            if not parsed.is_private or parsed.is_loopback or parsed.is_unspecified:
                return ""
        except (ValueError, KeyError, TypeError, IndexError):
            return ""
    try:
        parsed = ipaddress.ip_address(address)
        if parsed.is_loopback or parsed.is_unspecified or parsed.is_multicast or not parsed.is_private:
            return ""
    except ValueError:
        return ""
    host = f"[{address}]" if parsed.version == 6 else address
    return f"https://{host}:{port}"


def bootstrap() -> bytes:
    """Return the fixed source verifier and Git helpers for authenticated bootstrapping."""
    helpers = Path(git.__file__).read_text(encoding="utf-8")
    module = Path(source.__file__).read_text(encoding="utf-8")
    module = module.replace("from poolhouse.home import DEFAULT_NAME", f"DEFAULT_NAME = {DEFAULT_NAME!r}")
    module = module.replace("from poolhouse.net import git", "git = _project_git")
    module = module.replace("from poolhouse.redact.secrets import PATTERNS", "")
    patterns = Path(secrets.__file__).read_text(encoding="utf-8")
    prefix = ("from types import SimpleNamespace\n"
              "_project_git_scope = {'__name__': 'poolhouse.net.git'}\n"
              f"exec({helpers!r}, _project_git_scope)\n"
              "_project_git = SimpleNamespace(**_project_git_scope)\n")
    return (prefix + f"exec({patterns!r}, globals())\nexec({module!r}, globals())\n").encode()


def identity(root: Path) -> str:
    """Return the project identity from checkout metadata or its Git origin."""
    attached = read_json(root / ".poolhouse-project.json", {})
    if isinstance(attached, dict) and attached.get("kind") == "project-checkout":
        return source.project_id(str(attached.get("project_id", "")))
    return git_identity(root)


def git_identity(root: Path) -> str:
    """Return the project identity from its Git origin or initial commit."""
    try:
        origin = git.run(["remote", "get-url", "origin"], cwd=root).stdout.strip()
        parts = urllib.parse.urlsplit(origin)
        if parts.scheme:
            origin = (parts.hostname or "") + parts.path
        elif ":" in origin:
            origin = origin.split("@")[-1].replace(":", "/", 1)
        origin = origin.removesuffix(".git").rstrip("/")
    except git.GitFailed as why:
        if why.status == runtime_git.UNANSWERED:
            raise   # no answer is not "no origin": naming the project by its first commit would name another one
        origin = git.run(["rev-list", "--max-parents=0", "HEAD"], cwd=root).stdout.strip()
    if not origin:
        raise source.ProjectError("Project has no Git identity")
    return hashlib.sha256(origin.encode()).hexdigest()[:32]


LIST_WAIT_S = 2.0
"""How long a listing waits for the project folders, all of them together."""
UNCHECKED = "not checked yet"
WITHHELD_BY_MACOS = "cannot be read: macOS is not letting Poolhouse into this folder"
NOT_ALLOWED = "cannot be read: Poolhouse is not allowed into this folder"
SILENT = "cannot be read: git did not answer in this folder"
REFUSALS = (os.strerror(errno.EPERM), os.strerror(errno.EACCES))
"""What git passes on of the system's own refusal to let it into a folder."""
MOVED = "This project folder moved or changed. Choose it again in Projects."
TERMINAL_ONLY = ("The app cannot join a submodule, a separate git directory or a worktree of a bare repository: "
                 "start work from a terminal agent in this folder.")


def _unreadable(root: Path, otherwise: str) -> str:
    """Why a folder that could not be read is not offered: one macOS protects is one it is withholding."""
    return WITHHELD_BY_MACOS if runtime_git.protected_by_macos(root) else otherwise


def _git_line(path: Path) -> str:
    """The text of one of git's pointer files as git reads it: only the line ending is not part of it."""
    return path.read_text(encoding="utf-8").rstrip("\r\n")


def own_worktree(root: Path) -> Path:
    """``root`` while it is still the very folder recorded and the top of a working tree of its own; the main working tree.

    Read from the files alone, for the two layouts they show the folder owns: its own ``.git`` directory (the main working
    tree is ``root``), and a linked worktree whose record in a repository's ``.git`` names this folder's ``.git`` back, as
    written and with no link followed (the main working tree is the folder around that ``.git``). A link, a folder that lost
    its ``.git`` (git would then answer for a repository around it) and a ``.git`` file leading anywhere else that is no such
    record are `MOVED`; a git directory kept elsewhere that is no folder's ``.git`` is `TERMINAL_ONLY`.
    """
    refused = source.ProjectError(MOVED)
    try:
        if root.resolve(strict=True) != root:
            raise refused
        dot = root / ".git"
        if dot.is_symlink():
            raise refused
        if dot.is_dir():
            if os.path.lexists(dot / "commondir"):
                raise refused
            return root
        pointer = _git_line(dot)
        if not pointer.startswith("gitdir: "):
            raise refused
        own = (root / pointer.removeprefix("gitdir: ")).resolve(strict=True)
        if not os.path.lexists(own / "commondir"):
            if own.name == ".git" or not own.is_dir():
                raise refused
            raise source.ProjectError(TERMINAL_ONLY)
        common = (own / _git_line(own / "commondir")).resolve(strict=True)
        back = os.path.normpath(own / _git_line(own / "gitdir"))
        if (own.parent != common / "worktrees" or os.path.normcase(back) != os.path.normcase(dot)
                or os.path.lexists(common / "commondir")):
            raise refused
        if common.name != ".git":
            raise source.ProjectError(TERMINAL_ONLY)
        return common.parent
    except (OSError, UnicodeError) as exc:
        raise refused from exc


@dataclass(frozen=True)
class AppFolder:
    """A project of the app as one request found it: its recorded ``root``, the main working tree its files give
    (`own_worktree`), and ``joinable()``, the folder the node may take if the person joins it, else why not."""

    root: Path
    tree: Path
    joinable: Callable[[], tuple[Path | None, str]]


@dataclass
class Project:
    id: str
    name: str
    root: str
    source_machine: str
    shared: bool = False
    source_hash: str = ""
    archive_sha256: str = ""
    size_bytes: int = 0
    files: int = 0
    excluded_files: int = 0
    chosen: bool = False
    """The person picked this folder; a row the app only found is not chosen."""
    git_id: str = ""
    """Git's own identity of the folder when it was chosen or shared, whatever a metadata file in it claims."""

    def public(self) -> dict:
        result = asdict(self)
        for private in ("root", "chosen", "git_id"):
            result.pop(private)
        return result


class ProjectRegistry:
    """Registered local projects and immutable source bundles. Making one reads only its own state: a project folder may be one that
    never answers, so folders are asked in `discover` and on threads of their own (`boards`)."""

    def __init__(self, root: Path, machine: str):
        self.root, self.machine = root, machine
        self.path = root / "projects.json"
        self.lock = threading.RLock()
        self._rows = threading.Lock()
        """Held for the tables below and never for a folder's answer: a listing does not wait on a change that reads a folder."""
        self._checks: dict[str, Asked[Path | str | None]] = {}
        self._candidates: dict[str, Path] = {}
        self._registered: set[str] = set()
        self._projects: dict[str, Project] = {}
        self._generations: dict[str, int] = {}
        stored = read_json(self.path, {})
        self._coding = stored.get("coding_selection", {"id": None, "revision": 0})
        self._coding_receipts = stored.get("coding_receipts", {})
        for row in stored.get("projects", []):
            project = Project(**{key: value for key, value in row.items() if key in Project.__dataclass_fields__})
            source.project_id(project.id)
            self._projects[project.id] = project

    def discover(self, candidates: tuple[Path, ...]) -> None:
        """Add the checkouts among ``candidates``. It waits on their folders, so the daemon calls it on a thread of its own."""
        for path in candidates:
            try:
                path = Path(git.run(["rev-parse", "--show-toplevel"], cwd=path.resolve()).stdout.strip()).resolve()
                identifier = identity(path)
            except (OSError, git.GitFailed, source.ProjectError):
                continue
            with self._rows:
                if identifier not in self._registered:   # the folder that was registered stays the one
                    self._candidates[identifier] = path
                self._projects.setdefault(identifier, Project(id=identifier, name=path.name, root=str(path), source_machine=self.machine))

    def register(self, root: Path, expected_project: str) -> dict:
        """Register a verified local Git project and return its Board metadata."""
        source.project_id(expected_project)
        root = local_root(str(root))
        try:
            top = Path(git.run(["rev-parse", "--show-toplevel"], cwd=root).stdout.strip()).resolve()
            identifier = identity(top)
            if identifier != expected_project:
                raise source.ProjectError("Local project identity does not match the requested project")
        except (OSError, git.GitFailed) as exc:
            raise source.ProjectError("Choose an available local Git project") from exc
        with self._rows:
            recorded = self._projects.get(identifier)
        git_id = git_identity(top) if recorded is None or Path(recorded.root) == top else ""
        with self.lock:
            with self._rows:   # found or made in one hold: two registrations at once make one row
                project = self._projects.setdefault(identifier, Project(id=identifier, name=top.name, root=str(top),
                                                                        source_machine=self.machine))
                self._candidates[identifier] = top
                self._registered.add(identifier)
            if git_id and Path(project.root) == top:
                project.chosen, project.git_id = True, git_id
            self._save()
        return self._board(project, self._check(identifier).ask(), LIST_WAIT_S)

    def candidates(self) -> list[dict]:
        with self._rows:
            return [{"id": identifier, "name": path.name} for identifier, path in self._candidates.items()]

    def get(self, identifier: str) -> Project:
        source.project_id(identifier)
        with self._rows:
            project = self._projects.get(identifier)
            if project is None:
                raise source.ProjectError("Project is not registered here")
            return project

    def joinable(self, identifier: str) -> Path:
        """The folder of a project the person chose or shared, checked as the node may take it now: still its own worktree
        (`own_worktree`), with git's identity from when it was chosen, as `validate_project` takes it."""
        project = self.get(identifier)
        root = Path(project.root)
        main = own_worktree(root)
        try:
            top = git.run(["rev-parse", "--show-toplevel"], cwd=root, protocols="").stdout.rstrip("\r\n")
            if Path(top) != root or git_identity(root) != (project.git_id or project.id):
                raise source.ProjectError(MOVED)
            protected = source_snapshot.protected_roots(dict(os.environ))
            for folder in {root, main}:
                source_snapshot.validate_project(folder, protected)
        except (OSError, RuntimeError, git.GitFailed) as exc:
            raise source.ProjectError("This project folder cannot be shared with a workspace: "
                                      f"{exc}") from exc
        return root

    def list(self) -> list[dict]:
        with self._rows:
            return [project.public() for project in self._projects.values() if project.shared]

    def _save(self) -> None:
        with self._rows:
            projects = [asdict(p) for p in self._projects.values()]
        write_json(self.path, {"projects": projects,
                               "coding_selection": self._coding, "coding_receipts": self._coding_receipts})

    @staticmethod
    def _coding_current(current) -> None:
        if current() is not True:
            raise PermissionError("This coding folder choice ended. Choose it again.")

    def coding_revision(self, *, current) -> int:
        with self.lock:
            self._coding_current(current)
            revision = self._coding["revision"]
            if type(revision) is not int or revision < 0:
                raise source.ProjectError("The coding folder selection is invalid.")
            self._coding_current(current)
            return revision

    def resolve_coding_project(self, identifier: str, *, current) -> Project:
        """Validate one registered task binding independently of the default selection."""
        self._coding_current(current)
        project = self.get(identifier)
        root = Path(project.root)
        stamp = root.stat()
        if root.resolve(strict=True) != root:
            raise source.ProjectError("The coding folder changed. Choose it again.")
        source_snapshot.validate_project(root, source_snapshot.protected_roots(dict(os.environ)))
        top = git.run(["rev-parse", "--show-toplevel"], cwd=root, protocols="").stdout.strip()
        after = root.stat()
        if (Path(top).resolve(strict=True) != root or identity(root) != identifier
                or (stamp.st_dev, stamp.st_ino) != (after.st_dev, after.st_ino)):
            raise source.ProjectError("The coding folder changed. Choose it again.")
        self._coding_current(current)
        return project

    def coding_project(self, *, current) -> Project | None:
        """Resolve the chosen registered project under current local storage policy."""
        with self.lock:
            self._coding_current(current)
            identifier = self._coding["id"]
        result = None if identifier is None else self.resolve_coding_project(identifier, current=current)
        self._coding_current(current)
        return result

    def coding_operation(self, operation: str, *, current) -> dict | None:
        """Read an inert operation receipt without changing the current preference."""
        source.project_id(operation)
        with self.lock:
            self._coding_current(current)
            receipt = self._coding_receipts.get(operation)
        if receipt is None:
            return None
        self.resolve_coding_project(receipt["id"], current=current)
        with self.lock:
            self._coding_current(current)
            return {**receipt, "current": receipt == self._coding}

    def coding_operation_current(self, operation: str, revision: int, *, current) -> bool:
        with self.lock:
            if operation not in self._coding_receipts:
                return self.coding_revision(current=current) == revision
        return self.coding_operation(operation, current=current)["current"]

    def select_coding(self, identifier: str, operation: str, revision: int, *, current) -> dict:
        """Compare-and-set a preference; repeated operations never select it again."""
        source.project_id(operation)
        self.resolve_coding_project(identifier, current=current)
        with self.lock:
            self._coding_current(current)
            previous = self._coding_receipts.get(operation)
            if previous is not None:
                if previous["id"] != identifier:
                    raise source.ProjectError("This coding folder operation changed.")
                self._coding_current(current)
                return {**previous, "current": previous == self._coding}
            if type(revision) is not int or revision != self.coding_revision(current=current):
                raise source.ProjectError("A newer coding folder was chosen. Choose this folder again.")
            old = self._coding
            selected = {"id": identifier, "revision": revision + 1}
            self._coding, self._coding_receipts[operation] = selected, selected
            try:
                self._coding_current(current)
                self._save()
                self._coding_current(current)
            except (OSError, ValueError, RuntimeError):
                self._coding = old
                self._coding_receipts.pop(operation, None)
                self._save()
                raise
            return {**selected, "current": True}

    def share(self, candidate: str, name: str = "") -> Project:
        with self._rows:
            root = self._candidates.get(candidate)
        if root is None:
            raise source.ProjectError("Choose an available local project")
        identifier = identity(root)
        with self.lock:
            generation = self._generations.get(identifier, 0)
        manifest, packed = source.build(root, identifier)
        source.verify(packed, identifier, manifest["source_hash"])
        project = Project(id=identifier, name=name.strip() or root.name, root=str(root),
                          source_machine=self.machine, shared=True, chosen=True, git_id=git_identity(root),
                          source_hash=manifest["source_hash"],
                          archive_sha256=hashlib.sha256(packed).hexdigest(), size_bytes=manifest["size_bytes"],
                          files=len(manifest["files"]), excluded_files=manifest["excluded_files"])
        with self.lock:
            if self._generations.get(identifier, 0) != generation:
                raise source.ProjectError("Project was unshared while its source was being read")
            target = self._bundle(project)
            with writing(target) as temporary:
                temporary.write_bytes(packed)
            with self._rows:
                self._projects[identifier] = project
            self._save()
            return project

    def unshare(self, identifier: str) -> None:
        with self.lock:
            project = self.get(identifier)
            self._generations[identifier] = self._generations.get(identifier, 0) + 1
            if not project.shared:
                raise source.ProjectError("Project is not shared here")
            project.shared = project.chosen = False
            self._save()

    def _bundle(self, project: Project) -> Path:
        return self.root / "project-bundles" / project.id / (project.source_hash + ".zip")

    def snapshot(self, identifier: str, revision: str) -> bytes:
        with self.lock:
            project = self.get(identifier)
            if not project.shared:
                raise source.ProjectError("Project is not shared here")
            if revision != project.source_hash:
                raise source.ProjectError("Project source revision is no longer published")
            data = self._bundle(project).read_bytes()
            if len(data) > source.MAX_ARCHIVE or hashlib.sha256(data).hexdigest() != project.archive_sha256:
                raise source.ProjectError("Published project bundle failed verification")
            return data

    def boards(self) -> list[dict]:
        """Return registered board metadata without checkout paths or source bundles. Each folder is asked on a thread of its own and the
        listing waits `LIST_WAIT_S` for all of them: one that has not answered is not checked yet, never gone."""
        with self._rows:
            projects = list(self._projects.values())
        asked = [(project, self._check(project.id).ask()) for project in projects]
        until = time.monotonic() + LIST_WAIT_S
        return [self._board(project, check, max(0.0, until - time.monotonic())) for project, check in asked]

    def _check(self, identifier: str) -> Asked[Path | str | None]:
        """The one question of a project's folder (`_inspect`): None until it has answered."""
        with self._rows:
            check = self._checks.get(identifier)
            if check is None:
                check = self._checks[identifier] = Asked(partial(self._inspect, identifier), None)
        return check

    def _inspect(self, identifier: str) -> Path | str:
        """Where the project's folder really is, while it is still that project; else why it is not offered, "" for one that is not
        there or holds another."""
        root = Path(self.get(identifier).root)
        try:
            root.stat()   # not `is_dir`, which calls a folder it may not read no folder
            return root.resolve() if identity(root) == identifier else ""
        except git.GitFailed as why:
            if why.status == runtime_git.UNANSWERED:
                return _unreadable(root, SILENT)
            return _unreadable(root, NOT_ALLOWED) if any(words in str(why) for words in REFUSALS) else ""
        except PermissionError:
            return _unreadable(root, NOT_ALLOWED)
        except (OSError, source.ProjectError):
            return ""

    def _board(self, project: Project, check: Asked[Path | str | None], wait_s: float) -> dict:
        found = check.get(wait_s)
        if check.waiting_s() > runtime_git.LOCAL_S:
            found = _unreadable(Path(project.root), SILENT)
        elif found is None:
            found = UNCHECKED
        available = isinstance(found, Path)
        row = {"id": project.id, "name": project.name, "machine": self.machine, "available": available,
               "preferred": available and self._candidates.get(project.id) == found}
        if not available and found:
            row["problem"] = found
        return row

    def catalogue(self) -> dict:
        code = bootstrap()
        return {"projects": self.list(), "machine": self.machine, "capabilities": ["project-source"],
                "bootstrap_sha256": hashlib.sha256(code).hexdigest()}


def answer(handler, registry: ProjectRegistry | None, parsed) -> bool:
    """Answer authenticated source catalogue and immutable bundle requests."""
    prefix = "/workspace/v1/projects"
    if not parsed.path.startswith(prefix) or registry is None:
        return False
    pieces = parsed.path.removeprefix(prefix).strip("/").split("/")
    try:
        if parsed.path == prefix:
            handler._send(200, registry.catalogue())
        elif pieces == ["bootstrap"]:
            handler._send(200, {}, raw=bootstrap(), content_type="text/x-python")
        elif len(pieces) == 2 and pieces[1] == "snapshot":
            revision = urllib.parse.parse_qs(parsed.query).get("hash", [""])[0]
            handler._send(200, {}, raw=registry.snapshot(pieces[0], revision), content_type="application/zip")
        else:
            return False
    except (source.ProjectError, OSError) as exc:
        handler._send(400, {"error": str(exc)})
    return True
