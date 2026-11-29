"""Synchronous, read-only review work for a node-owned run."""
from __future__ import annotations

import json
import re
import secrets
import sys
from pathlib import Path

from poolhouse import coding_policy, delegate_passes, delegate_review, delegate_store, log
from poolhouse.log import say
from poolhouse.net import git
from poolhouse.workspace import nudge_fence


def source(directory: Path, commit: str) -> str:
    """Return the change at a clean checkout of the requested commit."""
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("a review requires a full commit")
    if git.run(['rev-parse', 'HEAD'], cwd=directory).stdout.strip() != commit:
        raise ValueError("the checkout does not hold the requested commit")
    if git.run(['status', '--porcelain', '--untracked-files=all'], cwd=directory).stdout:
        raise ValueError("the review checkout must be clean")
    return git.run(['show', '--format=fuller', '--no-ext-diff', '--no-textconv', commit], cwd=directory).stdout


def run(request: dict) -> dict:
    """Run the review and return a commit-bound verdict from the model."""
    directory, commit = Path(request['directory']).resolve(), str(request['commit'])
    change = source(directory, commit)
    token = secrets.token_hex(12)
    task = nudge_fence.fenced([nudge_fence.clean(str(request['task']))])
    shown = nudge_fence.fenced([nudge_fence.clean(change)])
    message = delegate_review.CHECK.format(name=request['name'], lead='the node', task=task,
                                           work=delegate_review.CHANGE.format(shown=shown), known='', token=token)
    brief = delegate_review.BRIEF.format(tools=', '.join(delegate_passes.READ_TOOLS), folder='the project checkout')
    ask = delegate_review.Pass('review', 1, message, brief, delegate_passes.READ_TOOLS, coding_policy.READ_ONLY, None, token)
    rec = delegate_store.Delegate(str(request['name']), '', str(request['board']), str(request['task']), str(directory),
                                  str(request['model']), source=str(directory), commit=commit)
    ran = delegate_passes.review_once(rec, ask, say=log.warn)
    if ran.answer.is_error:
        raise RuntimeError(f'the reviewer failed: {ran.answer.why}')
    verdict, why = delegate_review.verdict_of(ran.answer.text, token)
    if verdict is None or (verdict['verdict'] == 'accept' and not ran.calls):
        raise ValueError(why or 'the reviewer accepted without checking a tool')
    source(directory, commit)
    return {'commit': commit, **verdict}


def main() -> None:
    request = json.load(sys.stdin)
    with log.to(lambda _stream, text: sys.stderr.write(text)):
        result = run(request)
    say(json.dumps(result))


if __name__ == '__main__':
    main()
