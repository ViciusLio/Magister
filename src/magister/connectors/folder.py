"""Save approved results in a local folder (ADR 0031, decision 9).

The folder is the host's choice, checked at startup and before each write; the file name is the
engine's. A write goes to a temporary file in the same folder, is flushed, takes its final name
without ever replacing a file, and is read back. The final name never holds a partial file. No
file is ever deleted except the temporary one this very write created.

Stated limits: whoever can write in the folder can put any file there (only a SHA-256 in a
verified chain proves an approval), and whoever controls the folder's parent or the server's
account can redirect it.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import secrets
import stat
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from . import DEFAULT_WRITE_BYTES, MAX_WRITE_BYTES, ApprovedWrite, ConnectorError, Receipt

_NAME = re.compile(r"[a-z][a-z0-9-]{0,80}\.md")
_RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9]|conin\$|conout\$)(\..*)?", re.I)
_TEMP = re.compile(r"\.magister-[0-9a-f]+\.tmp")
_NAME_SURROGATE = 0x20000000  # reparse tags that stand for another path: links and junctions
_WINDOWS_MAX_PATH = 259
_CODE_OF = {
    errno.ENOENT: "target_missing",
    errno.ENOTDIR: "target_missing",
    errno.EACCES: "permission_denied",
    errno.EPERM: "permission_denied",
    errno.EROFS: "permission_denied",
    errno.ENOSPC: "no_space",
    getattr(errno, "EDQUOT", errno.ENOSPC): "no_space",
}
_BINARY = getattr(os, "O_BINARY", 0)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
_POSIX = os.name == "posix"


@dataclass(frozen=True)
class Leftover:
    """A temporary file an interrupted write left. It holds approved bytes; a person removes it."""

    name: str
    size: int


def _refuse(code: str, hint: str = "") -> NoReturn:
    raise ConnectorError(code, "not_written", hint) from None


def _not_written(exc: OSError) -> NoReturn:
    _refuse(_CODE_OF.get(exc.errno or 0, "internal"))


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _is_link(info: os.stat_result) -> bool:
    """A symbolic link, or on Windows any reparse point that names another path. A cloud-file
    tag does not carry that bit, so a synchronised folder is not refused for this reason."""
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_reparse_tag", 0) & _NAME_SURROGATE)


def _lineage(path: str) -> list[str]:
    """The path and each of its parents, down from the root."""
    p = Path(path)
    return [str(x) for x in (*reversed(p.parents), p)]


def _identities(path: str) -> set[tuple[int, int]]:
    """Identity of every existing folder or file from the root to `path`."""
    found = set()
    for item in _lineage(path):
        with contextlib.suppress(OSError):
            found.add(_identity(os.stat(item)))
    return found


class FolderConnector:
    kind = "folder"

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        max_write_bytes: int = DEFAULT_WRITE_BYTES,
        forbidden: Iterable[str | os.PathLike[str]] = (),
    ) -> None:
        """`forbidden`: the workspace, database, configuration, secrets and other connectors'
        folders, which this one may not be, contain or be inside of (for a file: contain).
        Raises ConnectorError with a hint and no path; nothing is created."""
        if not 1 <= max_write_bytes <= MAX_WRITE_BYTES:
            raise ValueError(f"max_write_bytes must be 1 to {MAX_WRITE_BYTES}")
        self.max_write_bytes = max_write_bytes
        text = os.fspath(path)
        if text.startswith(("\\\\", "//")) or "\x00" in text:
            _refuse("target_unsafe", "a network or device path is not supported")
        if not text or not os.path.isabs(text) or not Path(text).is_absolute():
            _refuse("target_unsafe", "the folder must be an absolute path")
        self._path = os.path.normpath(text)
        info = self._inspect()
        self._real = os.path.realpath(self._path)
        self._check_place()
        self._check_overlap([os.fspath(p) for p in forbidden])
        self._identity = _identity(info)
        self._handle: int | None = None
        try:
            self._handle = _hold(self._path)
        except OSError as exc:
            _not_written(exc)
        if self._inspect_identity() != self._identity:  # replaced while it was being opened
            self.close()
            _refuse("target_changed")

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None:
            _release(handle)

    # ------------------------------------------------------------------ the contract
    def target(self) -> str:
        return self._real

    def check(self) -> None:
        """The folder is safe and this account can write in it without replacing files: proved
        with an empty temporary file, removed again."""
        self._verify_folder()
        temp = self._new_temp_name()
        probe = temp.removesuffix(".tmp") + "0.tmp"
        try:
            os.close(self._create_temp(temp))
            try:
                self._publish(temp, probe)
                self._unlink(probe)
            finally:
                with contextlib.suppress(FileNotFoundError):
                    self._unlink(temp)
        except OSError as exc:
            _not_written(exc)

    def put(self, write: ApprovedWrite) -> Receipt:
        if len(write.data) > self.max_write_bytes:
            _refuse("too_large")
        if hashlib.sha256(write.data).hexdigest() != write.content_sha256:
            _refuse("internal")
        self._check_name(write.name)
        self._verify_folder()
        temp = self._new_temp_name()
        try:
            present = self._compare(write)
            if present is not None:
                return present
            fd = self._create_temp(temp)
        except OSError as exc:
            _not_written(exc)
        try:
            self._fill(fd, write.data)
            self._publish(temp, write.name)
        except OSError as exc:
            self._drop(temp)
            return self._not_published(write, exc)
        self._drop(temp)  # POSIX: the second name of the same file; Windows: already gone
        try:
            data = self._read_final(write.name)
        except OSError:
            raise ConnectorError("verify_failed", "unknown") from None
        if data != write.data:
            raise ConnectorError("verify_failed", "unknown")
        return Receipt("created")

    def leftovers(self) -> list[Leftover]:
        """Temporary files of interrupted writes. Listed, never removed."""
        found = []
        try:
            with os.scandir(self._path) as items:
                for item in items:
                    if _TEMP.fullmatch(item.name):
                        found.append(Leftover(item.name, item.stat(follow_symlinks=False).st_size))
        except OSError as exc:
            _not_written(exc)
        return sorted(found, key=lambda i: i.name)

    # ------------------------------------------------------------------ the folder
    def _inspect(self) -> os.stat_result:
        """The folder's own status; refused if it, or any parent, is a link or a junction."""
        try:
            for item in _lineage(self._path):
                info = os.lstat(item)
                if _is_link(info):
                    _refuse("target_unsafe", "the path goes through a link or a junction")
        except OSError as exc:
            _not_written(exc)
        if not stat.S_ISDIR(info.st_mode):
            _refuse("target_unsafe", "it is not a folder")
        return info

    def _inspect_identity(self) -> tuple[int, int]:
        return _identity(self._inspect())

    def _check_place(self) -> None:
        if os.path.dirname(self._real) == self._real:
            _refuse("target_unsafe", "the root of a disk cannot be used")
        if self._real.startswith(("\\\\", "//")) or _is_network_drive(self._real):
            _refuse("target_unsafe", "a network folder is not supported")

    def _check_overlap(self, others: list[str]) -> None:
        """By resolved path and by identity, never by the text in the configuration."""
        mine, above = os.path.normcase(self._real), _identities(self._real)
        own = _identity(os.stat(self._real))
        for other in others:
            real = os.path.realpath(other)
            theirs = os.path.normcase(real)
            inside = theirs == mine or theirs.startswith(mine.rstrip(os.sep) + os.sep)
            around = mine.startswith(theirs.rstrip(os.sep) + os.sep)
            if not (inside or around):
                inside = own in _identities(real)
                with contextlib.suppress(OSError):
                    around = _identity(os.stat(real)) in above
            if inside or around:
                _refuse(
                    "target_unsafe",
                    "it overlaps the workspace, the database, a configuration or secrets path, "
                    "or another connector's folder",
                )

    def _verify_folder(self) -> None:
        """Before each write: still there, still no link, still the same folder."""
        if self._inspect_identity() != self._identity:
            _refuse("target_changed", "another folder took its place; restart the server")

    def _check_name(self, name: str) -> None:
        """The engine builds the name; the adapter still trusts nothing."""
        if not _NAME.fullmatch(name) or _RESERVED.fullmatch(name):
            _refuse("target_unsafe")
        if not _POSIX and len(self._path) + 1 + max(len(name), 40) > _WINDOWS_MAX_PATH:
            _refuse("target_unsafe", "the full path is too long for this system")

    # ------------------------------------------------------------------ the file
    def _at(self, name: str) -> tuple[str, dict[str, Any]]:
        """On POSIX names are relative to the open folder; Windows has no such call in Python."""
        if _POSIX and self._handle is not None:
            return name, {"dir_fd": self._handle}
        return os.path.join(self._path, name), {}

    @staticmethod
    def _new_temp_name() -> str:
        return f".magister-{secrets.token_hex(12)}.tmp"

    def _create_temp(self, temp: str) -> int:
        path, at = self._at(temp)
        return os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _BINARY | _NOFOLLOW, 0o644, **at
        )

    def _fill(self, fd: int, data: bytes) -> None:
        with open(fd, "wb", closefd=True) as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())

    def _publish(self, temp: str, name: str) -> None:
        """Give the file its final name without replacing one: FileExistsError if it is taken."""
        source, _ = self._at(temp)
        final, _ = self._at(name)
        if not _POSIX:
            os.rename(source, final)  # on Windows it refuses an existing name
            return
        fd = self._handle
        os.link(source, final, src_dir_fd=fd, dst_dir_fd=fd)
        if fd is not None:
            os.fsync(fd)

    def _unlink(self, name: str) -> None:
        path, at = self._at(name)
        os.unlink(path, **at)

    def _discard(self, temp: str) -> None:
        if _POSIX or os.path.lexists(self._at(temp)[0]):
            self._unlink(temp)

    def _drop(self, temp: str) -> None:
        """Remove this write's own temporary file. A failure leaves a listed leftover."""
        with contextlib.suppress(OSError):
            self._discard(temp)

    def _read_final(self, name: str) -> bytes:
        """The file's bytes, only if it is a regular file reached through no link. Reads one
        byte past the limit, so a larger file never matches."""
        path, at = self._at(name)
        before = os.stat(path, follow_symlinks=False, **at)
        if _is_link(before) or not stat.S_ISREG(before.st_mode):
            raise OSError(errno.EEXIST, "not a regular file")
        fd = os.open(path, os.O_RDONLY | _BINARY | _NOFOLLOW, **at)
        with open(fd, "rb", closefd=True) as file:
            if _identity(os.fstat(file.fileno())) != _identity(before):
                raise OSError(errno.EEXIST, "the file changed")
            return file.read(MAX_WRITE_BYTES + 1)

    def _compare(self, write: ApprovedWrite) -> Receipt | None:
        """None when the name is free. The same bytes are a success, anything else a conflict."""
        path, at = self._at(write.name)
        try:
            os.stat(path, follow_symlinks=False, **at)
        except FileNotFoundError:
            return None
        try:
            same = self._read_final(write.name) == write.data
        except FileNotFoundError:
            return None
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                _refuse("conflict")
            raise
        return Receipt("already_present") if same else _refuse("conflict")

    def _not_published(self, write: ApprovedWrite, exc: OSError) -> Receipt:
        """The file did not get its name, or the system did not say so clearly. Look."""
        try:
            present = self._compare(write)
        except OSError:
            raise ConnectorError("internal", "unknown") from None
        if present is not None:
            return present
        _not_written(exc)


# --------------------------------------------------------------------------- the platform
def _hold(path: str) -> int:
    """Keep the folder open while the server runs. POSIX: a descriptor every name is relative
    to. Windows: a handle without delete sharing, so the folder cannot be renamed or removed."""
    if sys.platform != "win32":
        return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    list_folder, share_read_write, open_existing = 0x1, 0x3, 3
    backup_semantics, open_reparse_point = 0x02000000, 0x00200000
    handle = kernel.CreateFileW(
        path,
        list_folder,
        share_read_write,
        None,
        open_existing,
        backup_semantics | open_reparse_point,
        None,
    )
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return int(handle)


def _release(handle: int) -> None:
    if sys.platform != "win32":
        os.close(handle)
        return
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle(wintypes.HANDLE(handle))


def _is_network_drive(path: str) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    remote = 4
    root = os.path.splitdrive(path)[0] + "\\"
    return bool(ctypes.WinDLL("kernel32").GetDriveTypeW(ctypes.c_wchar_p(root)) == remote)
