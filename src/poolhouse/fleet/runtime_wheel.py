"""Build immutable runtime wheels from a git revision."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from dataclasses import asdict, dataclass
from email.parser import BytesParser
from importlib.metadata import Distribution, PackageNotFoundError, distribution
from pathlib import Path

from packaging.version import Version

from poolhouse import runtime, runtime_git, worktreerules
from poolhouse.files import write_json, writing
from poolhouse.fleet import compute_artifact
from poolhouse.fleet.wheel_provenance import ORIGIN, stamp, wheel_commit, write_wheel
from poolhouse.installed import extras
from poolhouse.lock import only_one
from poolhouse.net import packages, uvinstall
from poolhouse.safenames import unpack


def source_checkout() -> Path | None:
    """Return the tracked source checkout recorded in the installed runtime."""
    marker = Path(__file__).with_name(ORIGIN)
    if not marker.is_file():
        return None
    source = Path(marker.read_text(encoding="utf-8").strip())
    return source if source.is_absolute() and (source / ".git").exists() else None


def cache_wheel(wheel: Path, commit: str, *, prefix: Path | None = None) -> Path:
    """Retain a stamped runtime wheel in the owning installation prefix."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("runtime wheel cache requires a full commit")
    if wheel_commit(wheel) != commit:
        raise ValueError("runtime wheel commit does not match its cache key")
    target = Path(prefix or sys.prefix) / "poolhouse-wheels" / commit / wheel.name
    compute_artifact.cache(wheel, target, commit)
    with writing(target) as temporary:
        shutil.copyfile(wheel, temporary)
    return target


def current_wheel() -> Path | None:
    """Return the wheel of the imported immutable runtime: the frozen app's bundled one, else the one cached in this
    installation, made from the installed files when pip kept none. None for a checkout."""
    if getattr(sys, "frozen", False):
        found = list((Path(getattr(sys, "_MEIPASS", "")) / "wheels").glob("poolhouse-*.whl"))
        commit = wheel_commit(found[0]) if len(found) == 1 else ""
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise OSError("this app bundles no runtime wheel; update the installed app")
        return found[0]
    installed = _installed()
    marker = Path(__file__).with_name("built-from")
    if marker.is_file():
        commit = marker.read_text(encoding="utf-8").strip()
    else:
        commit = _vcs_commit(installed) if installed is not None else ""
        if not commit:
            return None
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise OSError("the installed runtime has no full commit provenance")
    found = list((Path(sys.prefix) / "poolhouse-wheels" / commit).glob("poolhouse-*.whl"))
    if not found and installed is not None:
        found = [_repack(installed, commit)]
    if len(found) != 1:
        raise OSError("the current runtime wheel is unavailable; update the installed runtime before installing libraries")
    try:
        if wheel_commit(found[0]) != commit:
            raise OSError("the cached wheel does not match the installed runtime")
    except (UnicodeError, ValueError, zipfile.BadZipFile) as exc:
        raise OSError("the cached runtime wheel is invalid") from exc

    return found[0]


def _installed() -> Distribution | None:
    """The distribution record of this very code; None when it runs from somewhere pip did not put it."""
    try:
        found = distribution("poolhouse")
    except PackageNotFoundError:
        return None
    mine = Path(str(found.locate_file("poolhouse/fleet/runtime_wheel.py")))
    return found if mine.resolve() == Path(__file__).resolve() else None


def _vcs_commit(installed: Distribution) -> str:
    """The full commit pip recorded for an install from a repository (PEP 610), or ""."""
    try:
        said = json.loads(installed.read_text("direct_url.json") or "{}")
    except ValueError:
        return ""
    return str((said.get("vcs_info") or {}).get("commit_id") or "")


def _repack(installed: Distribution, commit: str) -> Path:
    """Cache the wheel pip did not keep, made from the files it installed. The compute companion is not among them, so the
    wheel does not name one."""
    contents, record = {}, ""
    for file in installed.files or ():
        top = file.parts[0]
        if top.endswith(".dist-info"):
            record = f"{top}/RECORD"
            if file.name in ("RECORD", "INSTALLER", "REQUESTED", "direct_url.json"):
                continue
        elif top != "poolhouse" or file.suffix == ".pyc" or "__pycache__" in file.parts:
            continue
        contents[file.as_posix()] = Path(str(installed.locate_file(file))).read_bytes()
    contents.pop(compute_artifact.MANIFEST, None)
    contents[record] = b""
    contents["poolhouse/fleet/built-from"] = (commit + "\n").encode()
    with tempfile.TemporaryDirectory(prefix="poolhouse-runtime-wheel-") as temporary:
        wheel = Path(temporary) / f"poolhouse-{Version(installed.version)}-py3-none-any.whl"   # a file name takes no `-dev.1`
        write_wheel(wheel, contents)
        return cache_wheel(wheel, commit)


@dataclass(frozen=True, slots=True)
class Target:
    """Where and by whom a runtime is built: its prefix, the creation record written first and the host Python."""

    prefix: Path | None = None
    creator: dict | None = None
    host: Path | None = None


def build(checkout: Path, commit: str, stage: Path, *, timeout: float, target: Target | None = None) -> runtime.Runtime:
    """Build an isolated runtime from the committed snapshot of one revision; its source stays in `stage`."""
    target = target or Target()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("a runtime is built from a full commit")
    snapshot = stage / "source.zip"
    view = stage / "git-view"
    runtime_git.object_view(checkout, view)
    _run(["git", "-C", str(view), "archive", "--format=zip", "--output", str(snapshot), commit], timeout)
    source, wheels = stage / "source", stage / "wheels"
    unpack(snapshot, source)
    _run([str(target.host or sys.executable), "-m", "pip", "wheel", "--no-deps", "--wheel-dir", str(wheels), str(source)], timeout)
    found = list(wheels.glob("poolhouse-*.whl"))
    if len(found) != 1:
        raise ValueError("source revision must build exactly one poolhouse wheel")
    stamp(found[0], commit, checkout)
    return _candidate_prepare(found[0], commit, checkout, timeout=timeout, target=target)


CANDIDATE = """import hashlib,json,os,sys,tempfile
from pathlib import Path
wheel=Path(sys.argv[1]).resolve(strict=True)
payload=json.load(sys.stdin)
raw=wheel.read_bytes()
assert hashlib.sha256(raw).hexdigest()==payload['wheel_sha256'], 'Candidate wheel changed'
private=tempfile.TemporaryDirectory(prefix='poolhouse-candidate-builder-')
frozen=Path(private.name)/wheel.name
frozen.write_bytes(raw)
sys.path.insert(0,str(frozen))
from poolhouse.fleet import runtime_wheel

def isolated():
 for name,module in tuple(sys.modules.items()):
  if name=='poolhouse' or name.startswith('poolhouse.'):
   assert str(getattr(module,'__file__','')).startswith(str(frozen)+os.sep+'poolhouse'+os.sep), 'Candidate imported caller code'
isolated()
result=runtime_wheel.candidate_prepare(payload)
isolated()
print(json.dumps(result,sort_keys=True))
"""


def _candidate_prepare(wheel: Path, commit: str, checkout: Path, *, timeout: float, target: Target) -> runtime.Runtime:
    """Use the immutable candidate's artifact builder and cache policy, never the caller's."""
    payload = {'source': str((wheel.parent.parent / 'source').resolve()), 'wheel': str(wheel.resolve()), 'commit': commit,
               'checkout': str(checkout.resolve()), 'timeout': timeout, 'target': asdict(target),
               'wheel_sha256': hashlib.sha256(wheel.read_bytes()).hexdigest()}
    payload['target'] = {key: str(value) if isinstance(value, Path) else value for key, value in payload['target'].items()}
    output = _run([str(target.host or sys.executable), '-B', '-I', '-c', CANDIDATE, str(wheel.resolve())],
                  timeout, input=json.dumps(payload))
    result = json.loads(output)
    if (not isinstance(result, dict) or set(result) != {'runtime', 'wheel_sha256', 'companion_sha256'}
            or not isinstance(result['runtime'], dict)
            or set(result['runtime']) != {'prefix', 'commit', 'version', 'identity'}):
        raise ValueError('Candidate runtime returned an invalid result')
    row = result['runtime']
    if any(not isinstance(value, str) for value in row.values()):
        raise ValueError('Candidate runtime returned invalid metadata')
    manifest = compute_artifact.from_wheel(wheel)
    if (row['commit'] != commit or wheel_commit(wheel) != commit or manifest is None
            or manifest.get('source') != commit or manifest.get('sha256') != result['companion_sha256']
            or hashlib.sha256(wheel.read_bytes()).hexdigest() != result['wheel_sha256']
            or (target.prefix is not None and Path(row['prefix']) != target.prefix)):
        raise ValueError('Candidate runtime does not match its requested source and artifacts')
    return runtime.verify(runtime.Runtime(Path(row['prefix']), commit, row['version'], row['identity']))


def candidate_prepare(payload: dict) -> dict:
    """Fixed isolated build continuation, called only by the immutable runtime builder."""
    if set(payload) != {'source', 'wheel', 'commit', 'checkout', 'timeout', 'target', 'wheel_sha256'}:
        raise ValueError('Candidate build request has unexpected fields')
    source, wheel = Path(payload['source']), Path(payload['wheel'])
    if (source.is_symlink() or wheel.is_symlink() or source.parent != wheel.parent.parent
            or wheel.parent.name != 'wheels' or source.name != 'source'
            or wheel_commit(wheel) != payload['commit']
            or hashlib.sha256(wheel.read_bytes()).hexdigest() != payload['wheel_sha256']):
        raise ValueError('Candidate build inputs changed or escaped their source stage')
    fields = dict(payload['target'])
    if set(fields) != {'prefix', 'creator', 'host'}:
        raise ValueError('Candidate build target has unexpected fields')
    for key in ('prefix', 'host'):
        fields[key] = Path(fields[key]) if fields[key] is not None else None
    target = Target(**fields)
    compute_artifact.build(source, wheel, payload['commit'])
    stamp(wheel, payload['commit'], Path(payload['checkout']))
    chosen = prepare(wheel, payload['commit'], timeout=payload['timeout'], target=target)
    return {'runtime': {**asdict(chosen), 'prefix': str(chosen.prefix)},
            'wheel_sha256': hashlib.sha256(wheel.read_bytes()).hexdigest(),
            'companion_sha256': compute_artifact.from_wheel(wheel)['sha256']}


def prepare(wheel: Path, commit: str, *, timeout: float, target: Target | None = None) -> runtime.Runtime:
    """Build and verify a separate owned Python prefix for a stamped wheel; the target's creation record is written into it first."""
    target = target or Target()
    if wheel_commit(wheel) != commit or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("runtime wheel must match its full source revision")
    with zipfile.ZipFile(wheel) as archive:
        records = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        if len(records) != 1:
            raise ValueError("runtime wheel must contain one distribution metadata record")
        metadata = BytesParser().parsebytes(archive.read(records[0]))
        if metadata["Name"] != "poolhouse":
            raise ValueError("runtime wheel must provide poolhouse")
        version = metadata["Version"]
    if not version:
        raise ValueError("runtime wheel has no version")
    root = runtime.directory()
    runtime.plain(root)
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime.protect(root.parent)
    root.mkdir(mode=0o700, exist_ok=True)
    runtime.protect(root)
    runtime._owned(root)
    with only_one(root / "install.lock"):
        family = root / commit
        if family.is_symlink():
            raise OSError("runtime revision directory cannot be a symbolic link")
        family.mkdir(mode=0o700, exist_ok=True)
        runtime.protect(family)
        runtime._owned(family)
        if target.prefix is not None and target.prefix.parent != family:
            raise ValueError("a runtime prefix belongs in its own revision directory")
        chosen = runtime.Runtime(target.prefix or family / uuid.uuid4().hex, commit, version, runtime.identity())
        chosen.prefix.mkdir(mode=0o700)
        runtime.protect(chosen.prefix)
        if target.creator is not None:
            write_json(chosen.prefix / "created.json", target.creator)
        done = False
        try:
            # without pip: ensurepip writes a fresh copy into every tree, where uv links the cached one
            _run([str(target.host or sys.executable), "-m", "venv", "--without-pip", str(chosen.prefix)], timeout)
            cached = cache_wheel(wheel, commit, prefix=chosen.prefix)
            spec = f"poolhouse[{extras()}] @ {cached.as_uri()}"
            _install(chosen.python, spec, timeout)
            runtime.verify(chosen)
            done = True
        finally:
            if not done:
                shutil.rmtree(chosen.prefix, ignore_errors=True)
        return chosen


def _install(python: Path, spec: str, timeout: float) -> None:
    """Install the spec with uv's shared cache (cloned files, no bytecode written) when it can; otherwise with pip."""
    done = uvinstall.install(python, [spec, "pip"], timeout=timeout, environment=runtime.installer_environment())
    if done is None:
        _run([str(python), "-m", "ensurepip"], timeout)
        _run([str(python), "-m", "pip", "install", spec], timeout)
    elif done.returncode:
        raise ValueError(f"{done.stdout}{done.stderr}".strip() or f"uv exited {done.returncode}")


def _run(argv: list[str], timeout: float, *, input: str | None = None) -> str:
    done = (packages.run(argv[0], argv[3:], timeout=timeout, env=runtime.installer_environment()) if argv[1:3] == ["-m", "pip"]
            else subprocess.run(argv, input=input, capture_output=True, text=True, timeout=timeout, env=(runtime_git.environment(runtime.installer_environment()) if argv[0] == "git"
                                                                                       else worktreerules._git_environment(runtime.installer_environment()))))
    output = f"{done.stdout}{done.stderr}".strip()
    if done.returncode:
        raise ValueError(output or f"{argv[0]} exited {done.returncode}")
    return output
