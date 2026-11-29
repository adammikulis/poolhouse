"""Build a bounded snapshot of web assets for an isolated HTML preview."""
from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import posixpath
import re
from html.parser import HTMLParser
from contextlib import contextmanager
from urllib.parse import urlsplit
import stat
from pathlib import Path

# Only files a web page can use. Hidden files and directories never reach the browser.
TYPES = {'.html', '.htm', '.js', '.mjs', '.css', '.json', '.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.ico', '.woff', '.woff2', '.ttf', '.mp3', '.ogg', '.wav', '.mp4', '.webm', '.wasm'}
MAX_FILE = 16 * 1024 * 1024  # Bound memory per request; enough for ordinary web assets.


def allowed(name: str) -> tuple[str, ...]:
    parts = tuple(name.split('/'))
    if (not parts or any(not p or p in ('.', '..') or p.startswith('.') or '\\' in p or ':' in p or '\x00' in p
                         or re.search(r'(secret|credential|password|private|token|apikey|api-key)', p, re.I) for p in parts)
            or Path(parts[-1]).suffix.lower() not in TYPES):
        raise ValueError('not a preview asset')
    return parts


def _read(root: Path, name: str, pinned: int | None = None, output: str = '', metadata_only: bool = False) -> bytes:
    parts = allowed(name)
    if os.name == 'nt':
        # Verify the final opened handle, rather than trusting a path that can change between checks.
        import ctypes
        import msvcrt
        path = root.joinpath(*parts)
        with path.open('rb') as f:
            call = ctypes.windll.kernel32.GetFinalPathNameByHandleW
            call.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
            call.restype = ctypes.c_ulong
            buf = ctypes.create_unicode_buffer(32768)
            count = call(msvcrt.get_osfhandle(f.fileno()), buf, len(buf), 0)
            if not count or count >= len(buf):
                raise ValueError('cannot inspect preview file')
            actual = Path(buf.value.removeprefix('\\\\?\\')).resolve()
            if not actual.is_relative_to(root):
                raise ValueError('preview file leaves the workspace')
            canonical = actual.relative_to(root).as_posix()
            allowed(canonical)
            if output and not canonical.startswith(output + '/'):
                raise ValueError('preview asset leaves the public output')
            details = os.fstat(f.fileno())
            if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                raise ValueError('preview file must be a regular file with one link')
            raw = b'' if metadata_only else f.read(MAX_FILE + 1)
    else:
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0)
        directory = os.dup(pinned) if pinned is not None else os.open(root, flags | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], flags, dir_fd=directory)
            with os.fdopen(fd, 'rb') as f:
                details = os.fstat(f.fileno())
                if not stat.S_ISREG(details.st_mode) or details.st_nlink != 1:
                    raise ValueError('preview file must be a regular file with one link')
                raw = b'' if metadata_only else f.read(MAX_FILE + 1)
        finally:
            os.close(directory)
    if len(raw) > MAX_FILE:
        raise ValueError('preview asset is too large')
    return raw


MAX_ASSETS = 512  # Bound the number of assets in one preview.
MAX_TOTAL = 24 * 1024 * 1024  # Limit encoded response size for an interactive preview.


class _References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value and key.lower() in ('src', 'href', 'poster'):
                self.paths.append(value)
            elif value and key.lower() == 'style':
                self.paths.extend(re.findall(r'url\(\s*[\"\']?([^\"\')]+)', value, re.I))


def _relative(base: str, value: str) -> str | None:
    parsed = urlsplit(value.strip())
    if parsed.scheme or parsed.netloc or not parsed.path or parsed.path.startswith('/'):
        return None
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), parsed.path))
    try:
        allowed(path)
    except ValueError:
        return None
    return path


def _snapshot(root: Path, pinned: int | None, output: str) -> dict:
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('workspace is unavailable')
    # Only the person's selected site output is made available to generated code.
    prefix = output + '/' if output else ''
    try:
        html = _read(root, prefix + 'index.html', pinned, output).decode('utf-8')
    except FileNotFoundError:
        return {'html': '', 'assets': [], 'revision': '', 'error': f'Waiting for {prefix}index.html'}
    parser = _References()
    parser.feed(html)
    pending = [('index.html', path) for path in parser.paths]
    pending.extend(('index.html', path) for path in re.findall(r'url\(\s*[\"\']?([^\"\')]+)', html, re.I))
    pending.extend(('index.html', path) for path in re.findall(r'''\bfetch\s*\(\s*["']([^"']+)["']''', html))
    seen = {'index.html'}
    assets = []
    size = len(html.encode())
    digest = hashlib.sha256(html.encode())
    while pending:
        base, reference = pending.pop()
        relative = _relative(base, reference)
        if not relative or relative in seen:
            continue
        seen.add(relative)
        if len(seen) > MAX_ASSETS:
            raise ValueError('The preview has too many assets')
        try:
            data = _read(root, prefix + relative, pinned, output)
        except (OSError, ValueError):
            continue
        size += len(data)
        if size > MAX_TOTAL:
            raise ValueError('The preview assets are too large')
        suffix = Path(relative).suffix.lower()
        if suffix == '.css':
            text = data.decode('utf-8', 'replace')
            pending.extend((relative, path) for path in re.findall(r'url\(\s*[\"\']?([^\"\')]+)', text, re.I))
            pending.extend((relative, path) for path in re.findall(r'@import\s+[\"\']([^\"\']+)', text, re.I))
        elif suffix in ('.js', '.mjs'):
            text = data.decode('utf-8', 'replace')
            pending.extend((relative, path) for path in re.findall(r'''(?:import|export)\s+(?:[^;\n]*?\s+from\s+)?["']([^"']+)["']''', text))
            pending.extend(('index.html', path) for path in re.findall(r'''\bfetch\s*\(\s*["']([^"']+)["']''', text))
        digest.update(relative.encode() + b'\0' + data)
        assets.append({'path': relative, 'type': mimetypes.guess_type(relative)[0] or 'application/octet-stream',
                       'data': base64.b64encode(data).decode('ascii')})
    after = root.stat()
    if (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
        raise ValueError('workspace changed while previewing')
    return {'html': html, 'assets': assets, 'revision': digest.hexdigest(), 'error': ''}


MAX_SCAN = 10000  # Bound directory discovery even for large project trees.


def discover(root: Path, pinned: int | None) -> list[str]:
    """Find index files without following symlinks, junctions, or private folders."""
    found = ['root']
    pending = ['']
    scanned = 0
    while pending and scanned < MAX_SCAN:
        relative = pending.pop()
        directory = root / relative
        if relative:
            try:
                if directory.is_symlink() or (getattr(directory.lstat(), 'st_file_attributes', 0)
                        & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
                    continue
                with _descendant_handle(root, relative, pinned) as child:
                    held, live = os.fstat(child), directory.stat()
                    if (held.st_dev, held.st_ino) != (live.st_dev, live.st_ino):
                        continue
                    names, count = _directory_names(directory, child, MAX_SCAN - scanned)
            except (OSError, ValueError):
                continue
        else:
            names, count = _directory_names(directory, pinned, MAX_SCAN - scanned)
        scanned += count
        for name, is_dir in names:
            path = f'{relative}/{name}' if relative else name
            if is_dir:
                pending.append(path)
            elif name == 'index.html' and relative:
                try:
                    _read(root, path, pinned, metadata_only=True)
                except (OSError, ValueError):
                    continue
                found.append('root/' if relative == 'root' else relative)
    return sorted(set(found))


def _directory_names(directory: Path, handle: int | None, remaining: int) -> tuple[list[tuple[str, bool]], int]:
    """List a held directory, bounding entries examined rather than matches."""
    result = []
    count = 0
    with os.scandir(handle if os.name != 'nt' and handle is not None else directory) as entries:
        for entry in entries:
            if count >= remaining:
                break
            count += 1
            if (entry.name.startswith('.') or entry.name == 'node_modules'
                    or re.search(r'(secret|credential|password|private|token|apikey|api-key)', entry.name, re.I)):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    result.append((entry.name, True))
                elif entry.name == 'index.html' and stat.S_ISREG(info.st_mode):
                    result.append((entry.name, False))
            except OSError:
                continue
    return result, count


@contextmanager
def _descendant_handle(root: Path, relative: str, pinned: int | None):
    """Open each POSIX ancestor without following links; Windows holds each directory."""
    if os.name == 'nt':
        import ctypes
        import msvcrt
        with _root_handle(root / relative) as child:
            call = ctypes.windll.kernel32.GetFinalPathNameByHandleW
            call.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong, ctypes.c_ulong]
            call.restype = ctypes.c_ulong
            buf = ctypes.create_unicode_buffer(32768)
            count = call(msvcrt.get_osfhandle(child), buf, len(buf), 0)
            actual = Path(buf.value.removeprefix('\\\\?\\'))
            if not count or count >= len(buf) or os.path.normcase(str(actual)) != os.path.normcase(str(root / relative)):
                raise ValueError('Preview folder changed')
            yield child
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.dup(pinned)
    try:
        for part in relative.split('/'):
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        yield directory
    finally:
        os.close(directory)


@contextmanager
def _root_handle(root: Path):
    """Hold the workspace directory while the snapshot is read."""
    if os.name != 'nt':
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            yield fd
        finally:
            os.close(fd)
        return
    import ctypes
    import msvcrt
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    # No FILE_SHARE_DELETE: the open workspace cannot be renamed or replaced during the snapshot.
    handle = create(str(root), 0x80000000, 3, None, 3, 0x02000000 | 0x00200000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    try:
        yield fd
    finally:
        os.close(fd)


def snapshot(root: Path, expected=None, output: str = 'public') -> dict:
    """Return referenced web files while holding the workspace identity."""
    root = root.resolve(strict=True)
    folder = '' if output == 'root' else output.rstrip('/')
    if folder:
        allowed(folder + '/index.html')
    if expected is None:
        info = root.stat()
        expected = (info.st_dev, info.st_ino)
    with _root_handle(root) as handle:
        held = os.fstat(handle)
        if (held.st_dev, held.st_ino) != expected:
            raise ValueError('workspace changed while opening preview')
        pinned = None if os.name == 'nt' else handle
        folders = discover(root, pinned)
        if output != 'public' and output not in folders:
            raise ValueError('Preview folder is unavailable')
        return {**_snapshot(root, pinned, folder), 'folders': folders}

