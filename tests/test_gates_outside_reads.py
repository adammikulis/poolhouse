"""What outside-reads counts: a person's own folder written down, a climb above the checkout, an undeclared variable."""

from __future__ import annotations

from pathlib import Path

import pytest
from gates import outside_reads

REPO = Path(__file__).resolve().parent.parent
NAME = "OTHER_APP_DATA"
ENVIRON = "os.envi" "ron"
MAC, LINUX, WINDOWS = "/Us" "ers/", "/ho" "me/", "C:\\Us" "ers\\"
"""Spelled in two pieces so this file, which the gate reads, holds none of the shapes it is testing."""


def found(tmp_path: Path, name: str, source: str, declared: str = "", switches: str = "") -> list[str]:
    for where, text in ((name, source), (outside_reads.DECLARED, declared), (outside_reads.SWITCHES, switches)):
        (tmp_path / where).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / where).write_text(text, encoding="utf-8")
    return [f.detail for f in outside_reads.find(tmp_path)]


@pytest.mark.parametrize("name, text", [
    ("docs/note.md", f"run it in {MAC}quillon/work\n"),
    ("src/app.py", f'WHERE = "{LINUX}thistlewick/data.json"\n'),
    ("scripts/run.ps1", f"$where = '{WINDOWS}quillon\\work'\n"),
])
def test_a_persons_own_folder_is_found_in_any_text_file(tmp_path, name, text):
    assert [said.split(":")[0] for said in found(tmp_path, name, text)] == ["a person's own folder"]


@pytest.mark.parametrize("text", [f"{MAC}someone/x", f"{LINUX}x/y", "~/.cache/poolhouse", "docs/home/page.md",
                                  "https://example.invalid/home/index"])
def test_an_invented_account_and_a_path_that_is_not_a_home_folder_are_left_alone(tmp_path, text):
    assert found(tmp_path, "docs/note.md", text + "\n") == []


@pytest.mark.parametrize("name, source", [
    ("src/app.py", f"import os\nWHERE = {ENVIRON}.get('{NAME}')\n"),
    ("scripts/run.py", f"import os\nWHERE = {ENVIRON}['{NAME}']\n"),
    ("app/main.rs", 'let at = std::env::va' f'r_os("{NAME}");\n'),
    ("app/page.js", f"const at = process.e" f"nv.{NAME};\n"),
])
def test_a_variable_nothing_declares_is_found_and_a_declared_one_is_not(tmp_path, name, source):
    assert found(tmp_path / "bare", name, source) == \
        [f"reads {NAME}, which neither {outside_reads.SWITCHES} nor {outside_reads.DECLARED} declares"]
    assert found(tmp_path / "listed", name, source, declared=f"{NAME} a setting of this repository\n") == []
    assert found(tmp_path / "family", name, source, declared="OTHER_* this repository's family\n") == []
    assert found(tmp_path / "switch", name, source, switches=f"| `{NAME}` | a switch |\n") == []


def test_a_test_may_read_what_the_repository_sets_and_no_other(tmp_path):
    read = f"import os\nWHERE = {ENVIRON}.get('{NAME}')\n"
    assert found(tmp_path / "unset", "tests/test_one.py", read)
    assert found(tmp_path / "set", "tests/test_one.py", read + f"monkeypatch.setenv('{NAME}', 'x')\n") == []


def test_writing_a_variable_is_not_reading_it(tmp_path):
    assert found(tmp_path, "src/app.py", f"import os\n{ENVIRON}['{NAME}'] = 'x'\n") == []


def test_a_declaration_that_nothing_reads_is_to_be_deleted(tmp_path):
    said = found(tmp_path, "src/app.py", "x = 1\n", declared=f"# a note\n{NAME} gone\n")
    assert said == [f"declares {NAME}, which nothing reads: delete the line"]


@pytest.mark.parametrize("climb, above", [(".parents[1]", False), (".parents[2]", True), (".parent.parent", False),
                                          (".parent.parent.parent", True)])
def test_a_climb_from_the_files_own_place_is_found_only_above_the_checkout(tmp_path, climb, above):
    source = f"from pathlib import Path\nROOT = Path(__fi" f"le__).resolve(){climb}\n"
    assert bool(found(tmp_path, "tests/test_one.py", source)) is above


def test_the_repository_reaches_outside_nowhere():
    assert [(f.path, f.line, f.detail) for f in outside_reads.find(REPO)] == []
