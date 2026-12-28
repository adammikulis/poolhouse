"""Known names are swapped for stable placeholders."""

from poolhouse.redact import Redactor, tag


def test_the_same_name_always_gives_the_same_tag():
    assert tag("Ada Lovelace") == tag("  ada lovelace ")
    assert tag("Ada Lovelace") != tag("Bea Marlow")
    assert tag("Ada Lovelace").startswith("person#")


def test_names_are_replaced_wherever_they_appear():
    hide = Redactor({"Ada Lovelace", "Bea Marlow"})
    out = hide("Ada Lovelace wrote to bea marlow about Ada Lovelace")
    assert "Ada Lovelace" not in out and "marlow" not in out.casefold()
    assert out.count(tag("Ada Lovelace")) == 2
    assert tag("Bea Marlow") in out


def test_the_longest_name_wins_when_one_contains_another():
    hide = Redactor({"Pellard", "Pellard Foundry"})
    assert hide("Pellard Foundry ships") == f"{tag('Pellard Foundry')} ships"


def test_a_name_inside_a_word_is_left_alone():
    hide = Redactor({"Pellard"})
    assert hide("the Pellardesque style") == "the Pellardesque style"


def test_no_names_means_no_change():
    assert Redactor([])("Ada Lovelace said nothing") == "Ada Lovelace said nothing"


def test_anything_is_first_made_text():
    hide = Redactor({"Ada Lovelace"})
    assert hide({"who": "Ada Lovelace"}) == "{'who': '" + tag("Ada Lovelace") + "'}"


def test_the_prefix_names_what_kind_of_thing_was_hidden():
    assert tag("Quenlow Robotics", "org").startswith("org#")
    hide = Redactor({"Quenlow Robotics"}, prefix="org")
    assert hide("Quenlow Robotics hires") == f"{tag('Quenlow Robotics', 'org')} hires"


def _graph_and_log(tmp_path):
    import json

    graph = {"nodes": [{"id": "person:ada", "kind": "person", "label": "Ada Lovelace"},
                       {"id": "person:bo", "kind": "person", "label": "Bo"},
                       {"id": "topic:looms", "kind": "topic", "label": "looms"}],
             "messages": {"C1-1": {"sender": "Bea Marlow", "text": "hello"}}}
    return tmp_path


def _check(tmp_path, why: bool = False, **files: str):
    """Stage those files and run the hook over them. Returns (exit code, what it said)."""
    import io
    import subprocess

    from poolhouse.redact import hook

    for name, body in files.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
        subprocess.run(["git", "-C", str(tmp_path), "add", name], check=True)
    said = io.StringIO()
    env = {"NAMES_FIXTURES": "tests/known-fixtures.txt", "HOME": str(tmp_path)}
    code = hook.main(["--why"] if why else [], env=env, root=tmp_path, stdout=said)
    return code, said.getvalue()


def _needs_recogniser():
    """These fragments are found by Presidio and by nothing else, so without it there is
    nothing to stand down and the test would pass for the wrong reason."""
    import pytest

    from poolhouse.redact import hook

    if hook.recogniser() is None:
        pytest.skip("presidio is not installed")


def test_a_javascript_expression_is_not_a_person(tmp_path):
    """`x1 - x0` out of a chart's JavaScript: an operator with a space beside it is an
    operator, so the pair is an expression. Mutation: drop the `context_expression` clause
    and this file is refused again."""
    _needs_recogniser()
    repo = _repo(tmp_path)
    code, said = _check(repo, why=True, **{"fit.js": (
        "const w = x1 - x0;\nconst h = y1 - y0;\nconst s = w || null || h;\n")})
    assert code == 0, said
    assert "cleared by context_expression" in said


def test_a_number_in_a_markdown_table_cell_is_not_a_person(tmp_path):
    """`| ~3 |`: a markdown row and a cell with no letters in it. Mutation: drop the
    `context_table_cell` clause."""
    _needs_recogniser()
    repo = _repo(tmp_path)
    code, said = _check(repo, why=True, **{"costs.md": "| ~3 |\n"})
    assert code == 0, said
    assert "cleared by context_table_cell" in said


def test_a_keyword_and_an_identifier_is_not_a_person(tmp_path):
    """`assert label.lower` off a test line: a Python keyword and one identifier after it.
    Mutation: drop the `context_keyword` clause."""
    _needs_recogniser()
    repo = _repo(tmp_path)
    code, said = _check(repo, why=True, **{"t_kiln.py": 'assert label.lower() == "kiln"\n'})
    assert code == 0, said
    assert "cleared by context_keyword: assert" in said


def test_a_product_name_is_not_a_person(tmp_path):
    """`Windows Defender Firewall` in a table, `'Practical AI'` in a list of channels: a
    pair with a product, an OS or a vendor token in it. Mutation: drop the `context_product`
    clause."""
    repo = _repo(tmp_path)
    code, said = _check(repo, why=True, **{
        "notes.md": "| what | why |\n| --- | --- |\n| Windows Defender Firewall | blocks it |\n",
        "channels.py": "CHANNELS = ['Practical AI']\n"})
    assert code == 0, said
    assert "cleared by context_product: AI" in said


CHANGELOG = """# Changelog

## [0.2.0](https://example.invalid/compare/v0.1.7...v0.2.0) (2026-09-24)


### Features

* a kiln schedule read from one file ([7746128](https://example.invalid/commit/7746128))


### Bug Fixes

* --verify says when the ledger holds nothing to re-run ([df4f9bf](https://example.invalid/commit/df4f9bf))


### Miscellaneous Chores

* record the budgets ([3d8af9e](https://example.invalid/commit/3d8af9e))
"""


def test_a_changelog_section_heading_is_not_a_person(tmp_path):
    """`### Bug Fixes`, as release-please writes it. Mutation: drop the `context_heading`
    clause and CHANGELOG.md is refused."""
    _needs_recogniser()
    repo = _repo(tmp_path)
    code, said = _check(repo, why=True, **{"CHANGELOG.md": CHANGELOG})
    assert code == 0, said
    assert "cleared by context_heading: Bug Fixes" in said


def test_an_invented_name_in_a_changelog_heading_is_still_refused(tmp_path):
    """Only a match that is one of the section titles, whole, stands down."""
    _needs_recogniser()
    repo = _repo(tmp_path)
    code, said = _check(repo, **{"CHANGELOG.md": CHANGELOG.replace(
        "### Bug Fixes", "### Bug Fixes from Marla Quinn")})
    assert code == 1, said
    assert "Marla Quinn" in said


def test_an_invented_name_in_a_javascript_string_is_still_refused(tmp_path):
    """The whole point of the context rules is that they stand down code, never a person.
    A two-word name in a JS string, inside a call and beside operators, is still refused:
    what surrounds a quoted literal says nothing about what is inside it."""
    repo = _repo(tmp_path)
    code, said = _check(repo, **{"chart.js": (
        'const author = "Marla Quinn";\n'
        'const all = ["Marla Quinn"];\n'
        'label(w - 1, "Marla Quinn");\n')})
    assert code == 1, said
    assert "Marla Quinn" in said


def test_an_invented_name_in_a_table_cell_is_still_refused(tmp_path):
    """A table cell stands down when it has no letters in it. A cell with a name in it is
    a name, which only the recogniser can catch here.
    Mutation: drop the `LETTER` check from `_table_cell`."""
    _needs_recogniser()
    repo = _repo(tmp_path)
    code, said = _check(repo, **{"who.md": "| who | kiln |\n| --- | --- |\n| Marla Quinn | 3 |\n"})
    assert code == 1, said
    assert "Marla Quinn" in said


def test_allow_why_names_the_rule_that_almost_applied(tmp_path):
    """`hook allow --why PHRASE` says which rule already covers the phrase, or which came
    nearest -- so the next person adds a line to a rule, which covers every phrase of that
    shape, rather than a fixture, which covers one."""
    import io

    from poolhouse.redact import hook

    fixtures = tmp_path / "tests" / "known-fixtures.txt"
    fixtures.parent.mkdir()
    fixtures.write_text("", encoding="utf-8")
    env = {"NAMES_FIXTURES": "tests/known-fixtures.txt"}
    out = io.StringIO()
    assert hook.main(["allow", "--why", "Practical AI"], env=env, root=tmp_path,
                     stdout=out) == 0
    assert "already stood down by context_product: AI" in out.getvalue()

    out = io.StringIO()
    assert hook.main(["allow", "--why", "Loomcast Gateway"], env=env, root=tmp_path,
                     stdout=out) == 0
    told = out.getvalue()
    assert "no rule stood it down" in told and "nearest" in told
    assert "name-shapes.json covers every phrase of that shape" in told
    # --why is a flag, not a phrase to allow
    assert "--why" not in fixtures.read_text()
    assert "Loomcast Gateway" in fixtures.read_text()
