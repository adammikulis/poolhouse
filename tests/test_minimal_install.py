"""What a program that serves a model and talks to it installs and imports."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from importlib.metadata import packages_distributions
from pathlib import Path

import pytest
from packaging.utils import canonicalize_name

REPO = Path(__file__).resolve().parents[1]
CLIENT = "from poolhouse.client import Client"
SERVE = """
from poolhouse import serve
serve.up, serve.status, serve.down
from poolhouse.serve.public import held
"""


def brought(statement: str) -> set[str]:
    """The installed distributions, other than Poolhouse, whose modules ``statement`` loads in a new interpreter."""
    code = ("import json, sys\nbefore = set(sys.modules)\n" + statement
            + "\nprint(json.dumps(sorted({name.split('.')[0] for name in set(sys.modules) - before})))")
    env = {**os.environ, "PYTHONPATH": str(REPO / "src")}
    said = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    owners = packages_distributions()
    return {canonicalize_name(owner) for name in json.loads(said.stdout) for owner in owners.get(name, ())} - {"poolhouse"}


@pytest.mark.parametrize("statement, allowed", [(CLIENT, {"psutil"}), (SERVE, {"packaging", "psutil", "pywin32"})],
                         ids=["client", "serve"])
def test_importing_loads_no_other_distribution(statement, allowed):
    loaded = brought(statement)
    assert "psutil" in loaded, "the probe saw nothing of what the import loads"
    assert loaded <= allowed, f"new imports of {sorted(loaded - allowed)}"


def test_a_sealed_message_opens_with_what_sealed_it():
    code = ("import sys\nfrom poolhouse import sealing\nassert 'cryptography' not in sys.modules\n"
            "key = sealing.box_key('synthetic secret')\n"
            "assert sealing.open_(key, sealing.seal(key, b'body', b'data'), b'data') == b'body'\n")
    subprocess.run([sys.executable, "-c", code], check=True, env={**os.environ, "PYTHONPATH": str(REPO / "src")})
