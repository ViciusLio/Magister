#!/usr/bin/env python3
"""First-start setup of the demo stack (deploy/compose.yaml); not part of the library.

`magister-demo serve` prepares the Control Room's config in the data volume, then runs
`magister serve` in its place (exec, same process):

- One token per demo person (anna architect, vera and hugo validators, marco manager) and the
  audit chain's HMAC key are created at the first start and kept in the volume
  (`/data/identities`, mode 600). A token set in `MAGISTER_DEMO_TOKEN_<ID>` (from the local,
  git-ignored `.env`) replaces the generated one. Only SHA-256 digests go into the config.
- The config is rewritten at every start. Without `MAGISTER_DEMO_LIVE_PROVIDER` it has no
  `live_lines`: the server hosts only simulated lines (ADR 0010). With it, `retail_sales_live`
  is opted in for that provider; the key is read by the server from the provider's environment
  variable, never written anywhere by this script.

`magister-demo config` only writes the config and prints the `magister serve` command, for a
run without Docker (`python deploy/magister_demo.py config`, with `MAGISTER_DEMO_DATA` set to a
folder of yours). `magister-demo tokens` prints the tokens to paste in the page. Demo use
only: real deployments hand each token to its owner and keep only the digest
(docs/control-room.md).
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import sys
from pathlib import Path

import yaml

from magister.server.config import MAX_TOKEN_CHARS, MIN_TOKEN_CHARS, hash_token

DATA = Path(os.environ.get("MAGISTER_DEMO_DATA", "/data"))
IDENTITIES = DATA / "identities"
CONFIG = DATA / "config"
PEOPLE = (("anna", "architect"), ("vera", "validator"), ("hugo", "validator"), ("marco", "manager"))
PROVIDER = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
MODEL = re.compile(r"^[!-~]{1,200}$")
# The YAML-only document-triage line (ADR 0028): baked into the image, or next to this script
# in a checkout. Hosted only when the file is there.
EXAMPLES = Path(
    os.environ.get(
        "MAGISTER_DEMO_EXAMPLES",
        "/opt/magister/examples"
        if Path("/opt/magister/examples").is_dir()
        else Path(__file__).resolve().parent.parent / "examples",
    )
)
HOST = "127.0.0.1"  # the server binds loopback only; see deploy/compose.yaml for the port
PORT = "8000"


def _write_private(path: Path, text: str) -> None:
    """Create or replace a file readable only by this user (0600), never through a link."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)


def _budget(name: str, default: float | None) -> float | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise SystemExit(f"error: {name} must be a number of USD") from None
    if not 0 < value <= 1000:  # also refuses NaN and infinity
        raise SystemExit(f"error: {name} must be more than 0 and at most 1000")
    return value


def pace_ms() -> int:
    """MAGISTER_DEMO_PACE_MS: how long each simulated model call really waits in the demo, so
    the audience sees stations work (the DD line's three reviewers at once). 0: no wait."""
    raw = os.environ.get("MAGISTER_DEMO_PACE_MS", "").strip()
    if not raw:
        return 0
    if not raw.isdigit() or int(raw) > 10_000:
        raise SystemExit("error: MAGISTER_DEMO_PACE_MS must be a whole number from 0 to 10000")
    return int(raw)


def stored_tokens() -> dict[str, str]:
    """The generated tokens, created at the first start and kept in the volume."""
    _private_dir(IDENTITIES)
    path = IDENTITIES / "tokens.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        tokens = {str(k): str(v) for k, v in data.items()}
    else:
        tokens = {}
    missing = [pid for pid, _ in PEOPLE if pid not in tokens]
    for pid in missing:
        tokens[pid] = secrets.token_urlsafe(32)
    if missing:
        _write_private(path, json.dumps(tokens, indent=2) + "\n")
        print(f"Demo identities created in {IDENTITIES}. To see the tokens:")
        print("  docker compose exec controlroom magister-demo tokens   (Docker stack)")
        print("  python deploy/magister_demo.py tokens                  (without Docker)")
    return tokens


def effective_tokens() -> dict[str, tuple[str, str]]:
    """Token and its origin per person: `.env` (MAGISTER_DEMO_TOKEN_<ID>) or generated."""
    stored = stored_tokens()
    result: dict[str, tuple[str, str]] = {}
    for pid, _ in PEOPLE:
        name = f"MAGISTER_DEMO_TOKEN_{pid.upper()}"
        given = os.environ.get(name, "").strip()
        if given:
            if not MIN_TOKEN_CHARS <= len(given) <= MAX_TOKEN_CHARS:
                raise SystemExit(
                    f"error: {name} must be {MIN_TOKEN_CHARS} to {MAX_TOKEN_CHARS} characters"
                )
            result[pid] = (given, ".env")
        else:
            result[pid] = (stored[pid], "generated")
    return result


def audit_key() -> Path:
    path = IDENTITIES / "audit.key"
    if not path.exists():
        _write_private(path, secrets.token_hex(32) + "\n")
    return path


def live_config() -> tuple[dict[str, object], dict[str, object] | None]:
    """Server-config entries and models config for the live opt-in, or nothing if it is off."""
    provider = os.environ.get("MAGISTER_DEMO_LIVE_PROVIDER", "").strip()
    if not provider:
        return {}, None
    if not PROVIDER.fullmatch(provider):
        raise SystemExit("error: MAGISTER_DEMO_LIVE_PROVIDER must be a preset name such as groq")
    model = os.environ.get("MAGISTER_DEMO_LIVE_MODEL", "").strip()
    if model and not MODEL.fullmatch(model):
        raise SystemExit("error: MAGISTER_DEMO_LIVE_MODEL has characters a model id cannot have")
    entry: dict[str, object] = {"budget_usd": _budget("MAGISTER_DEMO_PROVIDER_CAP_USD", 1.0)}
    if model:
        entry["model"] = model
    # No prices: Magister then charges every call its cap (docs/models.md), never zero.
    models = {"version": 1, "providers": {provider: entry}}
    line: dict[str, object] = {"provider": provider}
    # Without a run budget the Control Room uses the line's worst case with this model
    # (1.70 USD with no prices) and logs it; a budget below it is refused there.
    budget = _budget("MAGISTER_DEMO_LIVE_BUDGET_USD", None)
    if budget is not None:
        line["budget_usd"] = budget
    if model:
        line["model"] = model
    return {
        "models_config": str(CONFIG / "magister.models.yaml"),
        "live_lines": {"retail_sales_live": line},
    }, models


def yaml_line_files() -> list[dict[str, object]]:
    """The document-triage line, simulated with its scripted answers, when its files exist."""
    folder = EXAMPLES / "document-triage"
    line = folder / "triage.line.yaml"
    if not line.is_file():
        return []
    entry: dict[str, object] = {
        "file": str(line),
        "title": "Document triage (YAML only)",
        "description": "Upload a document; an agent proposes activities and questions, a "
        "person answers and approves, then two fixed workers prepare a brief and a checklist.",
    }
    answers = folder / "triage.answers.yaml"
    if answers.is_file():
        entry["answers"] = str(answers)
    return [entry]


def prepare() -> Path:
    tokens = effective_tokens()
    key = audit_key()
    _private_dir(CONFIG)
    (DATA / "workspaces").mkdir(parents=True, exist_ok=True)
    roles = dict(PEOPLE)
    server: dict[str, object] = {
        "principals": [
            {"id": pid, "role": roles[pid], "token_sha256": hash_token(token)}
            for pid, (token, _) in tokens.items()
        ],
        "audit_key_file": str(key),
        "workspace_dir": str(DATA / "workspaces"),
    }
    if pace_ms():
        server["demo_pace_ms"] = pace_ms()
    line_files = yaml_line_files()
    if line_files:
        server["line_files"] = line_files
    extra, models = live_config()
    server.update(extra)
    models_path = CONFIG / "magister.models.yaml"
    if models is None:
        models_path.unlink(missing_ok=True)
        print("Live models: off. The Control Room hosts only simulated lines (ADR 0010).")
    else:
        _write_private(models_path, yaml.safe_dump(models, sort_keys=False))
        print("Live models: ON for retail_sales_live (managers and architects, with a confirm).")
    path = CONFIG / "server.yaml"
    _write_private(path, yaml.safe_dump(server, sort_keys=False))
    return path


def serve() -> None:
    config = prepare()
    argv = ["magister", "serve", "--config", str(config), "--db", str(DATA / "magister.db")]
    argv += ["--host", HOST, "--port", PORT]
    if os.environ.get("OTEL_TRACES_EXPORTER") or os.environ.get("OTEL_METRICS_EXPORTER"):
        argv.insert(0, "opentelemetry-instrument")  # configures the OTel SDK from OTEL_* vars
    exe = shutil.which(argv[0])
    if exe is None:
        raise SystemExit(f"error: {argv[0]} is not installed in this image")
    sys.stdout.flush()
    os.execv(exe, argv)  # noqa: S606 - fixed program and arguments, no shell


def tokens() -> None:
    roles = dict(PEOPLE)
    print("Demo tokens (paste one in the Control Room page). Demo use only.")
    for pid, (token, origin) in effective_tokens().items():
        print(f"  {pid:<6} {roles[pid]:<10} {token}   ({origin})")


def config() -> None:
    """Only write the config (no Docker needed: Windows, macOS, Linux, Codespaces)."""
    path = prepare()
    print(f"Config: {path}")
    print(f"Start:  magister serve --config {path} --db {DATA / 'magister.db'}")


def main(argv: list[str]) -> int:
    commands = {"serve": serve, "tokens": tokens, "config": config}
    if len(argv) != 1 or argv[0] not in commands:
        print("usage: magister-demo serve|config|tokens", file=sys.stderr)
        return 2
    commands[argv[0]]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
