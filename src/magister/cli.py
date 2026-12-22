"""Command line: `magister version`, `audit verify`, `demo`, `serve`, `models`, `costs`
and `vitals`.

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
from .anchoring import (
    SIGNING_KEY_SECRET,
    AnchoredAuditStore,
    AnchorError,
    Checkpoint,
    CheckpointKey,
    Ed25519Signer,
    SigningUnavailable,
    UncheckedSignatures,
    open_anchor_sink,
    verify_with_anchors,
)
from .audit import run_provenance, verify_records
from .audit_reader import AuditDatabaseError, SqliteAuditReader
from .errors import AuditIntegrityError, MagisterError
from .secrets import FileSecretsProvider, SecretsError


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
    verify.add_argument(
        "--anchors",
        action="append",
        help="anchored checkpoints (a JSON Lines file or a directory, repeatable): fail when "
        "the chain disagrees with them, a run has none, or an anchored run is missing (ADR 0022); "
        "signed checkpoints need --public-key (or --no-signature-check)",
    )
    verify.add_argument(
        "--no-signature-check",
        action="store_true",
        help="accept signed checkpoints without --public-key: the result then trusts the anchor "
        "store alone (otherwise exit status 3)",
    )
    verify.add_argument(
        "--public-key",
        action="append",
        help="Ed25519 public key (PEM or hex) the checkpoints must be signed with; repeat for "
        "rotated keys (needs --anchors and magister[signing])",
    )
    anchor = audit.add_parser(
        "anchor", help="publish a checkpoint of the current head of one or all runs (ADR 0022)"
    )
    anchor.add_argument("--db", required=True, help="path of the SQLite audit database")
    anchor.add_argument(
        "--anchors", required=True, help="anchor: an existing directory, else a JSON Lines file"
    )
    anchor.add_argument("--run", help="run id (default: every run in the database)")
    anchor.add_argument("--key-file", help="HMAC key the chain must verify with before anchoring")
    anchor.add_argument(
        "--secrets-dir",
        help=f"folder holding the Ed25519 private key as the secret {SIGNING_KEY_SECRET} "
        "(PEM or hex seed; mode 600 on POSIX); omit for unsigned checkpoints",
    )
    anchor.add_argument(
        "--allow-unchecked-permissions",
        action="store_true",
        help="where file permissions cannot be checked (Windows), accept --secrets-dir anyway: "
        "you have protected the folder with ACLs (ADR 0021)",
    )
    anchor.add_argument(
        "--first-anchor",
        action="store_true",
        help="allow anchoring a run that has no checkpoint yet: this vouches for the chain as it "
        "is now, whatever happened to it before",
    )
    keygen = audit.add_parser("keygen", help="create an Ed25519 key pair for checkpoints")
    keygen.add_argument(
        "--secrets-dir",
        required=True,
        help=f"existing folder where the private key is written as {SIGNING_KEY_SECRET} (mode 600)",
    )
    keygen.add_argument("--public", required=True, help="new public key file (PEM)")
    _add_costs_parser(sub)
    _add_vitals_parser(sub)
    from . import runline

    runline.add_parsers(sub)  # ADR 0028: run, check, new line
    connectors = sub.add_parser("connectors", help="where approved results are saved (ADR 0031)")
    connectors_check = connectors.add_subparsers(dest="connectors_command", required=True)
    check = connectors_check.add_parser(
        "check", help="test each connector of a server config; writes and removes an empty file"
    )
    check.add_argument("--config", required=True, help="server config file (YAML)")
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
    if args.command == "vitals":
        return _vitals(args)
    if args.command in ("run", "check", "new"):
        return runline.main(args)
    if args.command == "connectors":
        return _connectors_check(args)

    if args.audit_command == "anchor":
        return _audit_anchor(args)
    if args.audit_command == "keygen":
        return _audit_keygen(args)

    if args.expect_head and not args.run:
        parser.error("--expect-head needs --run")
    if args.public_key and not args.anchors:
        parser.error("--public-key needs --anchors (signatures are on anchored checkpoints)")
    loaded = _load_anchors(args)
    if isinstance(loaded, int):
        return loaded
    public_keys, anchored = loaded
    try:
        key = Path(args.key_file).read_bytes().strip() if args.key_file else None
        store = SqliteAuditReader(args.db)
        run_ids = [args.run] if args.run else store.run_ids()
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    status = 0
    unchecked = False
    if anchored is not None and not args.run:
        for run_id in sorted({c.run_id for c in anchored} - set(run_ids)):
            print(f"FAIL  {run_id}  anchored but missing from the database")
            status = 2
    if not run_ids:
        print("no runs found", file=sys.stderr)
        store.close()
        return status or 1
    for run_id in run_ids:
        try:
            records = store.records(run_id)
            if anchored is None:
                head = verify_records(
                    records,
                    key=key,
                    expect_head=args.expect_head,
                    require_sealed=args.require_sealed,
                )
                anchoring = ""
            else:
                report = verify_with_anchors(
                    records,
                    anchored,
                    public_keys=public_keys,
                    key=key,
                    expect_head=args.expect_head,
                    require_sealed=args.require_sealed,
                    run_id=run_id,
                    allow_unchecked_signatures=args.no_signature_check,
                )
                head, anchoring = report.head, f"  {report.label()}"
            provenance = run_provenance(records).label()  # ADR 0008
            print(
                f"OK    {run_id}  {len(records)} records  head {head[:16]}  {provenance}{anchoring}"
            )
        except UncheckedSignatures as exc:
            print(f"FAIL  {run_id}  {exc}: pass --public-key, or --no-signature-check")
            unchecked = True
        except AuditIntegrityError as exc:
            print(f"FAIL  {run_id}  {exc}")
            status = 2
        except AuditDatabaseError as exc:  # the file, not this run: never report tampering
            print(f"error: {exc}", file=sys.stderr)
            store.close()
            return status or 1
        except Exception as exc:  # a forged row may hold anything; never abort the other runs
            print(f"FAIL  {run_id}  unreadable audit record ({type(exc).__name__})")
            status = 2
    store.close()
    return status or (3 if unchecked else 0)  # 2 (tampering) outranks 3 (keys missing)


def _load_anchors(
    args: argparse.Namespace,
) -> int | tuple[list[CheckpointKey] | None, list[Checkpoint] | None]:
    """Public keys and anchored checkpoints for `audit verify`, or an exit status."""
    public_keys: list[CheckpointKey] | None = None
    if args.public_key:
        try:
            public_keys = [CheckpointKey.from_bytes(Path(p).read_bytes()) for p in args.public_key]
        except (SigningUnavailable, AnchorError, OSError) as exc:
            print(f"--public-key: {exc}", file=sys.stderr)
            return 1
    if not args.anchors:
        return public_keys, None
    anchored: list[Checkpoint] = []
    for path in args.anchors:
        if not Path(path).exists():
            print(f"--anchors: {path} does not exist", file=sys.stderr)
            return 1
        try:
            anchored.extend(open_anchor_sink(path).checkpoints(args.run))
        except AnchorError as exc:  # unreadable anchors are a failure, never "no anchors"
            print(f"FAIL  anchors  {exc}")
            return 2
    return public_keys, anchored


def _audit_anchor(args: argparse.Namespace) -> int:
    signer = None
    if args.secrets_dir:
        try:
            signer = Ed25519Signer.from_secrets_provider(
                FileSecretsProvider(
                    args.secrets_dir, allow_unchecked=args.allow_unchecked_permissions
                ),
                SIGNING_KEY_SECRET,
            )
        except (SigningUnavailable, AnchorError, SecretsError) as exc:
            print(f"--secrets-dir: {exc}", file=sys.stderr)
            return 1
    try:
        key = Path(args.key_file).read_bytes().strip() if args.key_file else None
        reader = SqliteAuditReader(args.db)  # the checkpoints go to the anchors, not here
        run_ids = [args.run] if args.run else reader.run_ids()
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    sink = open_anchor_sink(args.anchors)
    store = AnchoredAuditStore(reader, sink, signer=signer)
    status = 0 if run_ids else 1
    for run_id in run_ids:
        try:
            records = store.records(run_id)
            if records and records[0].run_id != run_id:
                raise AuditIntegrityError(
                    f"the records stored as run {run_id} belong to another run"
                )
            # Never anchor a chain that does not verify, nor one its earlier checkpoints disown.
            verify_records(records, key=key)
            earlier = sink.checkpoints(run_id)
            if earlier:
                tail = verify_with_anchors(
                    records,
                    earlier,
                    key=key,
                    run_id=run_id,
                    allow_unanchored_seal=True,
                    allow_unchecked_signatures=True,  # checked by `verify --public-key`
                )
                if tail.unanchored_tail == 0:
                    print(f"ANCHORED  {run_id}  already, seq {tail.anchored_seq}")
                    continue
            elif not args.first_anchor:  # ADR 0022, decision A
                raise AnchorError(
                    "no earlier checkpoint: anchoring now would vouch for the chain as it is now, "
                    "whatever happened to it before; pass --first-anchor to do so"
                )
            cp = store.checkpoint_now(run_id)
            first = (
                "  (first anchor: this vouches for the chain as it is now)" if not earlier else ""
            )
            print(f"ANCHORED  {run_id}  seq {cp.seq}  head {cp.head[:16]}  {cp.alg}{first}")
        except AuditDatabaseError as exc:
            print(f"error: {exc}", file=sys.stderr)
            status = status or 1
            break
        except Exception as exc:
            print(
                f"FAIL  {run_id}  {exc if isinstance(exc, MagisterError) else type(exc).__name__}"
            )
            status = 2
    store.close()
    return status


def _audit_keygen(args: argparse.Namespace) -> int:
    try:
        signer = Ed25519Signer.generate()
    except SigningUnavailable as exc:
        print(exc, file=sys.stderr)
        return 1
    private = str(Path(args.secrets_dir) / SIGNING_KEY_SECRET)
    if not Path(args.secrets_dir).is_dir():
        print(f"--secrets-dir: {args.secrets_dir} is not an existing folder", file=sys.stderr)
        return 1
    for path in (private, args.public):
        if Path(path).exists():
            print(f"refusing to overwrite {path}", file=sys.stderr)
            return 1
    written: list[str] = []
    try:
        for path, data, mode in (
            (private, signer.private_key_pem(), 0o600),
            (args.public, signer.public_key_pem(), 0o644),
        ):
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
            fd = os.open(path, flags, mode)
            written.append(path)
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
    except OSError as exc:
        for path in written:  # never leave half a key pair, least of all a lone private key
            Path(path).unlink(missing_ok=True)
        print(f"cannot write the key pair: {exc.strerror or type(exc).__name__}", file=sys.stderr)
        return 1
    print(f"key id {signer.key_id}: keep {private} secret, publish {args.public}")
    return 0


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
    # Behind the TLS proxy, trust its X-Forwarded-* headers (from 127.0.0.1 only, uvicorn's
    # default): remote mode is a remote bind or a non-loopback public origin. Never with a
    # trusted-header identity (ADR 0021): it must see the proxy's own address.
    proxy_headers = (args.allow_remote or config.remote) and (
        config.identity.provider != "trusted_header"
    )
    try:
        demo = _demo_mode(args, config) if args.demo else None
        app = app_from_config(
            config,
            db=db,
            remote=args.allow_remote,
            bind_host=args.host,
            peer_is_direct=not proxy_headers,
            demo=demo is not None,  # hooks are off in demo mode unless in_demo (ADR 0029)
        )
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
        proxy_headers=proxy_headers,
        log_level="info",
    )
    return 0


def _connectors_check(args: argparse.Namespace) -> int:
    """Exit 0 when every connector can be used, 1 when one cannot, 2 on a bad config. Shows no
    path, and deletes nothing a person has to look at."""
    from .connectors import ConnectorError
    from .connectors.config import ConnectorSetupError, open_connectors
    from .connectors.folder import FolderConnector
    from .server.config import ConfigError, load_config

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not config.connectors:
        print("no connectors in this config: nothing is saved outside Magister")
        return 0
    try:
        found = open_connectors(config.connectors, protected=config.protected_paths())
    except ConnectorSetupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    status = 0
    try:
        for name, connector in found.opened.items():
            entry = config.connectors[name]
            print(f"{name}: OK ({connector.kind}, {entry.label}); lines {', '.join(entry.lines)}")
            left = connector.leftovers() if isinstance(connector, FolderConnector) else []
            for item in left:
                print(
                    f"  leftover of an interrupted write: {item.name} ({item.size} bytes); it may "
                    "hold approved text: look at it and remove it by hand"
                )
    except ConnectorError as exc:
        print(f"error: {exc}", file=sys.stderr)
        status = 1
    finally:
        found.close()
    return status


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


# ---------------------------------------------------------------- vitals (ADR 0032)


def _add_vitals_parser(sub: Any) -> None:
    from .vitals import FORMATS, GROUPS

    p = sub.add_parser(
        "vitals",
        help="read-only vital signs of a line: ends, open runs, gate waits, stops",
        description="Read-only vital signs of a line, from verified audit chains. They describe "
        "the line and do not judge people. Where employees' work is concerned, a legal check "
        "comes before any use (docs/vitals.md).",
    )
    p.add_argument("--db", default="magister.db", help="SQLite audit database")
    p.add_argument("--line", help="only runs of this line")
    p.add_argument(
        "--since", help="only runs started at or after this date (YYYY-MM-DD), and every open run"
    )
    p.add_argument("--runs", choices=GROUPS, default="real", help="which group (default real)")
    p.add_argument("--key-file", help="file with the HMAC key, to also check signatures")
    p.add_argument(
        "--include-small-groups",
        action="store_true",
        help="also show gates decided by few people: their numbers describe those people",
    )
    p.add_argument("--format", choices=FORMATS, default="text", help="output format")


def _vitals(args: argparse.Namespace) -> int:
    """Exit 0 when every chain verified, 2 when one did not (its numbers are left out), 1 on
    bad input."""
    from .finops import parse_since
    from .vitals import measure, render_json, render_text

    try:
        since = parse_since(args.since) if args.since else None
        key = Path(args.key_file).read_bytes().strip() if args.key_file else None
        store = SqliteAuditReader(args.db)
        try:
            signs = measure(
                store,
                line=args.line,
                since=since,
                runs=args.runs,
                key=key,
                include_small_groups=args.include_small_groups,
            )
        finally:
            store.close()
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if signs is None:
        print("no runs found", file=sys.stderr)
        return 1
    text = render_json(signs) if args.format == "json" else render_text(signs)
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"  # an id may not fit a console
    sys.stdout.write(text.encode(encoding, "replace").decode(encoding))
    return 2 if signs["unverified"] else 0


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
