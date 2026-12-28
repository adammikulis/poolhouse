"""Explicitly install this repository's Git hooks without changing another repository."""

import argparse
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

HOOKS = ("pre-commit", "commit-msg", "pre-push", "post-merge", "post-commit")
MARKER = "# poolhouse managed hook"
SCOPE = "poolhouse.hooks.repository"
REPOSITORY_HOOKS = ('"$(git rev-parse --show-toplevel)/scripts/hooks/{name}"',
                    '"$(dirname "$(git rev-parse --path-format=absolute --git-common-dir)")/scripts/hooks/{name}"')
"""How a hand-written wrapper names a hook of the checkout git is running in."""


def _git(root: Path, *args: str, configured: bool = False) -> str:
    # GIT_CONFIG_NOSYSTEM is kept: a fenced run sets it because it cannot read the system file, and git ends in a refusal where it is dropped
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_") or key == "GIT_CONFIG_NOSYSTEM"}
    if not configured:
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull)
    return subprocess.check_output(["git", "-c", "core.fsmonitor=false", "-C", str(root), *args],
                                   env=environment, text=True, stderr=subprocess.DEVNULL).strip()


def _scope() -> tuple[Path, Path, Path]:
    source = Path(__file__).resolve().parent.parent
    common = Path(_git(source, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    current = Path(_git(Path.cwd(), "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
    if current != common or Path(_git(source, "rev-parse", "--show-toplevel")).resolve() != source:
        raise ValueError("run this repository's installer from its own checkout")
    hooks = Path(_git(source, "rev-parse", "--path-format=absolute", "--git-path", "hooks", configured=True)).resolve()
    if hooks != common / "hooks":
        raise ValueError("the configured hooks directory is custom; leaving it unchanged")
    primary = Path(_git(source, "worktree", "list", "--porcelain").splitlines()[0].removeprefix("worktree ")).resolve()
    return source, primary, common


def _quoted(word: str) -> str:
    """The one value ``word`` spells as `shlex.quote` writes it, so that no shell reads anything into it; else ''."""
    try:
        words = shlex.split(word)
    except ValueError:
        return ""
    return words[0] if len(words) == 1 and shlex.quote(words[0]) == word else ""


def _setting(line: str) -> bool:
    """Whether ``line`` only exports a value: no command runs in it."""
    found = re.fullmatch(r"export [A-Za-z_][A-Za-z0-9_]*=(.+)", line)
    if not found:
        return False
    value = found[1]
    return bool(_quoted(value)) or (bool(re.fullmatch(r'"[^"\\`]*"', value)) and "$(" not in value)


def _runs(line: str, name: str, sources: set[Path]) -> bool:
    """Whether ``line`` hands the hook over to this repository's own ``name``."""
    if line in {f'exec {form.format(name=name)} "$@"' for form in REPOSITORY_HOOKS}:
        return True
    found = re.fullmatch(r'exec sh (.+) "\$@"', line)
    path = Path(_quoted(found[1])) if found else Path()
    return path.is_absolute() and path.resolve() in sources


def _ours(hook: Path, name: str, sources: set[Path]) -> bool:
    """Whether the hook does nothing but run this repository's ``name``: a link to it, or a shell script of comments and
    exports that ends by executing it. The text is compared and never run."""
    try:
        if hook.is_symlink():
            return (hook.parent / hook.readlink()).resolve() in sources
        if not hook.is_file() or hook.stat().st_nlink != 1 or hook.stat().st_size > 16384:
            return False
        first, *rest = hook.read_text(encoding="utf-8").split("\n")
        body = [line for line in rest if line and not line.startswith("#")]
        return (first == "#!/bin/sh" and bool(body) and _runs(body[-1], name, sources)
                and all(_setting(line) for line in body[:-1]))
    except (OSError, ValueError, RuntimeError):
        return False


def install() -> None:
    try:
        source, primary, common = _scope()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) else "run this repository's installer from its own checkout"
        raise SystemExit(f"install-hooks: {detail}") from None
    finder = Path(__file__).resolve().parent / "hooks"
    if (finder / "find_python.py").is_file():   # as the hooks do: the preflight and the installed hooks take a Python that can run them
        sys.path.insert(0, str(finder))
        import find_python

        find_python.rerun(("presidio_analyzer",))
    import envcheck

    status, text = envcheck.report(["commit"])
    if status:
        print(text, file=sys.stderr)
        raise SystemExit(status)
    destination = common / "hooks"
    destination.mkdir(parents=True, exist_ok=True)
    for name in HOOKS:
        hook = destination / name
        target = primary / "scripts" / "hooks" / name
        owned_sources = {target.resolve(), (source / "scripts" / "hooks" / name).resolve()}
        if os.path.lexists(hook) and not _ours(hook, name, owned_sources):
            print(f"install-hooks: {name} exists and is not ours; leaving it alone", file=sys.stderr)
            continue
        if hook.is_symlink():
            hook.unlink()
        hook.write_text("#!/bin/sh\n" + MARKER + "\n"
                        + f"export PYTHON={shlex.quote(Path(sys.executable).as_posix())}\n"
                        + f"exec sh {shlex.quote(target.as_posix())} \"$@\"\n", encoding="utf-8", newline="\n")
        hook.chmod(hook.stat().st_mode | 0o111)
        print(f"install-hooks: {name} -> scripts/hooks/{name}")
    _git(source, "config", "--local", SCOPE, str(common))


if __name__ == "__main__":
    argparse.ArgumentParser(description=f"Install this repository's Git hooks ({', '.join(HOOKS)}) into its own hooks folder. "
                                        "A hook that does anything besides running this repository's script is left alone.").parse_args()
    install()
