"""Which files of the model folders another device is listed and sent: weights by their own header, held inside the model folder they were
found in, and nothing of the daemon's files root, which members' jobs write. A name or a suffix alone says nothing: ``planted.gguf`` may be a
link to a key, and ``~/Downloads/anything.bin`` may be anything."""

from __future__ import annotations

import os
import struct
import zipfile
from collections.abc import Sequence
from pathlib import Path

from poolhouse.hub.local import standard

__all__ = ["sendable", "weights"]

TORCH_LEGACY = b"\x80\x02\x8a\x0a\x6c\xfc\x9c\x46\xf9\x20\x6a\xa8\x50\x19"
"""How a file `torch.save` wrote before its zip format begins."""
GGML = (b"lmgg", b"tjgg", b"fmgg", b"algg")
ONNX_SECOND = (0x12, 0x1A, 0x22, 0x28, 0x32, 0x3A, 0x42)


def weights(path: Path, name: str) -> bool:
    """Whether the content of ``path`` begins as the weights file its ``name`` says it is."""
    suffix = Path(name).suffix.lower()
    with path.open("rb") as stream:
        head = stream.read(16)
        if suffix == ".gguf":
            return head.startswith(b"GGUF")
        if suffix == ".safetensors":
            if len(head) < 9:
                return False
            (length,) = struct.unpack("<Q", head[:8])
            return head[8:9] == b"{" and length <= os.fstat(stream.fileno()).st_size - 8
        if suffix == ".onnx":
            return len(head) > 2 and head[0] == 0x08 and 0 < head[1] <= 20 and head[2] in ONNX_SECOND
        if suffix not in (".bin", ".pt"):
            return False
        if head.startswith((b"GGUF", TORCH_LEGACY, *GGML)):
            return True
        if not head.startswith(b"PK\x03\x04"):
            return False
    try:
        with zipfile.ZipFile(path) as held:
            return any(each.endswith("/data.pkl") for each in held.namelist())
    except (zipfile.BadZipFile, ValueError):
        return False


def _under(path: Path, folder: Path) -> bool:
    """Whether ``path`` or a folder above it is ``folder`` by the file system's own identity of it, however either is spelled."""
    try:
        held = folder.stat()
    except OSError:
        return False
    for each in (path, *path.parents):
        try:
            if os.path.samestat(each.stat(), held):
                return True
        except OSError:
            continue
    return False


def sendable(path: Path, roots: Sequence[Path], files_root: Path) -> bool:
    """Whether another device may be listed and sent the model file ``path`` found under ``roots``."""
    named = Path(os.path.abspath(path))
    real = Path(os.path.realpath(path))
    if _under(real, Path(files_root)) or _under(named.parent, Path(files_root)):
        return False
    homes = [Path(place.path) for place in standard(roots) if named.is_relative_to(os.path.abspath(place.path))]
    if not any(real.is_relative_to(os.path.realpath(each)) for each in homes):
        return False
    try:
        return real.is_file() and weights(real, named.name)
    except OSError:
        return False
