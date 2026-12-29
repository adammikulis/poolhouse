"""Shared helpers for GGUF test files."""
import struct


def gguf(size: int = 64, mark: bytes = b"\0") -> bytes:
    """Create a minimal GGUF header with optional fill pattern."""
    return b"GGUF" + struct.pack("<IQQ", 3, 0, 0) + mark * size