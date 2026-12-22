"""Commands that only read an audit database never create or change a file (ADR 0032, decision 1).

Most tests go through the command line, so they also run, and fail, on the code before the
reader existed."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from magister import SqliteAuditStore, verify_records
from magister.audit import AuditLog
from magister.audit_reader import AuditDatabaseError, SqliteAuditReader
from magister.cli import main

Command = Callable[[Path], list[str]]


def _anchor(db: Path) -> list[str]:
    anchors = str(db.parent.parent / "anchors.jsonl")
    return ["audit", "anchor", "--db", str(db), "--anchors", anchors, "--first-anchor"]


COMMANDS: dict[str, Command] = {
    "verify": lambda db: ["audit", "verify", "--db", str(db)],
    "report": lambda db: ["costs", "report", "--db", str(db)],
    "recommend": lambda db: ["costs", "recommend", "--db", str(db)],
    "anchor": _anchor,
}
every_command = pytest.mark.parametrize("command", COMMANDS.values(), ids=COMMANDS)

# The command docs/audit.md gives to repair a copy.
REPAIR = (
    "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); "
    "print(c.execute('PRAGMA journal_mode=DELETE').fetchone(), "
    "c.execute('SELECT count(*) FROM audit').fetchone())"
)


def audit_db(path: Path, runs: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    store = SqliteAuditStore(path)
    for n in range(runs):
        log = AuditLog(f"r{n}", store)
        log.append("run.started", "ann", line="demo")
        log.append("run.completed", "magister", status="completed", cost_usd=0.0)
    store.close()
    return path


def snapshot(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def refused(argv: list[str], capsys: pytest.CaptureFixture[str], *words: str) -> None:
    """Exit 1, nothing on stdout, one line on stderr."""
    assert main(argv) == 1
    out, err = capsys.readouterr()
    assert out == "" and err.startswith("error: ") and err.count("\n") == 1, err
    for word in words:
        assert word in err


# --------------------------------------------------------------------- not an audit database


@every_command
def test_a_missing_key_file_is_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: Command
) -> None:
    db = audit_db(tmp_path / "d" / "audit.db")
    refused([*command(db), "--key-file", str(tmp_path / "none.key")], capsys, "none.key")


@every_command
def test_a_missing_file_is_refused_and_not_created(
    command: Command, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "d"
    folder.mkdir()
    refused(command(folder / "none.db"), capsys, "no audit database at", "none.db")
    assert snapshot(tmp_path) == {}


@every_command
@pytest.mark.parametrize("kind", ["foreign", "text", "empty"])
def test_another_file_is_refused_and_not_changed(
    command: Command, kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "d" / "other.db"
    path.parent.mkdir()
    if kind == "foreign":
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE notes (x)")
        conn.commit()
        conn.close()
    else:
        path.write_text("not a database " * 100 if kind == "text" else "", encoding="utf-8")
    before = snapshot(tmp_path)
    words = "without Magister's audit table" if kind == "foreign" else "is not a SQLite database"
    refused(command(path), capsys, words)
    assert snapshot(tmp_path) == before


def test_a_folder_is_refused(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    refused(COMMANDS["verify"](tmp_path), capsys, "no audit database at")


# ------------------------------------------------------------------------- reading


@every_command
@pytest.mark.parametrize(
    "name",
    [
        "plain.db",
        "a#b.db",
        "a%23b.db",
        "a b.db",
        "è;&=.db",
        pytest.param(
            "a?mode=rwc.db",
            marks=pytest.mark.skipif(os.name == "nt", reason="not a file name on Windows"),
        ),
    ],
)
def test_reading_changes_nothing_whatever_the_path(
    command: Command, name: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "x#y z"
    db = audit_db(folder / name)
    before = snapshot(folder)
    assert main(command(db)) == 0
    assert capsys.readouterr().err == ""
    assert snapshot(folder) == before


@pytest.mark.skipif(os.name != "nt", reason="UNC paths are a Windows form")
def test_a_unc_path_is_read(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = audit_db(tmp_path / "d" / "a#b.db").resolve()
    unc = Path(rf"\\localhost\{db.drive[0]}$" + str(db)[2:])
    if not unc.is_file():
        pytest.skip("the administrative share is not reachable")
    assert main(["audit", "verify", "--db", str(unc)]) == 0
    assert capsys.readouterr().out.count("OK") == 2
    refused(COMMANDS["verify"](unc.with_name("none.db")), capsys, "no audit database at")


def test_a_write_through_the_reader_fails(tmp_path: Path) -> None:
    db = audit_db(tmp_path / "a.db")
    before = snapshot(tmp_path)
    reader = SqliteAuditReader(db)
    records = reader.records("r0")
    assert reader.run_ids() == ["r0", "r1"] and verify_records(records)
    with pytest.raises(AuditDatabaseError, match="read-only"):
        reader.append(records[0])
    for sql in (
        "INSERT INTO audit VALUES ('x', 0, '{}')",
        "CREATE TABLE t (x)",
        "DROP TABLE audit",
    ):
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader._conn.execute(sql)
    reader.close()
    assert snapshot(tmp_path) == before


def test_the_reader_returns_what_the_store_returns(tmp_path: Path) -> None:
    db = audit_db(tmp_path / "a.db", runs=3)
    store, reader = SqliteAuditStore(db), SqliteAuditReader(db)
    assert reader.run_ids() == store.run_ids()
    assert [reader.records(r) for r in reader.run_ids()] == [
        store.records(r) for r in store.run_ids()
    ]
    assert reader.records("none") == store.records("none") == []
    store.close()
    reader.close()


def test_reading_while_another_process_writes(tmp_path: Path) -> None:
    db = audit_db(tmp_path / "a.db")
    writer = (
        "import sys, time\n"
        "from magister.audit import AuditLog, SqliteAuditStore\n"
        "store = SqliteAuditStore(sys.argv[1]); end = time.monotonic() + 3; n = 0\n"
        "while time.monotonic() < end:\n"
        "    log = AuditLog(f'w{n}', store); n += 1\n"
        "    log.append('run.started', 'ann', line='demo')\n"
        "    log.append('run.completed', 'magister', status='completed', cost_usd=0.0)\n"
        "store.close(); print(n)\n"
    )
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", writer, str(db)], stdout=subprocess.PIPE, text=True
    )
    reads = 0
    while process.poll() is None:
        reader = SqliteAuditReader(db, lock_timeout_s=30)
        for run_id in reader.run_ids()[-3:]:
            assert verify_records(reader.records(run_id))
            reads += 1
        reader.close()
        time.sleep(0.01)
    out, _ = process.communicate()
    assert process.returncode == 0 and int(out) > 0 and reads > 0
    reader = SqliteAuditReader(db)
    assert len(reader.run_ids()) == 2 + int(out)
    reader.close()


# ----------------------------------------------------------- locked, interrupted, WAL


def test_a_locked_database_is_said_to_be_locked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    db = audit_db(tmp_path / "a.db")
    connect = sqlite3.connect
    lock = connect(db, isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: connect(*a, **{**k, "timeout": 0.1}))
    for command in COMMANDS.values():
        refused(command(db), capsys, "is locked")
    lock.execute("ROLLBACK")
    lock.close()
    assert main(["audit", "verify", "--db", str(db)]) == 0


@pytest.mark.parametrize("command", ["verify", "report", "anchor"])
def test_a_lock_between_two_runs_is_not_reported_as_tampering(
    command: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = audit_db(tmp_path / "a.db")
    lock = sqlite3.connect(db, isolation_level=None)
    original = SqliteAuditReader.run_ids

    def then_lock(self: SqliteAuditReader) -> list[str]:
        ids = original(self)
        self._conn.execute("PRAGMA busy_timeout = 50")
        lock.execute("BEGIN EXCLUSIVE")
        return ids

    monkeypatch.setattr(SqliteAuditReader, "run_ids", then_lock)
    refused(COMMANDS[command](db), capsys, "is locked")
    lock.close()


def _repair(copy: Path) -> None:
    subprocess.run(  # noqa: S603
        [sys.executable, "-c", REPAIR, str(copy)], check=True, capture_output=True
    )


def test_a_database_left_by_a_crash_is_explained_and_its_copy_verifies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = audit_db(tmp_path / "live" / "a.db")
    crash = (
        "import os, sqlite3, sys\n"
        "c = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
        "c.execute('PRAGMA cache_size = 1'); c.execute('BEGIN IMMEDIATE')\n"
        "for n in range(500):\n"
        "    c.execute('INSERT INTO audit VALUES (?, 0, ?)', (f'x{n}', 'y' * 900))\n"
        "os._exit(0)\n"
    )
    subprocess.run([sys.executable, "-c", crash, str(db)], check=True)  # noqa: S603
    before = snapshot(db.parent)
    assert set(before) == {"a.db", "a.db-journal"}
    for command in COMMANDS.values():
        refused(command(db), capsys, "interrupted write", "work on a copy", "docs/audit.md")
    assert snapshot(db.parent) == before  # the evidence is as the crash left it

    copy = tmp_path / "copy"
    copy.mkdir()
    for name, data in before.items():
        (copy / name).write_bytes(data)
    _repair(copy / "a.db")
    assert main(["audit", "verify", "--db", str(copy / "a.db")]) == 0
    assert capsys.readouterr().out.count("OK") == 2


def test_a_wal_database_is_refused_without_side_files_and_its_copy_verifies(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = audit_db(tmp_path / "live" / "a.db")
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode = WAL").fetchone()
    conn.close()
    before = snapshot(db.parent)
    assert set(before) == {"a.db"}
    for command in COMMANDS.values():
        refused(command(db), capsys, "WAL mode", "work on a copy")
    assert snapshot(db.parent) == before

    copy = tmp_path / "copy.db"
    copy.write_bytes(before["a.db"])
    _repair(copy)
    assert main(["audit", "verify", "--db", str(copy)]) == 0


def test_a_damaged_page_is_an_error_not_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = audit_db(tmp_path / "d" / "a.db")
    data = bytearray(db.read_bytes())
    data[100:4096] = b"\xff" * 3996  # the schema page
    db.write_bytes(data)
    for command in COMMANDS.values():
        refused(command(db), capsys, "cannot be read")
