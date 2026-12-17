#!/usr/bin/env python3
"""Make a tampered COPY of a demo audit database, to show that verification catches it.

    python deploy/magister_tamper_demo.py demo/careful/audit.db demo/tampered.db
    magister audit verify --db demo/careful/audit.db     # OK
    magister audit verify --db demo/tampered.db          # FAIL

The source is only read. The copy gets one change: the first approval at a gate becomes a
rejection, the kind of edit someone would make to rewrite history. The copy must be a new
file; the script never overwrites anything. For demos only: it removes the copy's
append-only triggers to make the edit, which is exactly what an attacker with write access
to the file could do, and what the hash chain detects.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
from pathlib import Path


def tamper(source: Path, target: Path) -> str:
    """Copy `source` to the new file `target` and change one record there. Returns what was
    changed. Raises SystemExit with a message on any problem."""
    if not source.is_file():
        raise SystemExit(f"error: {source} is not a file")
    if source.resolve() == target.resolve():
        raise SystemExit("error: the copy must be a different file")
    if target.exists():
        raise SystemExit(f"error: {target} already exists; choose a new file")
    shutil.copyfile(source, target)
    conn = sqlite3.connect(target)
    try:
        rows = conn.execute("SELECT run_id, seq, record FROM audit ORDER BY run_id, seq").fetchall()
        for run_id, seq, text in rows:
            record = json.loads(text)
            data = record.get("data") if isinstance(record, dict) else None
            if (
                record.get("type") == "gate.decided"
                and isinstance(data, dict)
                and data.get("decision") == "approve"
            ):
                data["decision"] = "reject"
                conn.execute("DROP TRIGGER IF EXISTS audit_no_update")
                conn.execute(
                    "UPDATE audit SET record = ? WHERE run_id = ? AND seq = ?",
                    (json.dumps(record, separators=(",", ":")), run_id, seq),
                )
                conn.commit()
                gate = data.get("gate", "?")
                return f"run {run_id}, record {seq}: approval at {gate} changed to a rejection"
    finally:
        conn.close()
    target.unlink()
    raise SystemExit("error: no gate approval found to change; run a demo first")


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: magister_tamper_demo.py SOURCE.db NEW_COPY.db", file=sys.stderr)
        return 2
    print("Tampered copy:", tamper(Path(argv[0]), Path(argv[1])))
    print(f"Now run: magister audit verify --db {argv[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
