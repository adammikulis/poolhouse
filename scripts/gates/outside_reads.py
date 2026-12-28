"""What reaches outside the repository: a person's own path written down, a climb above the checkout, and an environment
variable nothing declares."""

from __future__ import annotations

import re
from pathlib import Path

from . import Finding
from ._perfile import each
from ._util import EVERYTHING, _held, read, rel

NAME = "outside-reads"
OWNER = "poolhouse.home"
INCREMENTAL = True
HARD = True
DECLARED = "scripts/gates/environment.txt"
"""``NAME what it is`` lines: the variables read from the environment that `SWITCHES` does not list. A name ending in ``*``
declares every variable that starts with what is before it."""
SWITCHES = "docs/switches.md"
CODE = ("src/", "scripts/", "packaging/", "app/", "tests/")
SOURCES = (".py", ".rs", ".js", ".mjs", ".ts")
PLACEHOLDERS = frozenset({"a", "ann", "me", "u", "p", "x", "someone", "person", "exampleuser", "invented", "syntheticperson",
                          "wrenfield", "test", "tester", "poolcheck", "user", "guest", "shared", "public", "private",
                          "linuxbrew"})
"""Account names that are nobody's: a home folder written with one of these is invented data."""
HOME_PATH = re.compile(r"(?:(?<![\w.~$}-])(?:/Users|/home)/|(?i:\b[A-Z]:(?:\\{1,4}|/)Users(?:\\{1,4}|/)))"
                       r"([A-Za-z0-9_][A-Za-z0-9_.-]*)")
ENV_READ = re.compile(
    r"""(?:(?:\b(?:os\.environ|environ|env|environment)(?:\.get\(|\.pop\(|\[)|\bgetenv\()\s*|\benv::var(?:_os)?\(\s*)"""
    r"""["']([A-Z][A-Z0-9_]+)["'](\]\s*=(?!=))?|\bprocess\.env\.([A-Z][A-Z0-9_]+)\b()""")
ENV_SET = re.compile(r"""setenv\(\s*["']([A-Z][A-Z0-9_]+)["']|["']([A-Z][A-Z0-9_]+)["']\s*(?::|\]\s*=(?!=))"""
                     r"""|(?<![\w$])([A-Z][A-Z0-9_]+)=(?!=)""")
CLIMB = re.compile(r"""(?<![.\w])__file__\)(?:\.resolve\(\))?(?:\.parents\[(\d+)\]|((?:\.parent\b)+))""")
"""A climb from the file's own ``__file__``; one from another module's is that module's business."""


def describe() -> str:
    return (f"A person's own home folder written down, a path above the checkout, or an environment variable that neither "
            f"{SWITCHES} nor {DECLARED} declares: nothing here relies on another project on the computer.")


def notes(root: Path) -> list[str]:
    return ["outside-reads reads names written where the environment is read: a variable read through a constant or a loop, "
            "one a shell script expands and a folder named under `~` are not counted"]


def _climbs(found: re.Match, depth: int) -> bool:
    """Whether a path written from ``__file__`` ends above a checkout the file is ``depth`` parts into."""
    return int(found[1]) >= depth if found[1] is not None else found[2].count(".parent") > depth


def facts(path: Path, where: str) -> dict[str, list]:
    """What one file holds: ``found`` sites as ``[line, detail]``, the variables it ``reads`` as ``[line, name]``, and the
    names it ``sets``."""
    text = read(path)
    out: dict[str, list] = {"found": [], "reads": [], "sets": []}
    code = where.startswith(CODE) and where.endswith(SOURCES)

    def line(at: int) -> int:
        return text.count("\n", 0, at) + 1

    for found in HOME_PATH.finditer(text):
        if found[1].rstrip(".").lower() not in PLACEHOLDERS:
            out["found"].append([line(found.start()), f"a person's own folder: {found[0]}"])
    if not code:
        return out
    if where.endswith(".py"):
        for found in CLIMB.finditer(text):
            if _climbs(found, len(where.split("/"))):
                out["found"].append([line(found.start()), f"a path above the checkout: {found[0]}"])
    for found in ENV_READ.finditer(text):
        if not found[2]:
            out["reads"].append([line(found.start()), found[1] or found[3]])
    out["sets"] = sorted({name for found in ENV_SET.finditer(text) for name in found.groups() if name})
    return out


def declared(root: Path) -> tuple[dict[str, int], set[str]]:
    """The names `DECLARED` lists, each with its line, and every name `SWITCHES` mentions."""
    listed = {row.split()[0]: number for number, row in enumerate(read(root / DECLARED).splitlines(), 1)
              if row.strip() and not row.startswith("#")}
    return listed, set(re.findall(r"\b[A-Z][A-Z0-9_]+\b", read(root / SWITCHES)))


def _matching(name: str, listed: dict[str, int]) -> str:
    """The line of `DECLARED` that declares ``name``, or empty."""
    if name in listed:
        return name
    return next((entry for entry in listed if entry.endswith("*") and name.startswith(entry[:-1])), "")


def find(root: Path) -> list[Finding]:
    paths = _held(root, (EVERYTHING,))
    held = dict(zip((rel(path, root) for path in paths),
                    each(root, paths, lambda path: facts(path, rel(path, root)), owner=facts), strict=True))
    listed, switches = declared(root)
    made = {name for one in held.values() for name in one["sets"]}
    used: set[str] = set()
    out = [Finding(where, line, detail) for where, one in held.items() for line, detail in one["found"]]
    for where, one in held.items():
        for line, name in one["reads"]:
            entry = _matching(name, listed)
            used.add(entry)
            if not (entry or name in switches or (where.startswith("tests/") and name in made)):
                out.append(Finding(where, line, f"reads {name}, which neither {SWITCHES} nor {DECLARED} declares"))
    out += [Finding(DECLARED, number, f"declares {name}, which nothing reads: delete the line")
            for name, number in listed.items() if name not in used]
    return sorted(out, key=lambda f: (f.path, f.line, f.detail))
