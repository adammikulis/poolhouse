"""The push's sign-in helpers, read from the account's own global configuration only: a helper named under the push address is carried into the
settings a push signs in with, and one the project's own configuration names is not. Real git over a local file, nothing here reaches a service."""

from __future__ import annotations

import os
import subprocess
from urllib.parse import urlsplit

from cards_kit import git

from poolhouse import keeping

HELPER = "#!/bin/sh\necho username=marked-user\necho password=marked-pass\n"
"""A helper that answers any ask with a marked username and password."""

WHERE = "https://example.invalid/repo.git"
"""The push address both tests ask about."""


def _fill(folder: str, protocol: str, host: str) -> subprocess.CompletedProcess:
    """What `git credential fill` says of the protocol and host, asked in the repository at `folder` as this account runs git."""
    return subprocess.run(["git", "-C", folder, "credential", "fill"], input=f"protocol={protocol}\nhost={host}\n\n", capture_output=True, text=True,
                          check=False)


def test_a_helper_the_global_configuration_names_under_the_push_address_is_carried_into_the_sign_in(tmp_path, monkeypatch):
    """`gh` names its helper under the address (`credential.https://github.com.helper`), not under `credential.helper`: a push that carries only
    the bare helper signs in with none, and git asks for a username a terminal cannot give."""
    global_config = tmp_path / "gitconfig"
    helper = tmp_path / "helper.sh"
    helper.write_text(HELPER, encoding="utf-8")
    helper.chmod(0o755)
    global_config.write_text(f'[credential "https://example.invalid"]\n\thelper = {helper}\n', encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    bare = tmp_path / "empty.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    settings = keeping._trusted(str(bare), WHERE)
    parts = urlsplit(WHERE)
    host_key = f"credential.{parts.scheme}://{parts.netloc}.helper"
    assert f"{host_key}={helper}" in settings, "the global helper named under the address is carried"
    asked = _fill(str(bare), parts.scheme, parts.netloc)
    assert asked.returncode == 0 and "username=marked-user" in asked.stdout, f"the sign-in answered, asked nothing: {asked.stderr}"


def test_a_helper_the_projects_own_configuration_names_is_never_part_of_the_sign_in(tmp_path, monkeypatch):
    bare = tmp_path / "empty.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    project = tmp_path / "project.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(project)], check=True)
    git(project, "remote", "add", "origin", WHERE)
    git(project, "config", "credential.https://example.invalid.helper", "!echo username=project-user")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    settings = keeping._trusted(str(bare), WHERE)
    assert "credential.https://example.invalid.helper=!echo username=project-user" not in settings, "the project's own helper is not among the settings"
    asked = _fill(str(bare), "https", "example.invalid")
    assert asked.returncode != 0 and "project-user" not in asked.stdout, "the project's own helper did not answer"
