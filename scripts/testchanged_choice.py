"""The one place a selection is spelled, so a run's line and the runner's answer never drift apart.

The push check (`scripts/hooks/affected_push.py`) and the runner (`scripts/test changed`) answer for the
same choice: `chose` names the files (or says why the whole tier is needed), and `explain` closes the
run's line with what the run did. A file name and its word for why travel as one string, `path  # rule`,
so a line that lists test files can also show, to whoever reads it, which rule named each one.
"""

from __future__ import annotations


def chose(files: list[str], why: str, *, limit: int = 0) -> str:
    """The test files to run, one per line; a choice nothing narrowed is the reason, in words.

    ``limit`` keeps the first ``limit`` files, for a line that must fit; ``why`` is then said again
    as the reason the run takes the whole tier.
    """
    if not files:
        return why
    if limit and len(files) > limit:
        return f"(the change reaches more than {limit} files: the whole tier)"
    return "\n".join(files)


def explain(exit_status: int, seconds: float, *, chosen: int) -> str:
    """A run's closing line: how long it took, how many files it ran, and what its exit means.

    A run of a selection that failed says the selection failed - it is not a whole-suite run and is
    never read as one. A run of nothing is said plainly, not passed off as a green run.
    """
    if not chosen:
        return f"no test file was selected in {seconds:.1f} s"
    word = {0: "passed", 1: "FAILED"}.get(exit_status, f"ended at exit {exit_status}")
    return f"{chosen} test file{'' if chosen == 1 else 's'} {word} in {seconds:.1f} s"
