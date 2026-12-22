"""The one file format of a job written down in a repository: every file under docs/jobs names its kind, and a file read and written is the same file."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from poolhouse import backlog, jobfile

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
    spec = backlog.spec_from("junk-job", FILE)
    assert (spec.kind, spec.title, spec.prompt.strip(), spec.write, spec.check) == (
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
        backlog.spec_from("junk-job", text)


def test_a_job_written_and_read_again_is_the_same_job():
    spec = backlog.spec_from("junk-job", FILE)
    again = backlog.spec_from("junk-job", jobfile.render(spec))
    assert again == spec
    assert tomllib.loads(jobfile.render(spec))["kind"] == "agent"


SEQUENCE = 'kind = "sequence"\ntitle = "Night"\nsteps = ["smoke: quants build-tool", "then: quants report"]\n'


def test_a_sequence_is_a_job_file_of_the_same_format_whose_steps_are_lines():
    found = jobfile.read("night", SEQUENCE, jobfile.Sequence, kind="sequence")
    assert (found.id, found.title, found.steps) == ("night", "Night", ("smoke: quants build-tool", "then: quants report"))
    assert jobfile.read("night", jobfile.render(found), jobfile.Sequence, kind="sequence") == found


@pytest.mark.parametrize(("text", "said"), [
    (SEQUENCE.replace('title = "Night"\n', ""), "missing field(s): title"),
    (SEQUENCE.replace('kind = "sequence"', 'kind = "agent"'), "reads jobs of kind 'sequence'"),
    (SEQUENCE.replace('steps = ["smoke: quants build-tool", "then: quants report"]\n', ""), "missing field(s): steps"),
    (SEQUENCE.replace('["smoke: quants build-tool", "then: quants report"]', '"quants report"'), "steps is a list of texts"),
    (SEQUENCE + 'check = "test -e x"\n', "unknown field(s): check"),
])
def test_a_sequence_file_that_is_wrong_is_refused_and_says_how(text, said):
    with pytest.raises(ValueError, match=said.replace("(", r"\(").replace(")", r"\)")):
        jobfile.read("night", text, jobfile.Sequence, kind="sequence")


def test_every_job_file_of_this_repository_is_read_in_the_one_format():
    found, broken = backlog.load(REPO)
    assert broken == {}
    assert found
    names = sorted(path.stem for path in (REPO / "docs" / "jobs").glob("*.toml"))
    assert sorted(each.id for each in found) == names
    assert {each.kind for each in found} == {"agent"}
    assert backlog.FOLDER == "docs/jobs"
