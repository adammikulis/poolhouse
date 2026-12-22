"""The pytest options the test suite adds, shared by tests/conftest.py and the argument parsing in poolhouse test."""

from __future__ import annotations

import functools
import os

OPTIONS = (
    ("--slow", "also run the tests marked slow (a browser, a subprocess, a wheel build, a network timeout)"),
    ("--gate", "also run the tests marked gate (whole-tree scans that `poolhouse test gate` runs)"),
    ("--redteam", "also run the tests marked redteam (they need the redteam extra)"),
    ("--real-model", "also run the tests marked real_model (a real model on a real llama-server; one missing fails the test)"),
)


def pytest_addoption(parser) -> None:
    """Register the suite's tier options."""
    for flag, help_text in OPTIONS:
        parser.addoption(flag, action="store_true", default=False, help=help_text)


def parse_arguments(arguments: list[str]):
    """A pytest config for ``arguments`` that loads no conftest, so the suite's imports are not paid."""
    import pytest

    return pytest.Config.fromdictargs({}, ["--noconftest", "-p", "testoptions", *arguments])


@functools.cache
def _positional(arguments: tuple[str, ...]) -> tuple[tuple[str, ...], bool]:
    config = parse_arguments(list(arguments))
    try:
        return tuple(config.args), config.args_source == config.ArgsSource.ARGS
    finally:
        config._ensure_unconfigure()


@functools.cache
def _known_positional(arguments: tuple[str, ...], confined: bool) -> tuple[str, ...] | None:
    import pytest

    with pytest.MonkeyPatch.context() as patch:
        if confined:      # no installed plugin is loaded before confinement is admitted
            patch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
        config = parse_arguments([])
    try:
        # pytest offers no public way to read a command line that holds options it does not know
        return tuple(config._parser.parse_known_args(list(arguments)).file_or_dir)
    except (pytest.UsageError, SystemExit, ValueError):
        return None
    finally:
        config._ensure_unconfigure()


def known_positional(arguments: list[str]) -> list[str] | None:
    """The words pytest's parser reads as paths in a command line that may hold the runner's own options; no option's value is one.

    None for a command line pytest cannot read: what it would run is not known."""
    confined = "--confine" in arguments or os.environ.get("DEV_TEST_CONFINE") == "1"
    found = _known_positional(tuple(arguments), confined)
    return None if found is None else list(found)


def positional(arguments: list[str]) -> list[str]:
    """The test paths and node ids among the pytest arguments; the same arguments are parsed once per process."""
    return list(_positional(tuple(arguments))[0])



def explicit_positional(arguments: list[str]) -> list[str] | None:
    """Explicit test paths/node ids, or None for pytest's implicit configured/default selection."""
    selected, explicit = _positional(tuple(arguments))
    return list(selected) if explicit else None
