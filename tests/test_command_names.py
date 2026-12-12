"""contracts/command-names.toml: every current command name is a console script or an umbrella subcommand, and no retired one is."""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
registry = importlib.import_module("poolhouse.cli.registry")
SCRIPTS: dict[str, str] = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
NAMES = tomllib.loads((REPO / "contracts" / "command-names.toml").read_text(encoding="utf-8"))
UMBRELLA = "poolhouse "


def resolve(name: str, scripts: dict[str, str] = SCRIPTS, routed: dict[str, str] | None = None) -> str | None:
    """The ``module:attr`` a command name runs, or None when it names nothing: a console script, or ``poolhouse <word>`` where the
    word is a console script's (``poolhouse-<word>``) or a routed command."""
    routed = registry.ROUTED if routed is None else routed
    if name.startswith(UMBRELLA):
        word = name[len(UMBRELLA):]
        return routed.get(word) or scripts.get(f"{registry.PREFIX}{word}")
    return scripts.get(name)


@pytest.mark.parametrize("name", NAMES["current"])
def test_every_current_name_resolves_to_code_that_exists(name: str) -> None:
    target = resolve(name)
    assert target, f"{name} is a console script of no [project.scripts] entry and an umbrella word of no ROUTED entry"
    module, _, attr = target.partition(":")
    assert callable(getattr(importlib.import_module(module), attr)), target


def test_every_console_script_and_routed_command_is_listed() -> None:
    listed = set(NAMES["current"])
    assert sorted(set(SCRIPTS) - listed) == [], "console scripts missing from contracts/command-names.toml"
    assert sorted(f"{UMBRELLA}{w}" for w in registry.ROUTED if f"{UMBRELLA}{w}" not in listed) == []


def test_a_retired_name_resolves_to_nothing() -> None:
    assert NAMES["retired"], "the list names the commands that are gone"
    assert [n for n in NAMES["retired"] if resolve(n) or resolve(UMBRELLA + n.removeprefix(registry.PREFIX))] == []


def test_a_retiring_name_is_still_current_and_names_its_step() -> None:
    for row in NAMES["retiring"]:
        assert row["name"] in NAMES["current"], row
        assert row["becomes"] not in NAMES["retired"] and row["step"].startswith("J"), row


def test_a_name_that_is_declared_nowhere_does_not_resolve() -> None:
    assert resolve("poolhouse-not-a-command") is None
    assert resolve("poolhouse not-a-command") is None
    assert resolve("poolhouse-quince", scripts={}) is None
    assert resolve("poolhouse runtime", scripts={}, routed={}) is None
    assert resolve("poolhouse quince", scripts={"poolhouse-quince": "a.b:main"}, routed={}) == "a.b:main"


def test_poolhouse_job_replaces_the_agent_and_jobs_commands() -> None:
    gone = [f"poolhouse-{word}" for word in ("agent", "jobs")]
    assert "poolhouse job" in NAMES["current"] and resolve("poolhouse job") == "poolhouse.agent_tasks:main"
    assert set(gone) <= set(NAMES["retired"])
    assert not set(gone) & set(NAMES["current"])
    assert not {row["name"] for row in NAMES["retiring"]} & set(gone)
    assert [name for name in gone if resolve(name) or resolve(UMBRELLA + name.removeprefix(registry.PREFIX))] == []
