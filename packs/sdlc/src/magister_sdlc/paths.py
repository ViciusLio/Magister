"""One set of path rules for the SDLC line (ADR 0011), used everywhere a path comes from a ticket,
the architect's configuration, the model or a person editing at a gate.

A path is relative, uses `/`, and every segment is a plain name: no `.`/`..`, no empty segment,
no leading dot (hidden files, `.git`, `.github`), no leading dash, no trailing dot, no
`__pycache__`, no compiled Python (`.pyc`/`.pyo`). On disk, no segment may be a symbolic link
and the file must be a regular file. Anything else is refused, never silently dropped.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

MAX_PATH_CHARS = 200
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\-]{0,99}")
_COMPILED = (".pyc", ".pyo")
SKIPPED_DIRS = frozenset({".git", "__pycache__"})


class UnsafePathError(ValueError):
    """A path breaks the line's path rules. The message never quotes more than 80 chars."""


def _show(path: object) -> str:
    text = path if isinstance(path, str) else type(path).__name__
    return repr("".join(c if c.isprintable() else "?" for c in text[:80]))


def check_relpath(path: object) -> str:
    """The path if it follows the rules, else UnsafePathError."""
    if not isinstance(path, str):
        raise UnsafePathError(f"a path must be text, not {_show(path)}")
    if not path or len(path) > MAX_PATH_CHARS:
        raise UnsafePathError(f"a path must have 1 to {MAX_PATH_CHARS} characters")
    if path.startswith("/") or "\\" in path or ":" in path:
        raise UnsafePathError(f"unsafe path {_show(path)}: absolute or not '/'-separated")
    for seg in path.split("/"):
        if not seg:
            raise UnsafePathError(f"unsafe path {_show(path)}: empty segment or trailing '/'")
        if seg in (".", ".."):
            raise UnsafePathError(f"unsafe path {_show(path)}: '.' or '..' segment")
        if seg.startswith("."):
            raise UnsafePathError(f"unsafe path {_show(path)}: hidden (dot) segment")
        if not _SEGMENT.fullmatch(seg) or seg.endswith("."):
            raise UnsafePathError(f"unsafe path {_show(path)}: unsupported characters")
        if seg == "__pycache__" or seg.lower().endswith(_COMPILED):
            raise UnsafePathError(f"unsafe path {_show(path)}: compiled Python")
    return path


def check_unique(paths: list[str]) -> list[str]:
    """Every path valid and none repeated (case-insensitively: two spellings of one file on a
    case-insensitive disk are one file)."""
    seen: set[str] = set()
    for p in paths:
        check_relpath(p)
        key = p.casefold()
        if key in seen:
            raise UnsafePathError(f"path {_show(p)} is listed more than once")
        seen.add(key)
    return paths


def resolve_inside(root: Path, rel: str) -> Path:
    """`root/rel` after checking the rules, that no existing segment is a symbolic link and
    that the result stays inside `root`. The file itself may not exist yet."""
    check_relpath(rel)
    base = root.resolve(strict=True)
    current = base
    for seg in rel.split("/"):
        current = current / seg
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            break  # the rest does not exist yet: nothing below it can be a link
        if stat.S_ISLNK(st.st_mode):
            raise UnsafePathError(f"path {_show(rel)} goes through a symbolic link")
    target = base.joinpath(*rel.split("/"))
    if not target.resolve().is_relative_to(base):
        raise UnsafePathError(f"path {_show(rel)} leaves the repository")
    return target


def read_regular(path: Path, limit: int) -> bytes | None:
    """The bytes of a regular file (not following a final symlink, not blocking on a FIFO),
    None if it does not exist; UnsafePathError if it is anything else or over `limit` bytes."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags | getattr(os, "O_CLOEXEC", 0))
    except FileNotFoundError:
        return None
    except OSError as exc:  # ELOOP: a symlink; others: unreadable
        raise UnsafePathError(f"{_show(path.name)} is not a readable regular file") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise UnsafePathError(f"{_show(path.name)} is not a regular file")
        if st.st_size > limit:
            raise UnsafePathError(f"{_show(path.name)} is larger than {limit} bytes")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            data = fh.read(limit + 1)
        if len(data) > limit:
            raise UnsafePathError(f"{_show(path.name)} is larger than {limit} bytes")
        return data
    finally:
        os.close(fd)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class CopyLimits:
    max_files: int = 5_000
    max_bytes: int = 50_000_000


def copy_repo(src: Path, dst: Path, *, exclude: frozenset[str], limits: CopyLimits) -> None:
    """Copy a working tree for a check run. Skips `.git`, `__pycache__`, compiled Python and
    the relative paths in `exclude`; recreates symbolic links as links (never follows them);
    skips FIFOs, sockets and devices; refuses a tree over the file or byte limit."""
    root = src.resolve(strict=True)
    files = total = 0
    dst.mkdir(parents=True)
    stack: list[tuple[Path, Path, str]] = [(root, dst, "")]
    while stack:
        here, there, prefix = stack.pop()
        with os.scandir(here) as entries:
            for entry in entries:
                rel = prefix + entry.name
                if rel in exclude:
                    continue
                st = entry.stat(follow_symlinks=False)
                target = there / entry.name
                if stat.S_ISLNK(st.st_mode):
                    os.symlink(os.readlink(entry.path), target)
                elif stat.S_ISDIR(st.st_mode):
                    if entry.name in SKIPPED_DIRS:
                        continue
                    target.mkdir()
                    stack.append((Path(entry.path), target, rel + "/"))
                elif stat.S_ISREG(st.st_mode):
                    if entry.name.lower().endswith(_COMPILED):
                        continue
                    files += 1
                    total += st.st_size
                    if files > limits.max_files or total > limits.max_bytes:
                        raise UnsafePathError(
                            f"the repository is larger than {limits.max_files} files or "
                            f"{limits.max_bytes} bytes: refused for a check run"
                        )
                    data = read_regular(Path(entry.path), limits.max_bytes)
                    if data is not None:
                        target.write_bytes(data)
                # FIFOs, sockets, devices: skipped (reading them could block or leak)
    shutil.copystat(root, dst, follow_symlinks=False)
