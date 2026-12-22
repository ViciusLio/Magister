# ruff: noqa: S101, S603
"""The audit probe: a clean database reports 0 failed chains, a tampered one reports 1."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from magister.audit import SqliteAuditStore

ENTRY = "import sys; from magister.cli import main; sys.exit(main(sys.argv[1:]))"
PROBE = Path(__file__).resolve().parents[1] / "probes" / "audit_verify_probe.py"


def _run(db: Path, out: Path) -> tuple[int, dict[str, float]]:
    code = subprocess.run(
        [sys.executable, str(PROBE), "--db", str(db), "--out", str(out)], check=False
    ).returncode
    series = {}
    for line in out.read_text().splitlines():
        if line and not line.startswith("#"):
            name, value = line.split()
            series[name] = float(value)
    return code, series


def test_probe_clean_then_tampered(tmp_path: Path) -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            ENTRY,
            "demo",
            "pm",
            "--persona",
            "careful",
            "--out",
            str(tmp_path / "d"),
        ],
        check=True,
    )
    db = tmp_path / "d" / "audit.db"
    code, s = _run(db, tmp_path / "ok.prom")
    assert code == 0
    assert s["magister_audit_verification_failed_chains"] == 0
    assert s["magister_audit_verification_chains"] >= 1
    assert s["magister_audit_verification_probe_error"] == 0

    conn = sqlite3.connect(db)
    conn.executescript("DROP TRIGGER audit_no_update;")  # what an attacker with file access can do
    conn.execute("UPDATE audit SET record = replace(record, 'a', 'b') WHERE seq = 1")
    conn.commit()
    conn.close()
    code, s = _run(db, tmp_path / "bad.prom")
    assert code == 2
    assert s["magister_audit_verification_failed_chains"] >= 1


def test_probe_new_install_has_nothing_to_verify(tmp_path: Path) -> None:
    db = tmp_path / "audit.db"
    SqliteAuditStore(db).close()
    code, s = _run(db, tmp_path / "x.prom")
    assert code == 0
    assert s["magister_audit_verification_failed_chains"] == 0
    assert s["magister_audit_verification_probe_error"] == 0


@pytest.mark.parametrize("kind", ["wal", "foreign", "text"])
def test_probe_database_that_cannot_be_read_is_not_a_pass(tmp_path: Path, kind: str) -> None:
    db = tmp_path / "audit.db"
    if kind == "text":
        db.write_text("not a database", encoding="utf-8")
    else:
        if kind == "wal":
            SqliteAuditStore(db).close()
        conn = sqlite3.connect(db)
        conn.execute("PRAGMA journal_mode = WAL" if kind == "wal" else "CREATE TABLE t (x)")
        conn.close()
    code, s = _run(db, tmp_path / "x.prom")
    assert code == 2
    assert s["magister_audit_verification_failed_chains"] >= 1
    assert s["magister_audit_verification_probe_error"] == 1


def test_probe_missing_database_is_not_a_pass(tmp_path: Path) -> None:
    code, s = _run(tmp_path / "nope.db", tmp_path / "x.prom")
    assert code == 2
    assert s["magister_audit_verification_failed_chains"] >= 1
    assert s["magister_audit_verification_probe_error"] == 1
