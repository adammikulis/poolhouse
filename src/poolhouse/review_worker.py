"""Synchronous, read-only review work for a node-owned run."""
from __future__ import annotations

import json
import re
import secrets
import sys
from pathlib import Path

from poolhouse import (
    coding_policy,
    delegate_passes,
    delegate_review,
    delegate_store,
    harnessing,
    log,
)
from poolhouse.board.names import valid_name
from poolhouse.log import say
from poolhouse.net import git
from poolhouse.workspace import nudge_fence


def source(directory: Path, commit: str, base: str) -> str:
    """Return the change since base at a clean checkout of the requested commit."""
    if not all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (commit, base)):
        raise ValueError("a review requires full base and head commits")
    if git.run(['--no-replace-objects', 'rev-parse', 'HEAD'], cwd=directory).stdout.strip() != commit:
        raise ValueError("the checkout does not hold the requested commit")
    entries = git.run(['--no-replace-objects', 'ls-files', '-v', '-z'], cwd=directory).stdout.split('\0')
    if any(row and (row[0].islower() or row[0] == 'S') for row in entries):
        raise ValueError('the review checkout index hides tracked changes')
    if git.run(['--no-replace-objects', 'status', '--porcelain', '--untracked-files=all', '--ignored=matching'], cwd=directory).stdout:
        raise ValueError("the review checkout must be clean")
    git.run(['--no-replace-objects', 'merge-base', '--is-ancestor', base, commit], cwd=directory)
    return git.run(['--no-replace-objects', 'diff', '--no-ext-diff', '--no-textconv', base, commit, '--'], cwd=directory).stdout


def run(request: dict) -> dict:
    """Run the review and return a commit-bound verdict from the model."""
    if not isinstance(request.get('name'), str) or not valid_name(request['name']):
        raise ValueError('the review run needs a valid name')
    directory, commit, base = Path(request['directory']).resolve(), str(request['commit']), str(request['base'])
    change = source(directory, commit, base)
    token = secrets.token_hex(12)
    task = nudge_fence.fenced([nudge_fence.clean(str(request['task']))])
    shown = nudge_fence.fenced([nudge_fence.clean(change)])
    message = delegate_review.CHECK.format(name=request['name'], lead='the node', task=task,
                                           work=delegate_review.CHANGE.format(shown=shown), known='', token=token)
    brief = delegate_review.BRIEF.format(tools=', '.join(delegate_passes.READ_TOOLS), folder='the project checkout')
    ask = delegate_review.Pass('review', 1, message, brief, delegate_passes.READ_TOOLS, coding_policy.READ_ONLY, None, token)
    model = str(request.get('model') or harnessing.default_model())
    rec = delegate_store.Delegate(str(request['name']), '', str(request['board']), str(request['task']), str(directory),
                                  model, source=str(directory), commit=commit)
    ran = delegate_passes.review_once(rec, ask, say=log.warn)
    if ran.answer.is_error:
        raise RuntimeError(f'the reviewer failed: {ran.answer.why}')
    verdict, why = delegate_review.verdict_of(ran.answer.text, token)
    if verdict is None or (verdict['verdict'] == 'accept' and not ran.calls):
        raise ValueError(why or 'the reviewer accepted without checking a tool')
    source(directory, commit, base)
    return {'base': base, 'commit': commit, **verdict}


def worker(_argv: list[str] | None = None) -> None:
    if _argv == ['--help'] or _argv == ['-h']:
        say('usage: poolhouse review-worker < REQUEST.json')
        return
    if _argv:
        raise ValueError('review-worker reads its request from standard input')
    request = json.load(sys.stdin)
    with log.to(lambda _stream, text: sys.stderr.write(text)):
        result = run(request)
    say(json.dumps(result))
