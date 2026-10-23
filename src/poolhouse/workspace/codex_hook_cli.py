"""Bounded native hook process dispatch and output."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from typing import cast

from poolhouse.cli import load
from poolhouse.command import flag
from poolhouse.errors import Error
from poolhouse.guard.secrets import env_secrets, redact
from poolhouse.log import say
from poolhouse.workspace.nudge_fence import warning

WAIT = 3.0
LIMIT = 65536


def block(reason: object) -> None:
    text, _ = redact(str(reason), env_secrets(os.environ))
    say(json.dumps({'decision': 'block', 'reason': 'workspace completion: ' + ' '.join(text.split())[:1000]}))

def run(args: argparse.Namespace) -> int:
    try:
        payload = sys.stdin.read(LIMIT + 1)
        if len(payload) > LIMIT:
            raise ValueError('native hook event exceeds 64 KiB')
        event = json.loads(payload)
        if not isinstance(event, dict):
            raise ValueError('native hook event must be an object')
        if args.worker:
            target = ('poolhouse.workspace.codex_hooks:completion' if args.completion
                      else 'poolhouse.workspace.codex_hooks:handle')
            handler = cast(Callable[..., dict], load(target))
            output = handler(event, args.assigned) if args.completion else handler(
                event, args.assigned, emit=lambda text: say(text, flush=True))
            if output:
                say(json.dumps(output))
        else:
            command = [sys.executable, '-m', 'poolhouse.workspace.cli',
                       'codex-stop' if args.completion else 'codex-hook', '--worker']
            if args.assigned:
                command += ['--assigned', args.assigned]
            deadline = 2.0 if event.get('hook_event_name') == 'SessionEnd' else WAIT
            done = subprocess.run(command, input=payload, capture_output=True, text=True, timeout=deadline, check=False)
            if done.stderr:
                warning(done.stderr)
            if done.returncode:
                if args.completion:
                    block(f'completion worker exited {done.returncode}')
                else:
                    warning(f'notification worker exited {done.returncode}')
            elif done.stdout:
                say(done.stdout.strip())
    except (OSError, ValueError, RuntimeError, LookupError, TypeError, AttributeError, Error, subprocess.SubprocessError) as error:
        if args.completion:
            block(error)
        else:
            warning(error)
    return 0


def cli(args: argparse.Namespace) -> int:
    args.completion = False
    return run(args)


def completion_cli(args: argparse.Namespace) -> int:
    args.completion = True
    return run(args)


OPTIONS = [flag('--assigned', default='', help='the launcher-bound session, when provided by its config'),
           flag('--worker', action='store_true', help='run the bounded internal hook worker')]
TABLE = [('codex-hook', 'register native Codex lifecycle identities and deliver advisory workspace notices', OPTIONS, cli),
         ('codex-stop', 'check the actual native Codex actor has finished its owned checkout cleanup', OPTIONS, completion_cli)]
