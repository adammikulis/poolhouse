"""Serve one local HTML workspace on an isolated, capability-protected loopback origin."""
from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
import posixpath
import re
from html.parser import HTMLParser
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


def _read(root: Path, name: str) -> bytes:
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
            if any(part.startswith('.') for part in actual.relative_to(root).parts):
                raise ValueError('hidden preview file')
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError('not a regular file')
            raw = f.read(MAX_FILE + 1)
    else:
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0)
        directory = os.open(root, flags | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(parts[-1], flags, dir_fd=directory)
            with os.fdopen(fd, 'rb') as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raise ValueError('not a regular file')
                raw = f.read(MAX_FILE + 1)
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


def snapshot(root: Path) -> dict:
    """Return the HTML and its statically referenced assets to the authenticated UI."""
    root = root.resolve(strict=True)
    info = root.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError('workspace is unavailable')
    try:
        html = _read(root, 'index.html').decode('utf-8')
    except FileNotFoundError:
        return {'html': '', 'assets': [], 'revision': '', 'error': 'Waiting for index.html'}
    parser = _References()
    parser.feed(html)
    pending = [('index.html', path) for path in parser.paths]
    pending.extend(('index.html', path) for path in re.findall(r'url\(\s*[\"\']?([^\"\')]+)', html, re.I))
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
            data = _read(root, relative)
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
        digest.update(relative.encode() + b'\0' + data)
        assets.append({'path': relative, 'type': mimetypes.guess_type(relative)[0] or 'application/octet-stream',
                       'data': base64.b64encode(data).decode('ascii')})
    after = root.stat()
    if (after.st_dev, after.st_ino) != (info.st_dev, info.st_ino):
        raise ValueError('workspace changed while previewing')
    return {'html': html, 'assets': assets, 'revision': digest.hexdigest(), 'error': ''}
