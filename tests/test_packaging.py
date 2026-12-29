"""The wheel has to contain the files the code reads at runtime."""

from __future__ import annotations

import ast
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def build(out: Path) -> Path:
    done = subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--outdir", str(out), str(REPO)],
        capture_output=True, text=True)
    if done.returncode != 0:
        pytest.skip(f"cannot build wheels here: {done.stderr[-300:]}")
    return sorted(out.glob("*.whl"))[-1]


@pytest.mark.slow
def test_the_web_interface_ships_in_the_fleet_wheel(tmp_path):
    """Served from disk at runtime, so a wheel without them is a daemon whose UI 404s."""
    wheel = build(tmp_path)
    names = zipfile.ZipFile(wheel).namelist()

    from poolhouse.fleet.page import COMPONENTS, EXPERIMENTAL

    for asset in ("shell.html", "style.css"):
        assert f"poolhouse/fleet/web/{asset}" in names, f"{asset} missing from {wheel.name}"
    for name in COMPONENTS:
        assert (f"poolhouse/fleet/web/components/{name}.html" in names) == (name not in EXPERIMENTAL), \
            f"{name} wrongly in or missing from {wheel.name}"


@pytest.mark.slow
def test_the_contract_data_ships_in_the_contracts_wheel(tmp_path):
    """contracts/ lives at the repo root and is force-included at build time."""
    wheel = build(tmp_path)
    names = zipfile.ZipFile(wheel).namelist()

    assert any(n.endswith("model_tiers.json") for n in names)
    assert any(n.endswith("json.gbnf") for n in names)
    assert any("recipes/" in n and n.endswith(".json") for n in names)


@pytest.mark.slow
def test_the_measured_fit_records_ship_in_the_wheel(tmp_path):
    """`poolhouse serve fit` reads `poolhouse/data/fit.json` at runtime, and a wheel without
    it is a command that says nothing has ever been measured."""
    wheel = build(tmp_path)
    names = zipfile.ZipFile(wheel).namelist()

    assert "poolhouse/data/fit.json" in names, f"fit.json missing from {wheel.name}"


@pytest.mark.slow
def test_the_wheel_carries_what_builds_the_tailscale_library(tmp_path):
    """A wheel holds no native library: an installed one builds it at first use, so it carries the source and the script."""
    wheel = build(tmp_path / "wheel")
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(tmp_path / "installed")
    carried = tmp_path / "installed" / "poolhouse" / "_tail"
    for name in ("tail_build.py", "android_tools.py", "go.mod", "go.sum", "cshared/main.go", "tail/conns.go"):
        assert (carried / name).is_file(), name
    done = subprocess.run([sys.executable, "-I", "-B", str(carried / "tail_build.py"), "--help"], capture_output=True, text=True,
                          cwd=tmp_path, timeout=60)
    assert done.returncode == 0 and "--out" in done.stdout, done.stderr


def console_scripts() -> dict:
    import tomllib

    return tomllib.load((REPO / "pyproject.toml").open("rb"))["project"]["scripts"]


def test_serving_a_model_has_a_command_of_its_own():
    """Without it, answering 'what is serving, on which port' is lsof and curl."""
    assert console_scripts().get("poolhouse") == "poolhouse.cli:main"


def _binds(path: Path, attr: str) -> bool:
    """Whether the module at ``path`` binds ``attr`` at its top level, however it does it:
    a def, a class, an assignment, or an import from somewhere else."""
    named = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, named) and node.name == attr:
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(
                (one.asname or one.name.split(".")[0]) == attr for one in node.names):
            return True
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == attr for t in node.targets):
            return True
    return False


def test_every_console_script_points_at_something_that_exists():
    scripts = console_scripts()
    assert scripts, "the package installs no commands"
    for name, target in scripts.items():
        module, _, attr = target.partition(":")
        where = REPO / "src" / Path(*module.split("."))
        path = where / "__init__.py" if where.is_dir() else where.with_suffix(".py")
        assert path.exists(), f"{name} points at {module}, which is neither module nor package"
        assert _binds(path, attr), f"{module} has no {attr}()"


# -- the release page ----------------------------------------------------
WORKFLOW = REPO / ".github" / "workflows" / "release.yml"


def workflow_step(name: str) -> str:
    """The shell of one step of the release workflow."""
    text = WORKFLOW.read_text()
    start = text.index(f"- name: {name}")
    body = text[text.index("run: |", start):]
    lines = body.splitlines()[1:]
    indent = len(lines[0]) - len(lines[0].lstrip())
    out = []
    for line in lines:
        if line.strip() and len(line) - len(line.lstrip()) < indent:
            break
        out.append(line[indent:])
    return "\n".join(out)


def downloads_step() -> str:
    return workflow_step("what to download")


def test_every_bundle_the_release_builds_is_linked_from_its_notes():
    """An asset renamed in the matrix and not in the notes is a dead link."""
    import re

    text = (WORKFLOW.parent / "release-build.yml").read_text()
    built = set(re.findall(r"^\s+asset: (\S+)$", text, re.M))
    assert built, "the release builds no bundles"
    step = downloads_step()
    for asset in built:
        assert asset in step, f"{asset} is built but not offered"


@pytest.mark.skipif(sys.platform == "win32", reason="the step is written for bash")
def test_the_notes_offer_only_what_actually_built(tmp_path):
    """A platform whose runner was unavailable must not leave a link to nothing."""
    import os

    (tmp_path / "artifacts" / "wheels").mkdir(parents=True)
    (tmp_path / "artifacts" / "mac").mkdir()
    (tmp_path / "artifacts" / "mac" / "poolhouse-macos-arm64-v9.9.9.zip").write_text("x")
    (tmp_path / "artifacts" / "install.sh").write_text("x")
    (tmp_path / "artifacts" / "install.ps1").write_text("x")
    (tmp_path / "artifacts" / "wheels" / "poolhouse-0-py3-none-any.whl").write_text("x")
    out = tmp_path / "out"
    out.touch()

    done = subprocess.run(
        ["bash", "-e", "-c", downloads_step()], cwd=tmp_path, capture_output=True,
        text=True,
        env={**os.environ, "TAG": "v9.9.9", "PYPI": "success",
             "GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(out)})
    assert done.returncode == 0, done.stderr

    body = out.read_text()
    assert "releases/download/v9.9.9/poolhouse-macos-arm64-v9.9.9.zip" in body
    assert "poolhouse-windows-x86_64" not in body, "linked a bundle that did not build"
    assert "poolhouse-linux-x86_64" not in body, "linked a bundle that did not build"
    assert "pip install poolhouse" in body


@pytest.mark.skipif(sys.platform == "win32", reason="the step is written for bash")
@pytest.mark.parametrize("result", ["failure", "skipped", ""])
def test_the_notes_offer_pip_only_when_the_upload_succeeded(tmp_path, result):
    """A release page telling a reader to `pip install` a version that never reached
    PyPI sends them to a 404."""
    import os

    (tmp_path / "artifacts" / "wheels").mkdir(parents=True)
    (tmp_path / "artifacts" / "wheels" / "poolhouse-0-py3-none-any.whl").write_text("x")
    out = tmp_path / "out"
    out.touch()

    done = subprocess.run(
        ["bash", "-e", "-c", downloads_step()], cwd=tmp_path, capture_output=True,
        text=True,
        env={**os.environ, "TAG": "v9.9.9", "PYPI": result,
             "GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(out)})
    assert done.returncode == 0, done.stderr
    assert "pip install" not in out.read_text()


@pytest.mark.skipif(sys.platform == "win32", reason="the step is written for bash")
def test_the_notes_name_the_distribution_the_wheel_carries(tmp_path):
    """The name on PyPI is whatever was uploaded, not a string typed into the notes."""
    import os

    (tmp_path / "artifacts" / "wheels").mkdir(parents=True)
    (tmp_path / "artifacts" / "wheels" / "other_name-1.2-py3-none-any.whl").write_text("x")
    out = tmp_path / "out"
    out.touch()

    done = subprocess.run(
        ["bash", "-e", "-c", downloads_step()], cwd=tmp_path, capture_output=True,
        text=True,
        env={**os.environ, "TAG": "v9.9.9", "PYPI": "success",
             "GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(out)})
    assert done.returncode == 0, done.stderr
    assert "pip install other-name" in out.read_text()


def git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.mark.skipif(sys.platform == "win32", reason="the step is written for bash")
def test_a_tag_with_a_changelog_entry_uses_it(tmp_path):
    """The release page says what CHANGELOG.md says, so editing the file is enough and
    a second run of the job leaves the body the same rather than twice as long."""
    import os

    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## [0.2.0](link) (2026-01-01)\n\n* the new thing\n\n"
        "## [0.1.0](link) (2025-01-01)\n\n* the old thing\n")
    out = tmp_path / "out"
    out.touch()
    done = subprocess.run(
        ["bash", "-e", "-c", workflow_step("what changed")], cwd=tmp_path,
        capture_output=True, text=True,
        env={**os.environ, "TAG": "v0.2.0", "GITHUB_REPOSITORY": "owner/repo",
             "GITHUB_OUTPUT": str(out)})
    assert done.returncode == 0, done.stderr

    body = out.read_text()
    assert "* the new thing" in body
    assert "the old thing" not in body, "carried the previous release's notes too"


@pytest.mark.skipif(sys.platform == "win32", reason="the step is written for bash")
def test_a_tag_with_no_entry_falls_back_to_the_subjects(tmp_path):
    """A version bump and a paragraph of prose are not news to someone downloading it."""
    import os

    repo = tmp_path / "repo"
    repo.mkdir()
    git("init", "-q", "-b", "main", cwd=repo)
    git("config", "user.email", "t@example.com", cwd=repo)
    git("config", "user.name", "T", cwd=repo)

    def commit(subject, path, body="x"):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
        git("add", "-A", cwd=repo)
        git("commit", "-qm", subject, cwd=repo)

    commit("Before the tag", "src/poolhouse/fleet/a.py")
    git("tag", "v0.1.0", cwd=repo)
    commit("Chat with a model on any machine", "src/poolhouse/fleet/b.py")
    commit("Write down what is pending", "HANDOFF.md")
    commit("Version 0.2.0", "pyproject.toml")
    commit("Explain the recipes", "docs/FEATURES.md")
    git("tag", "v0.2.0", cwd=repo)

    out = tmp_path / "out"
    out.touch()
    done = subprocess.run(
        ["bash", "-e", "-c", workflow_step("what changed")], cwd=repo,
        capture_output=True, text=True,
        env={**os.environ, "TAG": "v0.2.0",
             "GITHUB_REPOSITORY": "owner/repo", "GITHUB_OUTPUT": str(out)})
    assert done.returncode == 0, done.stderr

    body = out.read_text()
    assert "- Chat with a model on any machine" in body
    assert "Write down what is pending" not in body
    assert "Version 0.2.0" not in body
    assert "Explain the recipes" not in body
    assert "Before the tag" not in body, "listed a commit from the previous release"
    assert "compare/v0.1.0...v0.2.0" in body


def test_the_name_of_a_download_says_which_release_it_is():
    """Two downloads in one folder are two files, and the updater and both installers
    still find theirs: they look for poolhouse-<os>-<arch> inside the name."""
    import re

    text = (WORKFLOW.parent / "release-build.yml").read_text()
    packed = re.search(r'pack\.py dist/bundle "([^"]+)"', text)
    assert packed, "nothing packs the bundle"
    assert packed.group(1) == "dist/${{ matrix.asset }}-$stamp.zip", packed.group(1)

    for asset in re.findall(r"^\s+asset: (\S+)$", text, re.M):
        assert packed.group(1).startswith("dist/${{ matrix.asset }}-"), (
            f"{asset} would not keep its platform in the name")


# -- the version -------------------------------------------------------
def _release_config() -> dict:
    import json

    return json.loads((REPO / "release-please-config.json").read_text())["packages"]["."]


def _crates_on_the_release_version() -> set[str]:
    """The workspace crates whose Cargo.toml line release-please bumps."""
    import tomllib

    return {tomllib.loads(p.read_text())["package"]["name"]
            for p in REPO.glob("app/*/Cargo.toml")
            if "x-release-please-version" in p.read_text()}


def test_release_please_is_pointed_at_every_file_that_holds_the_version():
    import re

    entries = {e["path"]: e for e in _release_config()["extra-files"]}
    carry = {"pyproject.toml", "app/src-tauri/Cargo.toml", "app/poolhouse-node/Cargo.toml", "app/poolhouse-phone/Cargo.toml"}

    assert set(entries) == carry | {"app/Cargo.lock"}
    for path in sorted(carry):
        text = (REPO / path).read_text()
        assert "x-release-please-version" in text, f"{path} has no line to bump"
    # Cargo rewrites its lock and drops comments, so the lock is bumped by path, not marker.
    # release-please's TOML reader wraps each value, hence `@.name.value`.
    lock = entries["app/Cargo.lock"]
    assert lock["type"] == "toml"
    assert set(re.findall(r"@\.name\.value=='([^']+)'", lock["jsonpath"])) \
        == _crates_on_the_release_version()


def test_a_forced_release_version_is_one_not_yet_released():
    """`release-as` pins every release it is left in for. It may only name a version ahead
    of the manifest, and the 0.3.0 prereleases must be followed by exactly 0.3.0."""
    import json

    from packaging.version import Version

    released = json.loads((REPO / ".release-please-manifest.json").read_text())["."]
    forced = _release_config().get("release-as")
    if released.startswith("0.3.0-"):
        assert forced == "0.3.0", "release-please would compute 0.4.0-dev.1"
    if forced is not None:
        assert Version(forced) > Version(released), (
            f"release-as {forced} is already released; remove it from release-please-config.json")


def test_the_cargo_lock_is_on_the_version_in_the_manifest():
    """packaging/build.py builds with --locked, which refuses a lock behind Cargo.toml."""
    import json
    import tomllib

    want = json.loads((REPO / ".release-please-manifest.json").read_text())["."]
    crates = _crates_on_the_release_version()
    locked = {p["name"]: p["version"] for p in tomllib.loads(
        (REPO / "app" / "Cargo.lock").read_text())["package"] if p["name"] in crates}
    assert locked == dict.fromkeys(crates, want)


def test_the_package_is_on_the_version_in_the_manifest():
    import json
    import re

    want = json.loads((REPO / ".release-please-manifest.json").read_text())["."]
    assert (REPO / "version.txt").read_text().strip() == want
    found = re.search(r'^version = "([^"]+)"', (REPO / "pyproject.toml").read_text(), re.M)
    assert found and found.group(1) == want


def test_the_version_in_a_checkout_is_read_without_the_marker():
    """The marker is a comment on the same line; the reader has to stop at it."""
    import json

    from poolhouse.fleet.updates import _version_in_source

    want = json.loads((REPO / ".release-please-manifest.json").read_text())["."]
    assert _version_in_source() == want


# -- what PyPI shows -----------------------------------------------------
def test_the_package_says_what_it_is_and_where_it_came_from():
    """Published without these it is a blank page on PyPI, and the version it went up
    at cannot be uploaded again to fix it."""
    import tomllib

    meta = tomllib.load((REPO / "pyproject.toml").open("rb"))["project"]
    assert meta["name"] == "poolhouse"
    assert meta["readme"] == "README.md" and (REPO / "README.md").is_file()
    assert meta["urls"]["Homepage"].startswith("https://github.com/")
    assert meta["classifiers"], "no classifiers, so it is filed under nothing"
    assert meta["description"].strip() and meta["license"]


# -- one workflow calling another ----------------------------------------
def workflows() -> dict:
    """Every workflow file, read as text."""
    return {p.name: p.read_text()
            for p in sorted((REPO / ".github" / "workflows").glob("*.yml"))}


def test_a_called_workflow_reads_secrets_only_from_its_environment():
    """A called workflow is handed no secret by its caller; the signing key is the
    `release` environment's, read by the one job that declares that environment."""
    import re

    text = workflows()["release.yml"]
    used = {m for m in re.findall(r"secrets\.([A-Z_][A-Z0-9_]*)", text)
            if m != "GITHUB_TOKEN"}
    assert used == {"RELEASE_SIGNING_KEY"}
    assert "secrets: inherit" not in workflows()["release-please.yml"]
    assert "secrets:" not in text[text.index("workflow_call:"):text.index("workflow_dispatch:")]


def test_the_release_is_built_by_the_workflow_that_cuts_it():
    assert "uses: ./.github/workflows/release.yml" in workflows()["release-please.yml"]
