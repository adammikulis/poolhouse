"""What this machine can do, and what it does without being asked.

`look()` is the machine facts serving depends on: the memory a model may use, the llama
binary and what it reads, the extras that are installed, the commands on PATH, speech.
Each is a `Finding`. `BEHAVIOURS` is what the stack does on its own.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from poolhouse import home, keystore, node_signing, provision, runtime, runtime_identity
from poolhouse.checks import Finding, checkout, show, tilde
from poolhouse.fleet.onboard.lan import can_bind
from poolhouse.installed import standard
from poolhouse.log import say
from poolhouse.platform import is_windows
from poolhouse.units import human_bytes

__all__ = ["BEHAVIOURS", "SPEECH_PROTOCOLS", "Behaviour", "explain", "look", "main"]


@dataclass(frozen=True)
class Behaviour:
    """Something the stack does on its own, said out loud."""

    name: str
    does: str
    setting: str = ""       # how to change it
    why: str = ""


BEHAVIOURS = (
    Behaviour(
        name="a model that is not here",
        does="downloads, the first time it is asked for. An `hf:owner/repo/file.gguf` "
             "reference is fetched by llama.cpp on the spot -- tens of gigabytes, over the "
             "network, with no prompt",
        setting="poolhouse-models files <repo>  first: it says what is already on this "
                "machine, and what each build would cost",
        why="a mistyped name is a download, not an error"),
    Behaviour(
        name="a vision projector",
        does="comes down with the model when it is asked for by `hf:` reference, and "
             "`--mmproj auto` picks the most precise one shipped beside the weights",
        setting="--mmproj PATH, or leave it out to serve as a text model",
        why="without one a multimodal model ignores an image in silence -- nothing errors, "
            "and the answer is confidently about nothing"),
    Behaviour(
        name="a port that is taken",
        does="another is chosen. A lease refused because something else is on that port "
             "moves to a free one rather than failing",
        setting="poolhouse-serve status --port N  to see what actually ended up where",
        why="it is why a server you started can be somewhere you did not expect"),
    Behaviour(
        name="every layer on the GPU",
        does="`-ngl 99` unless told otherwise, so a model that does not fit fails to load "
             "rather than quietly running on the CPU at a tenth of the speed",
        setting="ServerSpec(n_gpu_layers=N), or --on-cpu PATTERN=BUFFER for part of it",
        why="a partial offload is slower than either extreme and looks like neither"),
    Behaviour(
        name="repeated questions",
        does="are answered from a cache, when a graph, model, prompt and tools are all "
             "unchanged. The model is not called at all",
        setting="graph.cache.forget(store), or do not pass a store",
        why="it is why an answer sometimes returns in no time, which reads as a fault"),
    Behaviour(
        name="sampling",
        does="greedy, whatever the model's card recommends. A card is general advice from "
             "a publisher who does not know the task",
        setting="the bench in a source checkout (python -m poolhouse.bench --card) tests the card's own settings against yours",
        why="gemma-4 asks for temperature 1.0; on tool-calling that measured 15 points "
            "worse, and made every run unrepeatable"),
    Behaviour(
        name="guessing ahead",
        does="off unless asked for. `--draft auto` finds the head a repository ships; "
             "`--spec ngram-*` needs no second model at all",
        setting="--spec TYPE, --draft auto, --draft-ngl N",
        why="a draft left on the CPU is slower than the model it guesses for"),
)


def look() -> list[Finding]:
    """Everything worth knowing before serving anything, without changing a thing."""
    from poolhouse.hub import room, total_memory

    out: list[Finding] = []

    total = total_memory()
    limit = room()
    if total and limit:
        share = limit / total
        out.append(Finding(
            name="memory a model may use",
            good=True,
            said=f"{human_bytes(limit)} of {human_bytes(total)} installed ({share:.0%})",
            note="every fit and every lease is sized by this limit; Poolhouse reads it and never changes it",
            root=False))

    from poolhouse.serve.binary import BinaryNotFound, find_binary

    try:
        binary = str(find_binary("llama-server") or "")
    except BinaryNotFound as exc:
        said, _, how = str(exc).partition("\n")
        out.append(Finding(name="llama-server", good=False, said=said, note=how))
        binary = ""
    if binary:
        arches = _arches(binary)
        out.append(Finding(
            name="llama-server", good=True,
            said=f"{binary}  ({_build_label(binary)})",
            note=("reads " + ", ".join(sorted(arches)[:6]) + (" ..." if len(arches) > 6 else ""))
            if arches else "could not read which architectures it supports"))
        for wanted in ("qwen4exp",) if arches else ():
            out.append(Finding(
                name=f"architecture {wanted}", good=wanted in arches,
                said="supported" if wanted in arches else "not in this build",
                fix=[] if wanted in arches else ["poolhouse-serve", "build"],
                note="" if wanted in arches else
                     "a release lags master by an architecture or two; poolhouse-serve "
                     "build gets one from llama.cpp's own master, or serve with --binary "
                     "/path/to/a/master/build -- without either the server exits saying "
                     "only 'unknown model architecture'"))
        lacking = _lacking_flags(binary)
        if lacking:
            # Silent when the build answers every flag; an unknown build (no help text)
            # is given no opinion. A flag it lacks fails at the far end of the load.
            out.append(Finding(
                name="flags this build lacks", good=False,
                said=", ".join(flag for flag, _ in lacking),
                fix=["poolhouse-serve", "build"],
                note="; ".join(f"no {flag}" + (f", it has {near}" if near else "")
                               for flag, near in lacking)
                     + ". llama.cpp renames flags between releases, and a flag the build "
                       "does not have exits at the end of the load saying only 'invalid "
                       "argument'. poolhouse-serve up refuses before loading; "
                       "poolhouse-serve build gets the current master, or serve with "
                       "--binary /path/to/another/build"))

    try:
        from poolhouse.fleet.models import caches, sized
        from poolhouse.hub import on_disk

        mine = on_disk()
        where = ", ".join(f"{tilde(path)} {sized(total)}"
                          for path, files, total in caches(home.home())
                          if files)
        hf_home = os.environ.get("HF_HOME", "")
        out.append(Finding(name="models on this machine", good=bool(mine),
                           said=f"{len(mine)} file(s)" + (f": {where}" if where else ""),
                           note=(f"HF_HOME={hf_home} names the Hub cache" if hf_home else "")
                           if mine else "nothing found; poolhouse-models find <words>"))
        gguf = [name for name in mine if name.lower().endswith(".gguf")]
        out.append(Finding(
            name="a GGUF on disk", good=bool(gguf),
            said=f"{len(gguf)} file(s)" if gguf else "none",
            fix=[] if gguf else ["poolhouse-models", "fetch", "hf:owner/repo/file.gguf"],
            note="" if gguf else "llama-server serves GGUF only; a safetensors checkpoint "
                                 "on disk is not enough to load"))
    except OSError as exc:
        out.append(Finding(name="models on this machine", good=False,
                           said=f"could not read the model roots: {exc}"))

    refused = provision.refusal()
    out.extend(Finding(name=one.name, good=here or not refused,
                       said=f"{one.module} is here" if here else "installed the first time it is needed" if not refused
                       else "not installed",
                       note="" if here else f"{one.does}; it cannot be installed here: {refused}" if refused else one.does)
               for one, here in standard())
    out.extend(_speech_findings())
    out.append(_commands_finding())
    out.extend(_fleet_findings())
    out.extend(signature_findings())
    out.append(_store_finding())

    if is_windows():
        out.append(_firewall_finding())
    return out


SPEECH_PROTOCOLS = (
    ("speech recognition", "asr", "faster-whisper is installed the first time something is transcribed"),
    ("speech synthesis", "tts", ""),
    ("voice activity", "vad", ""),
)
"""Each protocol's label, its registry and, for one Poolhouse installs at first use, what it says while none is here."""


def _speech_findings() -> list[Finding]:
    """One finding per speech protocol: which engines probe here, which `auto` picks, and
    what is installed at first use where none does."""
    from poolhouse.speech.service import providers

    found = providers()
    out: list[Finding] = []
    refused = provision.refusal()
    for label, kind, later in SPEECH_PROTOCOLS:
        table = found.get(kind, {"auto": None, "providers": []})
        working = [one for one in table["providers"] if one["available"]]
        missing = [one for one in table["providers"] if not one["available"]]
        at_need = bool(later) and not refused
        details = "; ".join(f"{one['name']}: {one['detail']}" for one in missing)
        out.append(Finding(
            name=label,
            good=bool(working) or at_need,
            said=(", ".join(f"{one['name']}" + (f" ({one['model']})" if one["model"] else "")
                            for one in working) if working
                  else later if at_need else "nothing on this machine"),
            note=(f"poolhouse-speech uses {table['auto']} unless told otherwise" + ("; " + details if missing else "")
                  if working
                  else details + (f"; none can be installed here: {refused}" if later and refused else ""))))
    return out


def _fleet_findings(*, port: int | None = None) -> list[Finding]:
    """Whether this machine is in a pool its node answers for, its daemon answers, the pool lists it
    among the devices ``poolhouse-pool plan`` would place work on, and its port is free or held by
    that same daemon.

    Stops naming fleet findings at the first thing that is wrong: a daemon cannot answer
    before a pool is joined, and the pool cannot list a daemon that is not running.
    """
    from poolhouse.fleet import roster
    from poolhouse.fleet.launch import already_running
    from poolhouse.fleet.onboard.lan import DEFAULT_HTTP_PORT

    port = DEFAULT_HTTP_PORT if port is None else port
    out: list[Finding] = []
    me = already_running(port)
    try:
        rows = roster.members(port=port)
    except PermissionError as exc:
        rows = None
        out.append(Finding(name="fleet: joined", good=False, said=str(exc),
                           fix=["poolhouse-pool", "status"],
                           note="the pool is the Rust node's: join one with 'poolhouse-pool join --host HOST CODE' "
                                "(the code comes from 'poolhouse-pool add-device' on a member) or found one with "
                                "'poolhouse-pool found NAME'"))
    if rows is not None:
        out.append(Finding(name="fleet: joined", good=True, said="the node lists this pool's compute services"))
        if me is None:
            out.append(Finding(name="fleet: daemon", good=False,
                               said=f"does not answer on {port}", fix=["poolhouse"]))
        else:
            out.append(Finding(name="fleet: daemon", good=True,
                               said=f"'{me.get('name', '?')}' answers on {port}"))
            if runtime_identity.applies():
                out.append(identity_finding(me))
            seen = any(row.get("is_self") for row in rows)
            out.append(Finding(
                name="fleet: seen", good=seen,
                said=f"listed with {len(rows)} device(s) that answer" if seen else
                     f"{len(rows)} device(s) answer, none itself",
                fix=[] if seen else ["poolhouse-pool", "members"]))
    out.append(_ports_finding(port, me))
    return out


def identity_finding(me: dict) -> Finding:
    """macOS names a program in its firewall list and its prompts by its executable: the daemon must run as Poolhouse's, not as Python."""
    process = me.get("process") if isinstance(me.get("process"), dict) else {}
    ours = process.get("bundle_id") == runtime_identity.BUNDLE_ID
    return Finding(
        name="fleet: daemon runs as", good=ours,
        said=f"Poolhouse ({process.get('executable')})" if ours else f"{process.get('executable') or 'an unknown program'}",
        fix=[] if ours else ["poolhouse", "runtime", "ensure"],
        note="" if ours else "macOS asks about this program by that name, and the answer belongs to every program that uses it; "
                             "an update makes the daemon run as Poolhouse")


def signature_findings() -> list[Finding]:
    """How the installed Poolhouse on a Mac is signed and the command that changes it, which is shown and never run; nothing
    anywhere else. Both signatures are good ones: the certificate is the user's choice."""
    if not runtime_identity.applies():
        return []
    if node_signing.usable_certificate():
        app = runtime_identity.bundle_path()
        if app.exists() and not runtime_identity.stable_requirement(runtime_identity.requirement_of(app)):
            said, note = f"local, although {node_signing.CERT_NAME!r} is in your keychain", f"`{node_signing.ENABLE}` signs Poolhouse with it again"
        else:
            said = f"the {node_signing.CERT_NAME!r} certificate"
            note = f"`{node_signing.REMOVE}` deletes the certificate and its key and signs Poolhouse locally"
    elif node_signing.holds_leftovers():
        said = f"local; {node_signing.CERT_NAME!r} is in your keychain and cannot be used"
        note = f"`{node_signing.REMOVE}` deletes it, and `{node_signing.ENABLE}` then adds one that can be used"
    else:
        said = "local (no certificate)"
        note = ("macOS may ask again for network permission after an update. The app asks whether to keep the permission (Settings, "
                f"Compute & device), and `{node_signing.ENABLE}` adds a certificate to your keychain; it says what it adds before "
                "macOS asks for your password")
    found = [Finding(name="macOS signature", good=True, said=said, note=note)]
    selected = runtime.selection_prefix()
    if selected is not None and (kept := runtime_identity.kept_note(selected)):
        signed = runtime_identity.stable_requirement(runtime_identity.requirement_of(runtime_identity.bundle_path()))
        found.append(Finding(name="macOS executable", good=False, said=kept,
                             fix=node_signing.ENABLE.split() if signed else ["poolhouse", "runtime", "ensure"]))
    if lost := runtime_identity.unreadable_note():
        found.append(Finding(name="macOS encryption key", good=False, said=lost, fix=keystore.UNLOCK_COMMAND.split()))
    return found


def _store_finding(path: Path | None = None) -> Finding:
    """Whether the default store (bench's own runs.ladybug) opens read-only."""
    from poolhouse.graph.cypher import CypherStore, GraphStoreUnavailable

    path = (home.state("bench") / "runs.ladybug") if path is None else path
    if not path.exists():
        return Finding(name="store", good=True, said=f"no store yet at {tilde(path)}")
    try:
        with CypherStore(path, read_only=True):
            pass
    except GraphStoreUnavailable as exc:
        return Finding(name="store", good=False, said=str(exc),
                       note="the graph store library is installed the first time a store is opened")
    except (RuntimeError, OSError) as exc:
        return Finding(name="store", good=False, said=f"{tilde(path)} did not open: {exc}",
                       fix=["poolhouse-store", "check", str(path)])
    return Finding(name="store", good=True, said=f"{tilde(path)} opens")


def _ports_finding(http_port: int, daemon: dict[str, object] | None) -> Finding:
    """Whether ``http_port`` is free, or held by ``daemon`` -- this machine's own ``/health``
    answer, or None when nothing there is ours."""
    if daemon is not None:
        return Finding(name="ports", good=True, said=f"{http_port} held by this machine's own daemon")
    stuck = not can_bind(http_port)
    return Finding(
        name="ports", good=not stuck,
        said="free" if not stuck else f"held by something else: {http_port}",
        fix=[] if not stuck else ["lsof", "-nP", f"-iTCP:{http_port}"],
        note="" if not stuck else "poolhouse needs it free to start the daemon")


def _scripts() -> list[str]:
    """Every command the package installs: the installed metadata's entry points, and the
    `[project.scripts]` of the checkout's pyproject, together."""
    names: set[str] = set()
    with contextlib.suppress(PackageNotFoundError):
        names |= {one.name for one in distribution("poolhouse").entry_points
                  if one.group == "console_scripts"}
    where = checkout()
    if where is not None:
        with contextlib.suppress(OSError, tomllib.TOMLDecodeError):
            table = tomllib.loads((where / "pyproject.toml").read_text(encoding="utf-8"))
            names |= set(table.get("project", {}).get("scripts", {}))
    return sorted(names)


def _commands_finding() -> Finding:
    """Which of the package's commands are on PATH, and the line that puts the rest there."""
    wanted = _scripts()
    missing = [name for name in wanted if not shutil.which(name)]
    return Finding(
        name="commands on PATH",
        good=not missing,
        said=(f"{len(wanted)} command(s) found" if not missing
              else "not found: " + ", ".join(missing)),
        note=(", ".join(wanted) if not missing else
              "an entry point added to pyproject.toml is not a command until the package "
              "is installed again; a queue step that names one dies on 'command not found'"))


def _firewall_rule_present(name: str) -> bool:
    """Whether Windows Defender Firewall has an inbound rule by this name. ``netsh`` exits
    1 and says 'No rules match' when it does not; anything else is read as absent too,
    since a rule that cannot be confirmed is not one to rely on."""
    try:
        got = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule", f"name={name}"],
            capture_output=True, text=True, timeout=20)
    except Exception:  # noqa: BLE001
        return False
    return got.returncode == 0 and "No rules match" not in (got.stdout or "")


def _firewall_finding() -> Finding:
    """Windows only: the daemon is unreachable until the firewall lets TCP 8770 in. The fix is
    one line for an administrator's prompt -- the one `poolhouse-setup` cannot run for
    you from an ordinary one."""
    from poolhouse.fleet import windows_firewall

    present = {name: _firewall_rule_present(name) for name, _, _ in windows_firewall.rules()}
    missing = [name for name, ok in present.items() if not ok]
    return Finding(
        name="firewall",
        good=not missing,
        said=("inbound rules present: " + ", ".join(present)) if not missing
             else "no inbound rule for " + ", ".join(missing),
        fix=[] if not missing else ["cmd", "/c", windows_firewall.line()],
        root=True,
        note="" if not missing else
             "Windows blocks inbound TCP 8770 (the daemon) by default, so other machines cannot "
             "reach it. Run the line in a prompt opened as administrator")


def _lacking_flags(binary: str) -> list[tuple[str, str]]:
    """Every flag ``ServerSpec`` can emit that this build's ``--help`` does not list, with
    the nearest it has; empty when the build answers everything or printed no help at all."""
    from poolhouse.serve.backend import LlamaServerBackend, flags_of, unknown_flags
    from poolhouse.serve.emitted import emitted_flags

    try:
        return unknown_flags(emitted_flags(LlamaServerBackend(binary=binary)),
                             flags_of(binary))
    except Exception:  # noqa: BLE001
        return []


def _build_label(binary: str) -> str:
    """Which build this is, and how old -- from ``BUILD.json`` for a build
    ``poolhouse-serve build`` installed, from ``--version`` otherwise."""
    manifest = Path(binary).resolve().parent / "BUILD.json"
    if manifest.is_file():
        try:
            info = json.loads(manifest.read_text())
        except (OSError, ValueError):
            info = {}
        commit = info.get("commit", "?")
        age = _age(str(info.get("built_at", "")))
        return f"managed build {commit}" + (f", {age} old" if age else "")
    return _version(binary) or "version unknown"


def _version(binary: str) -> str:
    try:
        from poolhouse.serve.binary import child_env

        got = subprocess.run([binary, "--version"], capture_output=True, text=True,
                             timeout=10, env=child_env(binary))
    except Exception:  # noqa: BLE001
        return ""
    text = (got.stdout + got.stderr).strip()
    return text.splitlines()[0] if text else ""


def _age(built_at: str) -> str:
    if not built_at:
        return ""
    try:
        then = datetime.fromisoformat(built_at)
    except ValueError:
        return ""
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    delta = datetime.now(UTC) - then
    if delta.days >= 1:
        return f"{delta.days}d"
    if delta.seconds >= 3600:
        return f"{delta.seconds // 3600}h"
    return f"{max(1, delta.seconds // 60)}m"


def _arches(target: str | Path, *, known: set[str] | None = None) -> set[str]:
    """Which model architectures a build reads, from the names in libllama.

    ``target`` is the server binary (its sibling ``lib/`` and its own directory are
    searched, then the binary itself when it is linked statically) or a directory holding the
    dylibs directly. A prefix match alone is
    imprecise -- ``"phi4"`` names a chat template, not an architecture -- so ``known``
    (the names llama.cpp's source defines) replaces the guess when it is given.
    """
    path = Path(target)
    if path.is_dir():
        dirs: tuple[Path, ...] = (path,)
    else:
        dirs = (path.resolve().parent.parent / "lib", path.resolve().parent)
    found: set[str] = set()
    scanned = [name for where in dirs
               for name in sorted(where.glob("libllama*.dylib")) + sorted(where.glob("libllama*.so"))]
    if not scanned and path.is_file():
        scanned = [path.resolve()]
    for name in scanned:
        try:
            got = subprocess.run(["strings", "-n", "2", str(name)], capture_output=True,
                                 text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        found.update(line.strip() for line in got.stdout.splitlines())
    if known is not None:
        return found & known
    return {w for w in found if w.islower() and 4 <= len(w) <= 20
            and w.replace("-", "").isalnum() and any(
        w.startswith(f) for f in ("qwen", "gemma", "llama", "phi", "mistral",
                                  "deepseek", "granite", "olmo", "cohere", "gpt", "glm",
                                  "nemotron", "falcon", "mamba", "rwkv", "exaone"))}


def explain() -> None:
    """Print what the stack does without being asked."""
    say("\nwhat happens on its own\n")
    for one in BEHAVIOURS:
        say(f"  {one.name}")
        say(f"      {one.does}")
        if one.why:
            say(f"      why it matters: {one.why}")
        if one.setting:
            say(f"      change it: {one.setting}")
        say()


def main(argv: list[str] | None = None) -> int:
    """``poolhouse-setup`` -- what this machine can do, and its checkouts with
    ``--checkouts``. Exit 1 when any finding is not good."""
    ap = argparse.ArgumentParser(
        prog="poolhouse-setup",
        description="Check the handful of machine facts that serving depends on and "
                    "nothing announces; --checkouts adds the repositories and working "
                    "state poolhouse-doctor checks on their own.")
    ap.add_argument("--quiet", action="store_true",
                    help="skip the list of things that happen without being asked")
    ap.add_argument("--checkouts", action="store_true",
                    help="also check the repositories and the working state")
    ap.add_argument("--repo", action="append", metavar="PATH",
                    help="a checkout to look at with --checkouts; may repeat. Default: "
                         "those $POOLHOUSE_CHECKOUTS lists, separated by "
                         f"{os.pathsep!r}")
    ap.add_argument("--bench-home", metavar="PATH",
                    help="the bench's home to check with --checkouts (default: where "
                         "python -m poolhouse.bench keeps its store)")
    args = ap.parse_args(argv)
    say("poolhouse: what this machine can do\n")
    findings = look()
    if args.checkouts:
        from poolhouse.doctor import look_checkouts, repositories

        findings = findings + look_checkouts(
            repositories(args.repo) if args.repo else None,
            bench_home=Path(args.bench_home).expanduser() if args.bench_home else None)
    show(findings)
    if not args.quiet:
        explain()
    return 0 if all(f.good for f in findings) else 1


if __name__ == "__main__":
    raise SystemExit(main())
