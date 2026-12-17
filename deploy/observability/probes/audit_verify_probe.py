"""Audit verification probe: runs `magister audit verify` and writes Prometheus text.

Magister has no in-app metric for audit verification yet (docs/observability-production.md,
section 3). This probe makes the "audit verification failures must be 0" SLO measurable today.
Run it from cron or a Kubernetes CronJob every 5-15 minutes and let node_exporter's textfile
collector (or Pushgateway) pick up the output file.

    python audit_verify_probe.py --db /data/audit.db --key-file /run/secrets/audit.key \
        --out /var/lib/node_exporter/textfile/magister_audit.prom

Series written (the names the alert rules read):
    magister_audit_verification_failed_chains   chains that printed FAIL (0 = all good)
    magister_audit_verification_chains          chains checked
    magister_audit_verification_last_run_timestamp_seconds
    magister_audit_verification_probe_error     1 if the verifier itself could not run

A verifier that cannot run is not a pass: probe_error=1 and failed_chains is set to 1 so the
paging alert fires. The probe never prints record contents, only counts.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_ENTRY = "import sys; from magister.cli import main; sys.exit(main(sys.argv[1:]))"


def run_verify(db: str, key_file: str | None, run_id: str | None) -> tuple[int, int, bool]:
    """Return (failed, checked, probe_error)."""
    if not Path(db).is_file():  # opening a missing path would create an empty database
        return 1, 0, True
    cmd = [sys.executable, "-c", _ENTRY, "audit", "verify", "--db", db]
    if key_file:
        cmd += ["--key-file", key_file]
    if run_id:
        cmd += ["--run", run_id]
    try:
        done = subprocess.run(  # noqa: S603  (fixed argv, no shell)
            cmd, capture_output=True, text=True, timeout=600, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return 1, 0, True
    lines = done.stdout.splitlines()
    failed = sum(1 for line in lines if line.startswith("FAIL"))
    checked = sum(1 for line in lines if line.startswith(("OK", "FAIL")))
    if done.returncode == 2 and failed == 0:  # failure without a FAIL line: do not call it a pass
        failed = 1
    if done.returncode not in (0, 1, 2):  # not a verdict: the tool itself broke
        return 1, checked, True
    if done.returncode == 1 and checked == 0:
        # "no runs found" is a valid state for a new install, but a missing database is not
        return 0, 0, False  # a new install: nothing to verify yet
    return failed, checked, False


def render(failed: int, checked: int, probe_error: bool, now: float) -> str:
    return (
        "# HELP magister_audit_verification_failed_chains Audit chains that failed verification.\n"
        "# TYPE magister_audit_verification_failed_chains gauge\n"
        f"magister_audit_verification_failed_chains {failed}\n"
        "# HELP magister_audit_verification_chains Audit chains checked in the last run.\n"
        "# TYPE magister_audit_verification_chains gauge\n"
        f"magister_audit_verification_chains {checked}\n"
        "# HELP magister_audit_verification_last_run_timestamp_seconds Unix time of the last run.\n"
        "# TYPE magister_audit_verification_last_run_timestamp_seconds gauge\n"
        f"magister_audit_verification_last_run_timestamp_seconds {int(now)}\n"
        "# HELP magister_audit_verification_probe_error 1 if the verifier could not run.\n"
        "# TYPE magister_audit_verification_probe_error gauge\n"
        f"magister_audit_verification_probe_error {1 if probe_error else 0}\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", required=True)
    parser.add_argument("--key-file")
    parser.add_argument("--run", help="verify one run only")
    parser.add_argument("--out", required=True, help="Prometheus text file to write")
    args = parser.parse_args(argv)
    failed, checked, probe_error = run_verify(args.db, args.key_file, args.run)
    text = render(failed, checked, probe_error, time.time())
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=out.name, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, out)  # atomic: a scraper never reads half a file
    return 0 if failed == 0 and not probe_error else 2


if __name__ == "__main__":
    raise SystemExit(main())
