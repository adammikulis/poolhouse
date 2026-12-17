"""The daemon's private store of jobs and their runs (`poolhouse.jobs`, at ``<files>/jobs``), and process ownership checks."""

import json
import math
import os
import stat
import threading
from dataclasses import replace
from itertools import islice
from pathlib import Path

import psutil

from poolhouse import jobs, lock
from poolhouse.log import warn

MAX_RECORD_BYTES = 256 * 1024
MAX_RECORDS = 10000
PHASES = {'', 'launching', 'preparing'}


class UnsupportedVersion(ValueError):
    """A record that another build of the store wrote: it is not this one's to read, and it is not corrupt."""


def process_started(pid):
    try:
        process = psutil.Process(pid)
        return (process.create_time() if process.status() != psutil.STATUS_ZOMBIE
                and process.username() == psutil.Process().username() else None)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None


def ownership(job):
    """Return whether the saved process still exists, or None when it cannot be verified."""
    if not job.pid or not job.process_started:
        return None
    try:
        process = psutil.Process(job.pid)
        if process.status() == psutil.STATUS_ZOMBIE or process.create_time() != job.process_started:
            return False
        return True if process.username() == psutil.Process().username() else None
    except psutil.NoSuchProcess:
        return False
    except psutil.AccessDenied:
        return None


def owns(job):
    return ownership(job) is True


def _bounded(path):
    """The parsed JSON object in ``path``, which must be a private regular file of a bounded size and of the version of the store."""
    if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_RECORD_BYTES:
        raise ValueError('Fleet job record is not a bounded regular file')
    mode = stat.S_IMODE(path.stat().st_mode)
    if os.name != 'nt' and (mode & 0o022 or path.stat().st_uid != os.getuid()):
        raise ValueError('Fleet job records must be private')
    row = json.loads(path.read_text())
    if not isinstance(row, dict):
        raise ValueError('Fleet job record must be an object')
    if row.get('version') != jobs.VERSION:
        raise UnsupportedVersion('Fleet job record version is unsupported')
    if os.name != 'nt' and mode & 0o077:
        raise ValueError('Fleet durable job records must be private')
    return row


def _stamped(value):
    if not isinstance(value, str) or (value and not jobs.epoch(value)):
        raise ValueError('Fleet process timestamps must be time stamps')


def _checked_job(row, folder):
    if (row.get('id') != folder or not isinstance(row.get('kind'), str)
            or not isinstance(row.get('argv'), list) or not row['argv']
            or not all(isinstance(argument, str) for argument in row['argv'])
            or not isinstance(row.get('cwd'), str) or not isinstance(row.get('env', {}), dict)
            or not all(isinstance(key, str) and isinstance(value, str) for key, value in row.get('env', {}).items())):
        raise ValueError('Fleet job record has an invalid identity or execution configuration')
    _stamped(row.get('created'))


def _checked_run(row):
    if type(row.get('capacity_held', False)) is not bool:
        raise ValueError('Fleet capacity reservation must be a boolean')
    if row.get('pid') is not None and (type(row['pid']) is not int or row['pid'] < 0):
        raise ValueError('Fleet process identifiers must be nonnegative integers')
    if row.get('returncode') is not None and type(row['returncode']) is not int:
        raise ValueError('Fleet process outcomes must be integers')
    value = row.get('process_started')
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
        raise ValueError('Fleet process timestamps must be finite nonnegative numbers')
    _stamped(row.get('started'))
    _stamped(row.get('ended'))
    if row.get('outcome', '') not in ('', *jobs.OUTCOMES) or row.get('phase', '') not in PHASES:
        raise ValueError('Fleet job record has an invalid state')


class Records:
    def __init__(self, directory):
        self._io_lock = threading.RLock()
        self.directory = Path(directory)
        if self.directory.is_symlink():
            raise ValueError('Fleet job storage cannot be a symlink')
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != 'nt' and self.directory.stat().st_uid != os.getuid():
            raise ValueError('Fleet job storage belongs to another account')
        self.directory.chmod(0o700)
        path = self.directory / '.runner.lock'
        if path.is_symlink():
            raise ValueError('Fleet runner lock cannot be a symlink')
        if path.exists() and os.name != 'nt' and path.stat().st_uid != os.getuid():
            raise ValueError('Fleet runner lock belongs to another account')
        self.fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        if not lock.take(self.fd):
            os.close(self.fd)
            self.fd = None
            raise ValueError('another Fleet runner owns this durable job queue')

    def close(self):
        with self._io_lock:
            if self.fd is not None:
                lock.release(self.fd)
                os.close(self.fd)
                self.fd = None

    def read(self, folder):
        """The job in ``folder`` of the store and its latest run (None when it has not run), as `poolhouse.jobs` has them. A file that is
        no bounded private regular file, or a value that is no identity, process or time, is ValueError."""
        where = self.directory / folder
        if where.is_symlink():
            raise ValueError('Fleet job directories cannot be symlinks')
        found = _bounded(where / 'job.json')
        _checked_job(found, folder)
        job = jobs.Job.read(found, self.directory)
        numbered = sorted((each for each in (where / 'runs').glob('*.json') if each.stem.isdigit()), key=lambda each: int(each.stem))
        if not numbered:
            return job, None
        _checked_run(_bounded(numbered[-1]))
        return job, jobs.latest(job)

    def load(self):
        """Every job of the store with its latest run."""
        paths = list(islice(self.directory.glob('*/job.json'), MAX_RECORDS + 1))
        if len(paths) > MAX_RECORDS:
            raise ValueError('Fleet job recovery exceeds its record limit')
        found = []
        for path in paths:
            try:
                found.append(self.read(path.parent.name))
            except UnsupportedVersion:
                warn(f'the job record {path.parent.name} was written by another version and is left as it is; the service goes on without it')
        return found

    def _write(self, live):
        if self.fd is None:
            return
        job, run = replace(live.job, home=self.directory), replace(live.run, home=self.directory) if live.run else None
        if not job.id or Path(job.id).name != job.id or job.id in ('.', '..'):
            raise ValueError('Fleet job identity must be a plain directory name')
        directory = self.directory / job.id
        if directory.is_symlink():
            raise ValueError('Fleet job directories cannot be symlinks')
        directory.mkdir(mode=0o700, exist_ok=True)
        if os.name != 'nt' and directory.stat().st_uid != os.getuid():
            raise ValueError('Fleet job directory belongs to another account')
        directory.chmod(0o700)
        path = directory / 'job.json'
        if path.is_symlink():
            raise ValueError('Fleet job records cannot be symlinks')
        if len(json.dumps([job.as_dict(), run.as_dict() if run else {}]).encode()) > MAX_RECORD_BYTES:
            raise ValueError('Fleet job record exceeds its size limit')
        jobs.save(job)
        path.chmod(0o600)
        if run is not None:
            folder = directory / 'runs'
            if folder.is_symlink():
                raise ValueError('Fleet job directories cannot be symlinks')
            folder.mkdir(mode=0o700, exist_ok=True)
            jobs.write_run(run)
            (folder / f'{run.number}.json').chmod(0o600)

    def write(self, live):
        with self._io_lock:
            self._write(live)
