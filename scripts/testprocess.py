"""Run test preflight commands with owned cancellation."""

from __future__ import annotations

import hashlib
import locale
import shutil
import subprocess
import tempfile
import time

import testslots

from poolhouse import owned_process
from poolhouse.files import writing

CHUNK_BYTES = 1024 * 1024  # Bound work between cancellation checks to one MiB of file data.


def check_cancelled():
    testslots.CHECK_CANCELLED.get()()


def checked(items):
    check_cancelled()
    for item in items:
        check_cancelled()
        yield item


def file_digest(path):
    digest = hashlib.sha256()
    with path.open('rb') as source:
        while True:
            check_cancelled()
            block = source.read(CHUNK_BYTES)
            if not block:
                return digest.hexdigest()
            digest.update(block)


def copy_file(source, target, *, mode=None):
    with writing(target) as temporary:
        with source.open('rb') as reader, temporary.open('wb') as output:
            while True:
                check_cancelled()
                block = reader.read(CHUNK_BYTES)
                if not block:
                    break
                output.write(block)
        if mode is None:
            shutil.copymode(target if target.exists() else source, temporary)
        else:
            temporary.chmod(mode)
        check_cancelled()


def run(command, *, cwd=None, env=None, timeout=None):
    """Return a completed command after stopping any remaining owned children."""
    with tempfile.TemporaryFile(mode='w+t', encoding=locale.getpreferredencoding(False)) as stdout, \
            tempfile.TemporaryFile(mode='w+t', encoding=locale.getpreferredencoding(False)) as stderr:
        check_cancelled()
        owner = owned_process.start(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
        try:
            deadline = None if timeout is None else time.monotonic() + timeout
            while owner.poll() is None:
                check_cancelled()
                if deadline is not None and time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command, timeout)
                time.sleep(.02)
            check_cancelled()
            status = owner.wait()
            stdout.seek(0)
            stderr.seek(0)
            return subprocess.CompletedProcess(command, status, stdout.read(), stderr.read())
        finally:
            owner.cancel()
