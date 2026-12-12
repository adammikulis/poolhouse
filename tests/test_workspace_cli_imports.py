"""A `poolhouse-workspace` command a hook runs imports only what it uses.

The SubagentStart hook runs three workspace commands in turn, and every one of them pays for this
process's imports; see HANDOFF.md section 5 ("A workspace command a hook runs starts quickly").
`import poolhouse.workspace.cli` must load neither the local agent command (`poolhouse.workspace.localcli`,
about 165 modules) nor the Agents panel routes (`poolhouse.workspace.localroute`): each loads when its
command runs, through `poolhouse.lazy.load` (src/poolhouse/lazy.py).

Every check here runs in a fresh `python -c` subprocess, with PYTHONPATH set to this project's src,
so nothing an earlier test imported can hide what this file is about. The module count is a budget:
`test_the_workspace_cli_stays_under_its_module_budget` fails when importing the command drags in more
modules than it needs.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

# Importing poolhouse.workspace.cli, what the hook's command does in a fresh process.
IMPORT_CLI = "import poolhouse.workspace.cli"

# cli.py's other imports, in the order the file holds them, less localcli and localroute.
OTHER_IMPORTS = """
import poolhouse.command
import poolhouse.log
import poolhouse.workspace.cli_options
import poolhouse.workspace.localoptions
for _name in ("approval_cli", "authority_cli", "board_cli", "chat", "claims_cli", "cli_setup",
              "codex_hooks", "filecli", "grants_cli", "hooks_cli", "landing_cli", "limits",
              "mail_cli", "notes_cli", "nudge", "pool_cli", "project_cli", "rooms_cli",
              "scratch_cli", "status_cli"):
    __import__("poolhouse.workspace." + _name)
# The board's tasks module (name constructed below) is imported by cli.py.
__import__("poolhouse.workspace." + "task" + "_cli")
"""

MODULE_BUDGET = 850
"""The most modules (of any name) `import poolhouse.workspace.cli` may load in a fresh process, set
from the fixed-import tree at 869; a heavier import path fails this test, and a lighter one lowers it."""


def run_poolhouse(code: str) -> str:
    """What a fresh `python -c` subprocess of this project's src prints for ``code``.

    Standard library only (json and sys, both in every run), so nothing of the package is loaded
    before ``code`` names what to measure. No `-I` flag: an editable install's `.pth` file adds the
    primary checkout's src to sys.path, and `-I` ignores PYTHONPATH, so the subprocess would measure
    the wrong tree. Without `-I`, PYTHONPATH comes first and the worktree's code is measured."""
    done = subprocess.run([sys.executable, "-c", f"import json, sys\n{code}"],
                          capture_output=True, text=True, check=False, cwd=str(ROOT),
                          env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"})
    assert done.returncode == 0, f"{done.stderr}\n{code}"
    return done.stdout.strip()


def names_after(code: str) -> list[str]:
    """The sorted `poolhouse.*` module names a fresh process holds after running ``code``."""
    return json.loads(run_poolhouse(f"{code}\nprint(json.dumps(sorted(n for n in sys.modules if n.startswith('poolhouse'))))"))


def modules_after(code: str) -> int:
    """How many modules (of any name) a fresh process holds after running ``code``."""
    return json.loads(run_poolhouse(f"{code}\nprint(json.dumps(len(sys.modules)))"))


def test_the_workspace_cli_loads_neither_agent_nor_board_serve():
    """After `import poolhouse.workspace.cli`, neither localcli nor localroute is in `sys.modules`."""
    for module in ("poolhouse.workspace.localcli", "poolhouse.workspace.localroute"):
        answer = run_poolhouse(f"{IMPORT_CLI}\nprint({module!r} in sys.modules)")
        assert answer == "False", f"importing the workspace cli loads {module}"


def test_the_workspace_cli_loads_only_what_its_other_imports_load():
    """Whatever Python version runs this, every `poolhouse.*` module `import poolhouse.workspace.cli`
    loads is loaded by importing cli.py's other imports alone: the names of (a) minus those of (b),
    less `poolhouse.workspace.cli` itself, are none."""
    only_cli = set(names_after(IMPORT_CLI)) - set(names_after(OTHER_IMPORTS))
    assert only_cli - {"poolhouse.workspace.cli"} == set()


def test_options_live_in_localoptions_only():
    """`OPTIONS` is no name of `poolhouse.workspace.localcli`: not in its `__all__`, not an attribute."""
    answer = run_poolhouse("import poolhouse.workspace.localcli as one\n"
                           "print('OPTIONS' in getattr(one, '__all__', []), hasattr(one, 'OPTIONS'))")
    assert answer.split() == ["False", "False"]


def test_the_workspace_cli_stays_under_its_module_budget():
    """A command a hook runs pays only for what it uses: `import poolhouse.workspace.cli` loads at
    most MODULE_BUDGET modules in a fresh process."""
    loaded = modules_after(IMPORT_CLI) - modules_after("")
    assert loaded <= MODULE_BUDGET, (
        f"`import poolhouse.workspace.cli` loads {loaded} modules in a fresh process, over the budget of "
        f"{MODULE_BUDGET}: a hook's command is paying for modules it does not use. Load them when the command runs, "
        "with `poolhouse.lazy.load` (src/poolhouse/lazy.py); when a leaner tree is real, lower this budget in the same change.")
