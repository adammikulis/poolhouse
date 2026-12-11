"""The push's sign-in helpers: a helper the account's global configuration names under the push address (`gh` does) is carried into the settings a push
signs in with. Real git over a local bare repository, nothing here reaches a service."""

from __future__ import annotations

import os
import subprocess

from poolhouse import keeping

HELPER = "#!/bin/sh\necho username=marked-user\necho password=marked-pass\n"
"""A helper that answers any ask with a marked username and password."""

WHERE = "https://example.invalid/repo.git"
"""The push address the tests ask about."""


def _signed_in_with(settings: tuple[str, ...], folder: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    """What `git credential fill` says for the push address when git runs with only these settings and no global configuration of its own."""
    return subprocess.run(["git", *settings, "-C", folder, "credential", "fill"], input="protocol=https\nhost=example.invalid\n\n",
                          capture_output=True, text=True, check=False, env=env)


def test_a_helper_the_global_configuration_names_under_the_push_address_is_carried_into_the_sign_in(tmp_path, monkeypatch):
    """A push that carries only the bare `credential.helper` signs in with none, and git asks for a username a terminal cannot give."""
    helper = tmp_path / "helper.sh"
    helper.write_text(HELPER, encoding="utf-8")
    helper.chmod(0o755)
    account = tmp_path / "gitconfig"
    account.write_text(f'[credential "https://example.invalid"]\n\thelper = {helper}\n', encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(account))
    bare = tmp_path / "empty.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    settings = keeping._trusted(str(bare), WHERE)
    assert f"credential.https://example.invalid.helper={helper}" in settings, "the global helper named under the address is carried"
    # Only the carried settings answer: the account's own file is taken away, and the terminal prompt is refused.
    asked = _signed_in_with(settings, str(bare), {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"})
    assert asked.returncode == 0 and "username=marked-user" in asked.stdout, f"the carried settings signed in: {asked.stderr}"
