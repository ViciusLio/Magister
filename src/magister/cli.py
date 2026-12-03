"""Command line: `magister version`, `magister audit verify` and `magister demo`.

Demos are not part of the core: installed packs register them in the entry point group
`magister.demos`. Each entry point names a callable `main(argv: list[str]) -> int`.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Sequence
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, cast

from . import __version__
from .audit import SqliteAuditStore, verify_records
from .errors import AuditIntegrityError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="magister")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version", help="print the version")
    demo = sub.add_parser("demo", help="run a demo shipped by an installed pack")
    demo.add_argument("name", nargs="?", help="demo name (omit to list the installed demos)")
    demo.add_argument("args", nargs=argparse.REMAINDER, help="arguments passed to the demo")
    audit = sub.add_parser("audit", help="audit trail tools").add_subparsers(
        dest="audit_command", required=True
    )
    verify = audit.add_parser("verify", help="verify the hash chain of one or all runs")
    verify.add_argument("--db", required=True, help="path of the SQLite audit database")
    verify.add_argument("--run", help="run id (default: every run in the database)")
    verify.add_argument("--key-file", help="file with the HMAC key used to sign the log")
    verify.add_argument("--expect-head", help="head hash stored outside the database (needs --run)")
    verify.add_argument(
        "--require-sealed", action="store_true", help="fail if a run has no closing record"
    )
    args = parser.parse_args(argv)

    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "demo":
        return _demo(args.name, list(args.args))

    if args.expect_head and not args.run:
        parser.error("--expect-head needs --run")
    key = Path(args.key_file).read_bytes().strip() if args.key_file else None
    store = SqliteAuditStore(args.db)
    run_ids = [args.run] if args.run else store.run_ids()
    if not run_ids:
        print("no runs found", file=sys.stderr)
        return 1
    status = 0
    for run_id in run_ids:
        records = store.records(run_id)
        try:
            head = verify_records(
                records,
                key=key,
                expect_head=args.expect_head,
                require_sealed=args.require_sealed,
            )
            print(f"OK    {run_id}  {len(records)} records  head {head[:16]}")
        except AuditIntegrityError as exc:
            print(f"FAIL  {run_id}  {exc}")
            status = 2
    store.close()
    return status


DEMO_GROUP = "magister.demos"


def _printable(text: str) -> str:
    """Names come from installed metadata: never echo control or ANSI escape characters."""
    return "".join(ch if ch.isprintable() else "?" for ch in text)[:80]


def _owner(ep: Any) -> str:
    dist = getattr(ep, "dist", None)
    name = getattr(dist, "name", None) if dist is not None else None
    return _printable(str(name)) if name else "unknown distribution"


def _demo(name: str | None, argv: list[str]) -> int:
    found: dict[str, list[Any]] = {}
    for ep in entry_points(group=DEMO_GROUP):
        found.setdefault(ep.name, []).append(ep)
    conflicts = {
        n: sorted({_owner(ep) for ep in eps})
        for n, eps in found.items()
        if len({(ep.value, _owner(ep)) for ep in eps}) > 1
    }
    if name is None or name not in found:
        if name is not None:
            print(f"unknown demo '{_printable(name)}'", file=sys.stderr)
        if found:
            listed = [
                _printable(n)
                + (f" (conflict: {', '.join(conflicts[n])})" if n in conflicts else "")
                for n in sorted(found)
            ]
            print("installed demos: " + ", ".join(listed))
        else:
            print(f"no demos installed (packs register them under '{DEMO_GROUP}')")
        return 0 if name is None else 1
    if name in conflicts:
        print(
            f"demo '{_printable(name)}' is registered by more than one distribution: "
            f"{', '.join(conflicts[name])}. Uninstall all but one.",
            file=sys.stderr,
        )
        return 1
    run = cast(Callable[[list[str]], int], found[name][0].load())
    return int(run(argv))


if __name__ == "__main__":
    raise SystemExit(main())
