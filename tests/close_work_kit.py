"""A project on real git for the close-out tests: a bare origin, the primary checkout on `dev` and worktrees beside it.

Nothing here reaches a board or GitHub: `gh` and `poolhouse-workspace` are canned stand-ins on PATH (plumbing only, they hold no
model and no account), and the project's test commands are stubs that record that they ran.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil

REPO = Path(__file__).resolve().parent.parent
DEV = "dev"
ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
IGNORED = ("__pycache__/\nbuild/\napp/target/\napp/android/**/build/\napp/android/.gradle/\ntests/_generated_*/\n*.key\n")
CHECK = "import os, sys\n\n\ndef main(argv=None):\n    with open(os.environ['CHECK_LOG'], 'a') as log:\n        log.write(' '.join(sys.argv) + '\\n')\n" \
        "    raise SystemExit(int(os.environ.get('CHECK_STATUS', '0')))\n\n\nif __name__ == '__main__':\n    main()\n"
"""A canned stand-in for the project's test commands: it records its arguments and ends as the test asks."""
LATER = 3600.0
OLD = 2 * 86400.0


def git(where: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(where), *args], env=ENV, text=True, capture_output=True, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def commit(where: Path, name: str, text: str = "") -> str:
    (where / name).parent.mkdir(parents=True, exist_ok=True)
    (where / name).write_text(text or name)
    git(where, "add", name)
    git(where, "commit", "-qm", f"c {name}", "--no-verify")
    return git(where, "rev-parse", "HEAD")


class Project:
    """The primary checkout ``root`` on `dev`, its bare ``origin`` and the helpers that make branches and trees."""

    def __init__(self, base: Path) -> None:
        self.base, self.root, self.origin = base, base / "main", base / "origin.git"
        self.root.mkdir(parents=True)
        git(base, "init", "-q", "--bare", "-b", DEV, str(self.origin))
        git(self.root, "init", "-q", "-b", DEV)
        (self.root / ".gitignore").write_text(IGNORED)
        for name in ("scripts/testrun.py", "scripts/hooks/affected_push.py"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(CHECK)
        git(self.root, "add", ".gitignore", "scripts/testrun.py", "scripts/hooks/affected_push.py")
        commit(self.root, "base")
        git(self.root, "remote", "add", "origin", str(self.origin))
        git(self.root, "push", "-q", "origin", DEV)
        git(self.root, "config", "--local", "poolhouse.hooks.repository", str(self.root.resolve() / ".git"))

    def tree(self, name: str, branch: str = "") -> Path:
        path = self.base / name
        git(self.root, "worktree", "add", "-q", "-b", branch or name, str(path))
        return path

    def merge(self, branch: str) -> None:
        """Land ``branch`` as a pull request does: a merge commit in development, pushed to origin."""
        git(self.root, "merge", "-q", "--no-ff", "-m", f"merge {branch}", branch)
        git(self.root, "push", "-q", "origin", DEV)

    def landed(self, name: str, branch: str = "") -> Path:
        """A worktree whose one commit is pushed and merged into development."""
        path = self.tree(name, branch)
        commit(path, f"{name}-file")
        git(path, "push", "-q", "origin", "HEAD")
        self.merge(branch or name)
        return path

    def work(self, name: str, push: bool = True) -> Path:
        """A worktree with a commit development lacks."""
        path = self.tree(name)
        commit(path, f"{name}-file")
        if push:
            git(path, "push", "-q", "origin", "HEAD")
        return path

    def branches(self) -> set[str]:
        return set(git(self.root, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def remote_branches(self) -> set[str]:
        return set(git(self.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def harness_lock(self, path: Path) -> None:
        """Lock ``path`` the way the harness locks a subagent's worktree: with the pid of a session that is alive."""
        git(self.root, "worktree", "lock", "--reason", f"claude agent {path.name} (pid {os.getpid()} start now)", str(path))


def visible(*_args: object, **_kwargs: object) -> list[str | None]:
    """The working directories that can be read, without this process and what is above it."""
    own = {os.getpid(), *(p.pid for p in psutil.Process().parents())}
    found = []
    for process in psutil.process_iter():
        try:
            if process.pid not in own:
                found.append(process.cwd())
        except (psutil.Error, OSError, SystemError):
            continue
    return found


def canned(folder: Path, name: str, body: str) -> None:
    """A stand-in program on PATH (plumbing only: it prints fixed text and records its arguments)."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(f"#!{sys.executable}\nimport json, os, sys\n{body}")
    path.chmod(0o755)


def stand_ins(folder: Path, monkeypatch, open_prs: tuple[str, ...] = (), claims: tuple[dict, ...] = (),
              ended: tuple[dict, ...] = ()) -> Path:
    """`gh` and `poolhouse-workspace` on PATH, answering with ``open_prs``, the ``ended`` pull requests and ``claims``; the log of
    the workspace calls."""
    log = folder / "workspace.log"
    rows = [{"headRefName": name, "number": 7, "url": "https://example.invalid/pr/7", "state": "OPEN"} for name in open_prs]
    canned(folder, "gh", f"rows, ended = {rows!r}, {list(ended)!r}\n"
                         "print(json.dumps(rows if 'open' in sys.argv else rows + ended))\n")
    canned(folder, "poolhouse-workspace",
           f"with open({str(log)!r}, 'a') as out:\n    out.write(' '.join(sys.argv[1:]) + '\\n')\n"
           f"if sys.argv[1] == 'claims':\n    print({json.dumps(list(claims))!r})\n")
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    return log


def orphan(cwd: Path, environment: dict[str, str] | None = None, *words: str, program: Path | None = None,
           code: str = "import time; time.sleep(120)") -> psutil.Process:
    """A sleeping process in ``cwd`` whose parent has exited, as a server a finished test run left behind; ``words`` are
    further words of its command line, ``program`` the interpreter it runs as and ``code`` what it runs instead of sleeping."""
    launch = ("import subprocess, sys; print(subprocess.Popen([sys.argv[1], '-c', *sys.argv[2:]], stdin=subprocess.DEVNULL, "
              "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True).pid)")
    done = subprocess.run([sys.executable, "-c", launch, str(program or sys.executable), code, *words], cwd=cwd, env=environment,
                          capture_output=True, text=True, check=True)
    process = psutil.Process(int(done.stdout))
    end = time.monotonic() + 10
    while process.ppid() != 1 and time.monotonic() < end:
        time.sleep(0.05)
    return process


def gone(process: psutil.Process) -> bool:
    try:
        return process.status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def end(process: psutil.Process) -> None:
    try:
        process.kill()
    except psutil.NoSuchProcess:
        return
