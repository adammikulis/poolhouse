"""Remove entries from one WSL test directory without crossing mounts."""
from __future__ import annotations

import fnmatch
import os
import re
import stat
import sys
from pathlib import Path

from poolhouse.node_launch import node_health, stop_node, supervised


def mount_id(fd: int) -> int:
    with Path(f"/proc/self/fdinfo/{fd}").open(encoding="ascii") as info:
        for line in info:
            if found := re.fullmatch(r"mnt_id:\s*([0-9]+)\s*", line):
                return int(found.group(1))
    raise RuntimeError("WSL test directory mount identity is unavailable")


def clear(fd: int, root_mount: int) -> None:
    for name in os.listdir(fd):
        entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISDIR(entry.st_mode):
            os.unlink(name, dir_fd=fd)
            continue
        child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            opened = os.fstat(child)
            if (entry.st_dev, entry.st_ino) != (opened.st_dev, opened.st_ino):
                raise RuntimeError("WSL test directory entry changed")
            if mount_id(child) != root_mount:
                raise RuntimeError("WSL test directory contains a mount")
            clear(child, root_mount)
            current = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                raise RuntimeError("WSL test directory entry changed")
            os.rmdir(name, dir_fd=fd)
        finally:
            os.close(child)


def clean(path: str, identity: str) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if f"{info.st_dev}:{info.st_ino}" != identity:
            raise RuntimeError("WSL test directory changed")
        clear(fd, mount_id(fd))
    finally:
        os.close(fd)


def open_node(root: int) -> int | None:
    try:
        node = os.open("node", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
    except FileNotFoundError:
        return None
    try:
        if mount_id(node) != mount_id(root):
            raise RuntimeError("WSL test node is on a different mount")
        return node
    except BaseException:
        os.close(node)
        raise


def node_action(path: str, identity: str, action: str, names: list[str]) -> bool:
    root = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(root)
        if f"{info.st_dev}:{info.st_ino}" != identity:
            raise RuntimeError("WSL test directory changed")
        node = open_node(root)
        if node is None:
            if action == "stop" and names == ["expected"]:
                raise RuntimeError("WSL test node state is missing; stop is unconfirmed")
            return True
        try:
            if action == "stop":
                state = Path(f"/proc/self/fd/{node}")
                stopped = stop_node(state) and node_health(state) is None and not supervised(state)
                # The rig has no retained launch handle to prove a started node exited.
                return bool(stopped and names != ["expected"])
            if any(not name or "/" in name or name in (".", "..") for name in names):
                raise ValueError("invalid WSL test file name")
            if action == "files":
                for entry in os.listdir(node):  # noqa: PTH208 - directory descriptor stays pinned
                    if any(fnmatch.fnmatchcase(entry, pattern) for pattern in names):
                        os.unlink(entry, dir_fd=node)
            elif action == "tree" and len(names) == 1:
                name = names[0]
                try:
                    info = os.stat(name, dir_fd=node, follow_symlinks=False)
                except FileNotFoundError:
                    return True
                if not stat.S_ISDIR(info.st_mode):
                    os.unlink(name, dir_fd=node)
                else:
                    child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=node)
                    try:
                        opened = os.fstat(child)
                        if (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino) or mount_id(child) != mount_id(node):
                            raise RuntimeError("WSL test tree changed or contains a mount")
                        clear(child, mount_id(node))
                        current = os.stat(name, dir_fd=node, follow_symlinks=False)
                        if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
                            raise RuntimeError("WSL test tree changed")
                        os.rmdir(name, dir_fd=node)
                    finally:
                        os.close(child)
            else:
                raise ValueError("unknown WSL node operation")
            return True
        finally:
            os.close(node)
    finally:
        os.close(root)


if __name__ == "__main__":
    if sys.argv[1] == "clean":
        clean(sys.argv[2], sys.argv[3])
    else:
        print("1" if node_action(sys.argv[2], sys.argv[3], sys.argv[1], sys.argv[4:]) else "0")
