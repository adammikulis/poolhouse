"""The one file format of a job written down in a repository: every file under docs/jobs names its kind, and a file read and written is the same file."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from poolhouse import cards, jobfile

REPO = Path(__file__).resolve().parents[1]
FILE = '''kind = "agent"
title = "Delete the junk"
row = "Make the junk go away"
prompt = """
Delete junk.txt.
"""
write = ["junk.txt"]
check = "test ! -e junk.txt"
'''


def test_a_file_names_its_kind_and_is_read_as_the_job_of_that_kind():
    card = cards.card_from("junk-card", FILE)
    assert (card.kind, card.title, card.prompt.strip(), card.write, card.check) == (
        "agent", "Delete the junk", "Delete junk.txt.", ("junk.txt",), "test ! -e junk.txt")


@pytest.mark.parametrize(("text", "said"), [
    (FILE.replace('kind = "agent"\n', ""), "missing field(s): kind"),
    (FILE.replace('kind = "agent"', 'kind = "sequence"'), "reads jobs of kind 'agent'"),
    (FILE.replace("prompt = ", "task = "), "unknown field(s): task"),
    (FILE.replace('write = ["junk.txt"]\n', ""), "missing field(s): write"),
    (FILE.replace('write = ["junk.txt"]', 'write = "junk.txt"'), "write is a list of texts"),
])
def test_a_file_that_is_no_job_of_its_kind_is_refused_and_says_what_is_wrong(text, said):
    with pytest.raises(ValueError, match=said.replace("(", r"\(").replace(")", r"\)")):
        cards.card_from("junk-card", text)


def test_a_job_written_and_read_again_is_the_same_job():
    card = cards.card_from("junk-card", FILE)
    again = cards.card_from("junk-card", jobfile.render(card))
    assert again == card
    assert tomllib.loads(jobfile.render(card))["kind"] == "agent"


def test_every_job_file_of_this_repository_is_read_in_the_one_format():
    found, broken = cards.load(REPO)
    assert broken == {}
    assert found
    names = sorted(path.stem for path in (REPO / "docs" / "jobs").glob("*.toml"))
    assert sorted(each.id for each in found) == names
    assert {each.kind for each in found} == {"agent"}
    assert not (REPO / "docs" / "cards").exists()
