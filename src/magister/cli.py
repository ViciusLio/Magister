"""Command line: `magister version`, `audit verify`, `demo`, `serve`, `models` and `costs`.

Demos are not part of the core: installed packs register them in the entry point group
`magister.demos`. Each entry point names a callable `main(argv: list[str]) -> int`.
"""

from __future__ import annotations

import argparse
import importlib
import os
import secrets
import sqlite3
import sys
from collections.abc import Callable, Sequence
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, cast

from . import __version__
from .audit import SqliteAuditStore, run_provenance, verify_records
from .errors import AuditIntegrityError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="magister")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version", help="print the version")
    demo = sub.add_parser("demo", help="run a demo shipped by an installed pack")
    demo.add_argument("name", nargs="?", help="demo name (omit to list the installed demos)")
    demo.add_argument("args", nargs=argparse.REMAINDER, help="arguments passed to the demo")
    serve = sub.add_parser(
        "serve", help="run the Control Room web service (needs the magister[server] extra)"
    )
    serve.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8000, help="port (default 8000)")
    serve.add_argument("--config", help="server config file (YAML): principals, key, origin")
    serve.add_argument("--db", help="SQLite audit database (default: config db or ./magister.db)")
    serve.add_argument(
        "--allow-remote",
        action="store_true",
        help="allow a non-loopback bind, only behind a TLS-terminating reverse proxy",
    )
    serve.add_argument(
        "--demo",
        action="store_true",
        help="demo mode, loopback only: a 'DEMO, not for real use' banner and a panel listing "
        "the demo people (recorded in the audit trail; see docs/demo.md)",
    )
    serve.add_argument(
        "--demo-tokens",
        metavar="FILE",
        help="with --demo: also show each person's token from this JSON file, only those "
        "matching the config's digests (deploy/magister_demo.py writes it)",
    )
    serve.add_argument(
        "--hash-token",
        action="store_true",
        help="print the SHA-256 digest of a token read from standard input "
        "(or of a new random token) for the config, and exit",
    )
    models = sub.add_parser(
        "models", help="real model providers from your models config (see docs/models.md)"
    )
    models.add_argument(
        "--models",
        help="models config (default: $MAGISTER_MODELS or ./magister.models.yaml)",
    )
    models.add_argument(
        "--ledger",
        help="SQLite file where provider spend persists across runs (default: in memory, "
        "this process only); the Control Room uses its --db",
    )
    models_sub = models.add_subparsers(dest="models_command", required=True)
    models_sub.add_parser("list", help="configured providers and whether a key is present")
    check = models_sub.add_parser(
        "check", help="one tiny real call per provider (costs a few tokens; needs magister[live])"
    )
    check.add_argument("--provider", help="check only this provider")
    check.add_argument("--model", help="override the provider's model")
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
    _add_costs_parser(sub)
    args = parser.parse_args(argv)

    if args.command == "version":
        print(__version__)
        return 0
    if args.command == "demo":
        return _demo(args.name, list(args.args))
    if args.command == "serve":
        return _serve(args)
    if args.command == "models":
        return _models(args)
    if args.command == "costs":
        return _costs(args)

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
        try:
            records = store.records(run_id)
            head = verify_records(
                records,
                key=key,
                expect_head=args.expect_head,
                require_sealed=args.require_sealed,
            )
            provenance = run_provenance(records).label()  # ADR 0008
            print(f"OK    {run_id}  {len(records)} records  head {head[:16]}  {provenance}")
        except AuditIntegrityError as exc:
            print(f"FAIL  {run_id}  {exc}")
            status = 2
        except Exception as exc:  # a forged row may hold anything; never abort the other runs
            print(f"FAIL  {run_id}  unreadable audit record ({type(exc).__name__})")
            status = 2
    store.close()
    return status


def _models(args: argparse.Namespace) -> int:
    from .live import ModelRegistry
    from .live.cli import check_models, list_models
    from .live.config import ModelsConfigError

    try:
        ledger: Any = args.ledger
        if ledger and args.models_command == "list":  # a read path: never recover or reserve
            from .live.ledger import SqliteLedgerStore

            ledger = SqliteLedgerStore(ledger, read_only=True)
        registry = ModelRegistry.from_file(args.models, ledger=ledger)
    except ModelsConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        print(f"error: cannot open the spend ledger: {type(exc).__name__}", file=sys.stderr)
        return 2
    try:
        if args.models_command == "list":
            return list_models(registry, sys.stdout)
        try:
            importlib.import_module("httpx")
        except ImportError:
            print("error: real models need: pip install 'magister[live]'", file=sys.stderr)
            return 2
        return check_models(registry, sys.stdout, provider=args.provider, model=args.model)
    finally:
        registry.close()


def _hash_token() -> int:
    from .server.config import MAX_TOKEN_CHARS, MIN_TOKEN_CHARS, hash_token

    if sys.stdin.isatty():
        token = secrets.token_urlsafe(32)
        print("A new random token. Give it to its owner through a safe channel; it is not")
        print("stored anywhere. Put only the digest in the server config.")
        print(f"token:        {token}")
        print(f"token_sha256: {hash_token(token)}")
        return 0
    token = sys.stdin.readline().strip()  # never from argv: it would show in process lists
    if not MIN_TOKEN_CHARS <= len(token) <= MAX_TOKEN_CHARS:
        print(
            f"error: a token must be {MIN_TOKEN_CHARS} to {MAX_TOKEN_CHARS} characters long",
            file=sys.stderr,
        )
        return 2
    print(hash_token(token))
    return 0


def _demo_mode(args: argparse.Namespace, config: Any) -> Any:
    """Demo mode settings, after its loopback-only checks (server/demo.py)."""
    from .server.demo import DemoMode, check_demo, load_demo_tokens

    check_demo(args.host, allow_remote=args.allow_remote, config=config)
    tokens = load_demo_tokens(Path(args.demo_tokens), config) if args.demo_tokens else {}
    return DemoMode(port=args.port, tokens=tokens)


def _serve(args: argparse.Namespace) -> int:
    if args.hash_token:
        return _hash_token()
    from .server.config import ConfigError, check_bind, load_config

    if not args.config:
        print("error: --config FILE is required (see docs/control-room.md)", file=sys.stderr)
        return 2
    if args.demo_tokens and not args.demo:
        print("error: --demo-tokens needs --demo", file=sys.stderr)
        return 2
    try:
        config = load_config(args.config)
        check_bind(args.host, allow_remote=args.allow_remote, config=config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        uvicorn = importlib.import_module("uvicorn")  # the server extra; not a core dependency
        from .server.app import app_from_config
    except ImportError:
        print("error: the server needs: pip install 'magister[server]'", file=sys.stderr)
        return 2
    db = Path(args.db) if args.db else (config.db or Path("magister.db"))
    try:
        demo = _demo_mode(args, config) if args.demo else None
        app = app_from_config(config, db=db, remote=args.allow_remote)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    err = _port_unavailable(args.host, args.port)
    if err:
        print(f"error: {err}", file=sys.stderr)
        return 2
    if demo is not None:
        from .server.demo import enable_demo

        enable_demo(app, demo)
        print("DEMO MODE, not for real use: the page lists the demo people", end="")
        print(" and their tokens." if demo.tokens_shown else ".")
    print(f"Magister Control Room on http://{args.host}:{args.port}  (audit database {db})")
    if config.persist_runs:
        print("Live runs are saved in the database and restored at start (ADR 0013).")
    else:
        print("Run state is held in memory: stopping the server loses live runs (not their audit).")
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        workers=1,  # run state lives in this process
        server_header=False,
        # Behind the TLS proxy, trust its X-Forwarded-* headers (from 127.0.0.1 only, uvicorn's
        # default): remote mode is a remote bind or a non-loopback public origin.
        proxy_headers=args.allow_remote or config.remote,
        log_level="info",
    )
    return 0


def _port_unavailable(host: str, port: int) -> str | None:
    """Bind once before announcing the address: a busy port must not look like a running server."""
    import socket

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    except OSError as exc:
        return f"cannot resolve host {host!r}: {exc}"
    family, kind, proto, _, addr = infos[0]
    probe = socket.socket(family, kind, proto)
    try:
        if os.name != "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as uvicorn does
        probe.bind(addr)
    except OSError as exc:
        if port:
            return f"port {port} is in use: try --port {port + 1}"
        return f"cannot bind {host}:{port}: {exc}"
    finally:
        probe.close()
    return None


# ---------------------------------------------------------------- costs (FinOps)


def _add_costs_parser(sub: Any) -> None:
    from .finops import DIMENSIONS, FORMATS, Thresholds

    costs = sub.add_parser(
        "costs", help="spend and accepted output from audit databases (see docs/finops.md)"
    )
    costs_sub = costs.add_subparsers(dest="costs_command", required=True)
    defaults = Thresholds()
    for name, text in (
        ("report", "spend, usage and outcomes per run, line, station, provider or model"),
        ("recommend", "rule-based, explained advice; nothing is applied"),
    ):
        p = costs_sub.add_parser(name, help=text)
        p.add_argument(
            "--db",
            action="append",
            default=None,
            help="SQLite audit database (repeat for several; default ./magister.db)",
        )
        p.add_argument("--run", help="only this run id")
        p.add_argument("--line", help="only runs of this line")
        p.add_argument("--since", help="only runs started at or after this date (YYYY-MM-DD)")
        p.add_argument("--key-file", help="file with the HMAC key, to also check signatures")
        p.add_argument("--format", choices=FORMATS, default="table", help="output format")
        if name == "report":
            p.add_argument(
                "--by", choices=DIMENSIONS, default="station", help="grouping (default station)"
            )
        else:
            p.add_argument("--min-reviews", type=int, default=defaults.min_reviews)
            p.add_argument("--min-runs", type=int, default=defaults.min_runs)
            p.add_argument(
                "--expensive-usd-per-mtok",
                type=float,
                default=defaults.expensive_usd_per_mtok,
                help="observed blended price (USD per million tokens) that counts as expensive",
            )


def _costs(args: argparse.Namespace) -> int:
    """Exit 0 when every run in scope verified, 2 when one did not (its numbers are left
    out), 1 on bad input."""
    from .finops import (
        Thresholds,
        load_report,
        parse_since,
        recommend,
        render,
        render_recommendations,
    )

    try:
        since = parse_since(args.since) if args.since else None
        key = Path(args.key_file).read_bytes().strip() if args.key_file else None
        report = load_report(
            args.db or ["magister.db"], run=args.run, line=args.line, since=since, key=key
        )
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not report.runs:
        print("no runs found", file=sys.stderr)
        return 1
    if args.costs_command == "report":
        sys.stdout.write(render(report, args.by, args.format))
    else:
        thresholds = Thresholds(
            min_reviews=args.min_reviews,
            min_runs=args.min_runs,
            expensive_usd_per_mtok=args.expensive_usd_per_mtok,
        )
        items = recommend(report, thresholds)
        sys.stdout.write(render_recommendations(report, items, args.format))
    return 2 if report.untrusted or report.unreconciled else 0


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
