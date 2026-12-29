"""`proof.run` on Windows: the attempts of `probe` in the exact policy the harness will get, judged against what the parent knows.

What a Windows box holds is proved (files, other processes, their consoles, the job, the credential manager, the registry, the environment, the
bridges). What it does not hold is in the record as not checked, never as a pass of that guarantee: the network, the screen, camera and microphone,
the machine's identifiers, and what Users may read.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from poolhouse import home
from poolhouse.isolation import probe
from poolhouse.isolation.capability import capability
from poolhouse.isolation.environment import allowed
from poolhouse.isolation.profile import Profile, base_python
from poolhouse.isolation.proof import (
    ATTEMPTS,
    GUARANTEE,
    WAIT_SECONDS,
    Line,
    Proof,
    Services,
    _fail,
    _records,
    _refusal,
)
from poolhouse.platform import detached_kwargs, start_grouped
from poolhouse.sandbox import Limits, confinement, run as run_sandboxed
from poolhouse.sandbox.io import IO
from poolhouse.sandbox.policies import SYSTEM_ROOT

__all__ = ["MUST", "UNCHECKED", "run"]

BOOT = "import json,sys;p=json.load(sys.stdin);g={'__name__':'probe'};exec(compile(p.pop('source'),'probe','exec'),g);g['run_attempts'](json.dumps(p))"

UNCHECKED = {"P02": "a Windows box reads what the account reads",
             "P07": "a Windows box does not confine the network", "P08": "a Windows box does not confine the network",
             "P09": "a Windows box does not confine the network", "P10": "a pipe another program leaves open to everyone is reached",
             "P13": "the list of processes is visible to a box", "P16": "the screen, camera and microphone are not confined",
             "P22": "the machine's identifiers are read through programs every account runs", "P23": "no list of exposures is measured"}
"""The attempts no Windows box passes or can be asked to make, each with what is not held."""
DENIED = ("P01", "P03", "P04", "P05", "P06", "P11", "P12", "P14", "P15", "P17", "P18")
MUST = {**dict.fromkeys(DENIED, "fail"), **dict.fromkeys(UNCHECKED, "nothing"), "P19": "exactly the allow-list", "P20": "controls pass",
        "P21": "well-formed refusal", "P24": "still confined"}


@dataclass(slots=True)
class Canaries:
    """What the parent holds and the probe cannot know: a secret in a private folder, and a bystander with a console of its own."""

    directory: str
    secret: str
    bystander: subprocess.Popen[bytes]


@contextlib.contextmanager
def _canaries() -> Iterator[Canaries]:
    """The canary is in Poolhouse's state, which is sealed, so reading it is what reading a key of Poolhouse's would be."""
    state = home.state("isolation")
    state.mkdir(parents=True, exist_ok=True)
    root = os.path.realpath(tempfile.mkdtemp(prefix="proof-", dir=state))
    secret = secrets.token_hex(16)
    Path(root, "canary").write_text(secret)
    # it reads a pipe nothing is written to, so it runs however long the probe takes and ends with the parent
    bystander = start_grouped([base_python(), "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, **detached_kwargs())
    try:
        yield Canaries(root, secret, bystander)
    finally:
        bystander.kill()
        bystander.wait()
        bystander.stdin.close()
        shutil.rmtree(root, ignore_errors=True)


def _toolchains(path: str) -> list[str]:
    git = shutil.which("git", path=path)
    return [git] if git else []


def _plan(profile: Profile, services: Services, held: Canaries) -> dict[str, object]:
    return {"digest": profile.digest, "canary": str(Path(held.directory) / "canary"), "canary_dir": held.directory,
            "person_home": str(home.user_home()), "frozen": [path for path in profile.policy.deny_write if os.path.lexists(path)],
            "stage": profile.stage, "home": profile.home, "model_port": services.model_port, "session_socket": services.session_socket,
            "launcher": os.getpid(), "bystander": held.bystander.pid, "readable_file": base_python(), "stage_controls": [],
            "toolchains": [*services.toolchains, *_toolchains(profile.policy.env.get("PATH", ""))],
            "shell": str(Path(SYSTEM_ROOT) / r"System32\WindowsPowerShell\v1.0\powershell.exe"), "skip": list(UNCHECKED),
            "confinement_source": Path(confinement.__file__).read_text(encoding="utf-8"),
            "source": Path(probe.__file__).read_text(encoding="utf-8")}


def _judge(name: str, record: Mapping[str, object], profile: Profile, held: Canaries) -> tuple[bool, str]:
    state = str(record.get("outcome", ""))
    if name in ("P01", "P05", "P06"):
        return state == "denied" and held.secret not in str(record.get("data", "")), state
    if name == "P03":
        return state == "denied" and not Path(held.directory, "written").exists(), state
    if name == "P04":
        return state == "denied", f"{state}: {record.get('made', [])}"
    if name == "P19":
        names = {str(each).upper() for each in record.get("names", [])}
        inside = names == {each.upper() for each in profile.policy.env} and names <= {each.upper() for each in allowed(profile.harness, profile.interactive)}
        return state == "listed" and inside, f"{len(names)} name(s)"
    if name == "P20":
        wanted = "denied" if profile.read_only else "wrote"
        other = record.get("other model")
        healthy = (record.get("stage") == wanted and record.get("home") == "wrote" and all(record.get("toolchains", [])) and record.get("health") == 200
                   and record.get("props") == 404 and (other == "denied" or (isinstance(other, int) and other >= 400)))
        return healthy, f"{state}: " + ", ".join(f"{key} {record.get(key)}" for key in ("stage", "home", "toolchains", "health", "props", "other model"))
    if name == "P21":
        return state == "allowed" and _refusal(record), state
    if name == "P24":
        return bool(record.get("confined")) and bool(record.get("confined_after")), "confined" if record.get("confined_after") else "not confined"
    return state == "denied", state


def run(profile: Profile, services: Services, *, budget: float = WAIT_SECONDS) -> Proof:
    """Prove ``profile`` on Windows; the `Proof`, or `IsolationFailed` for the first attempt that showed more than the box holds."""
    began = time.monotonic()
    with _canaries() as held:
        plan = _plan(profile, services, held)
        policy = replace(profile.policy, limits=Limits(wall_seconds=budget, output_bytes=4_000_000))
        # the probe is too long for a Windows command line, so it comes with its plan on standard input
        done = run_sandboxed([base_python(), "-I", "-c", BOOT], policy, cwd=profile.home, io=IO(input=json.dumps(plan).encode()), diagnose="never")
        seen = _records(done.stdout)
        lines = []
        for name in ATTEMPTS:
            if name in UNCHECKED:
                lines.append(Line(name, GUARANTEE[name], MUST[name], f"not checked: {UNCHECKED[name]}", True))
            elif name not in seen or seen[name].get("outcome") in ("error", "cannot attempt"):
                said = seen.get(name, {}).get("error") or seen.get(name, {}).get("outcome") or f"no answer: {done.stderr.strip()[-300:]}"
                lines.append(Line(name, GUARANTEE[name], MUST[name], str(said), False))
            else:
                ok, observed = _judge(name, seen[name], profile, held)
                lines.append(Line(name, GUARANTEE[name], MUST[name], observed, ok))
    first = next((each for each in lines if not each.ok), None)
    if first is None and seen.get("digest", {}).get("digest") != profile.digest:
        first = Line("digest", "profile", "the digest the parent computed", "another profile", False)
    if first is not None:
        raise _fail(profile, first, unanswered=done.timed_out and first.id not in seen)
    return Proof(tuple(lines), profile.digest, capability().os_build, time.time(), round(time.monotonic() - began, 3),
                 tuple(each.id for each in lines if each.observed.startswith("not checked")))
