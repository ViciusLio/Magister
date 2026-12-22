"""Read-only access to a SQLite audit database, for the commands that only look at it
(`magister audit verify`, `audit anchor`, `costs`).

`SqliteAuditStore` is the writing store: opening it creates the file and the audit table when
they are missing. A command that only reads must not do that, so it uses this reader."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from urllib.parse import quote

from .audit import AuditRecord
from .errors import MagisterError

_MAGIC = b"SQLite format 3\x00"
_SEE = 'see "A database that cannot be read" in docs/audit.md'


class AuditDatabaseError(MagisterError, OSError):
    """The file cannot be read as an audit database. It says nothing about the chains in it."""


def _uri(path: str | Path) -> str:
    """A SQLite URI that always opens read-only. Quoting matters: with a bare `#` or `?` in the
    path SQLite would drop `mode=ro` and create another file. `Path.as_uri` is not used, because
    SQLite refuses its form of a UNC path (`file://server/share`)."""
    full = Path(os.path.abspath(path)).as_posix()
    if not full.startswith("/"):
        full = "/" + full  # C:/dir -> file:///C:/dir ; //server/share -> file:////server/share
    return f"file://{quote(os.fsencode(full), safe='/:')}?mode=ro"


class SqliteAuditReader:
    """An `AuditStore` that reads an existing database and never creates or changes a file.

    A missing file raises `FileNotFoundError`; any other reason not to read it raises
    `AuditDatabaseError`, both with a one-line message. Damage inside a run's rows is left to the
    caller, as with the writing store: it concerns that run only.

    In the process that is writing the database, use its store instead of a second reader: on
    POSIX, closing any handle on the file drops the locks the process holds on it."""

    def __init__(self, path: str | Path, *, lock_timeout_s: float = 5.0) -> None:
        self.path = Path(path)
        if not self.path.is_file():
            raise FileNotFoundError(f"no audit database at {path}")
        self._check_header()
        try:
            self._conn = sqlite3.connect(_uri(path), uri=True, timeout=lock_timeout_s)
        except sqlite3.Error as exc:
            raise self._explain(exc) from exc
        try:
            self._conn.execute("SELECT run_id, seq, record FROM audit LIMIT 0").fetchall()
        except sqlite3.Error as exc:
            self._conn.close()
            raise self._explain(exc) from exc

    def _check_header(self) -> None:
        """Before SQLite opens the file: in WAL mode even a read-only connection creates the
        `-wal` and `-shm` files."""
        with self.path.open("rb") as handle:
            header = handle.read(20)
        if not header.startswith(_MAGIC):
            raise AuditDatabaseError(f"{self.path} is not a SQLite database")
        if 2 in header[18:20]:
            raise AuditDatabaseError(
                f"{self.path} is in WAL mode, which cannot be read without writing next to it; "
                f"work on a copy: {_SEE}"
            )

    def _explain(self, exc: sqlite3.Error) -> AuditDatabaseError:
        text = str(exc).lower()
        if "locked" in text or "busy" in text:
            why = "is locked by another process that is writing; try again"
        elif "readonly" in text:  # a read-only connection may not roll the journal back
            why = f"was left by an interrupted write (its -journal file); work on a copy: {_SEE}"
        elif "no such table" in text or "no such column" in text:
            why = "is a SQLite database without Magister's audit table"
        elif "unable to open" in text:
            why = "cannot be opened; check the permissions of the file and its folder"
        else:
            why = f"cannot be read ({type(exc).__name__}: {exc})"
        return AuditDatabaseError(f"{self.path} {why}")

    def append(self, record: AuditRecord) -> None:
        raise AuditDatabaseError(f"{self.path} is open read-only")

    def records(self, run_id: str) -> list[AuditRecord]:
        try:
            rows = self._conn.execute(
                "SELECT record FROM audit WHERE run_id = ? ORDER BY seq", (run_id,)
            ).fetchall()
        except sqlite3.OperationalError as exc:  # locked or unreachable: not about this run
            raise self._explain(exc) from exc
        return [AuditRecord.from_json(r[0]) for r in rows]

    def run_ids(self) -> list[str]:
        try:
            rows = self._conn.execute(
                "SELECT DISTINCT run_id FROM audit ORDER BY run_id"
            ).fetchall()
        except sqlite3.Error as exc:
            raise self._explain(exc) from exc
        return [r[0] for r in rows]

    def close(self) -> None:
        self._conn.close()
