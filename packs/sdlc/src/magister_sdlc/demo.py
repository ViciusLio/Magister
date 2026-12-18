"""`magister demo sdlc`: ticket SHOP-142 goes from Jira to a pull request under human control.

Offline: simulated model, simulated people, a local copy of a toy repository, and a local
outbox standing in for Bitbucket. Personas:
- careful: rejects the first patch at gate_code (it drops the rounding); the revised patch
  passes the checks and a PR is written to the outbox.
- rubberstamp: approves everything; the broken patch fails the checks (run out of the engine's
  process, compared in the engine), and open_pr refuses, so no PR is opened even though every
  gate was approved. The command exits 1 because the run failed.

Every decision is bound to what the person was shown: `seen_sha256` for the content under review
and `seen_context_sha256` (ADR 0009) for what the side-effect steps after the gate will read.

Opt-in (ADR 0014): `--check-user magister-check` runs the checks as that unprivileged OS user
after proving the boundary, and `--live --provider NAME` (which requires `--check-user`) uses
a real model from `magister.models.yaml` with a low budget. The gates, the personas and the
refusals are the same: rubberstamp still cannot open a PR for a failing patch.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from magister import (
    Decision,
    Engine,
    LineDef,
    MagisterError,
    MemoryAuditStore,
    Principal,
    Role,
    Run,
    RunStatus,
    SimClock,
    SimulatedLLM,
    When,
    load_line,
)
from magister.artifacts import CONSUMABLE
from magister.audit import sha256_hex
from magister.budget import WorstCase, default_budget_usd, worst_case
from magister.engine import INITIAL_KEY
from magister.line import SideEffect
from magister.llm import LLMAdapter

from .handlers import Workspace, make_handlers
from .isolation import Boundary, SeparateUser, prove, summary

MAX_LIVE_BUDGET_USD = 1.0  # a live run executes model-written code: keep its spend small
# Upper bound of one request of this demo: its fixture repository is tiny (the largest
# request, with the schema-free system message and a repair, is under 2,000 bytes).
DEMO_PROMPT_BYTES = 12_000
JSON_REPAIRS = 1  # complete_structured's default
CODESPACES_SECRETS = "/workspaces/.codespaces"  # holds the Codespace's tokens, if present

STARTER = Principal.human("marco", Role.MANAGER)
VALIDATOR = Principal.human("giulia", Role.VALIDATOR)

TICKET = {
    "key": "SHOP-142",
    "title": "Orders of exactly 100.00 EUR get no discount",
    "description": "The 10% discount must apply from 100.00 EUR included. Keep cent rounding.",
    "allowed_paths": ["pricing.py"],
    "check_command": "check_pricing.py",
}

_SPEC = """```json
{"summary": "Make the discount threshold inclusive.",
 "acceptance_criteria": ["100.00 -> 90.00", "99.99 unchanged", "results rounded to the cent"],
 "files_to_change": ["pricing.py"]}
```"""

_HEAD = (
    "# SHOP-142: the discount threshold is inclusive.\\n\\nfrom decimal import Decimal\\n\\n"
    'THRESHOLD = Decimal(\\"100.00\\")\\n'
    'RATE = Decimal(\\"0.10\\")\\n\\n\\ndef total_with_discount(amount: Decimal) -> Decimal:\\n'
    "    if amount >= THRESHOLD:\\n"
)
_BROKEN = _HEAD + "        return amount * (1 - RATE)\\n    return amount\\n"
_FIXED = (
    _HEAD + '        return (amount * (1 - RATE)).quantize(Decimal(\\"0.01\\"))\\n'
    "    return amount\\n"
)


def _patch(content: str, why: str) -> str:
    return (
        '```json\n{"changes": [{"path": "pricing.py", "content": "' + content + '"}], '
        f'"rationale": "{why}"}}\n```'
    )


_REVIEW_CONCERNS = (
    '```json\n{"verdict": "concerns", "notes": ["Rounding to the cent was removed."]}\n```'
)
_REVIEW_GOOD = (
    '```json\n{"verdict": "looks_good", "notes": ["Minimal change, rounding kept."]}\n```'
)


def script() -> SimulatedLLM:
    return SimulatedLLM(
        {
            "spec": [_SPEC],
            "patch": [
                _patch(_BROKEN, "Use >= so 100.00 is discounted."),
                When(
                    _patch(
                        _FIXED, "Inclusive threshold; cent rounding kept as the reviewer asked."
                    ),
                    ["rounding"],
                    section="feedback",
                ),
            ],
            "review": [_REVIEW_CONCERNS, _REVIEW_GOOD],
        }
    )


@dataclass
class Result:
    run: Run
    outbox: Path
    log: list[str] = field(default_factory=list)

    @property
    def pr_opened(self) -> bool:
        return (self.outbox / f"{TICKET['key']}.pr.json").exists()


def shown_context(run: Run, gate_id: str) -> dict[str, str]:
    """What a gate page shows besides the content under review (ADR 0009): the current
    artifacts that the write/external steps after the gate will read, and the initial data."""
    line = run.line
    under_review = set(run.pending_gate.artifact_ids) if run.pending_gate else set()
    context = {INITIAL_KEY: sha256_hex(run.initial)}
    for st in line.stations[line.index_of(gate_id) + 1 :]:
        if st.side_effect is SideEffect.READ:
            continue
        for source in st.inputs:
            for artifact in run.artifacts.current(source):
                if artifact.id not in under_review and artifact.status in CONSUMABLE:
                    context[artifact.id] = artifact.content_hash
    return context


def run_demo(
    persona: str,
    root: Path,
    *,
    isolation: Boundary | None = None,
    llm: LLMAdapter | None = None,
    budget_usd: float | None = None,
) -> Result:
    repo = root / "repo"
    if not repo.exists():
        src = resources.files("magister_sdlc") / "fixture_repo"
        with resources.as_file(src) as p:
            shutil.copytree(p, repo, ignore=shutil.ignore_patterns("__pycache__"))
    ws = Workspace(repo=repo, outbox=root / "bitbucket_outbox", isolation=isolation)
    line = line_definition()
    if budget_usd is not None:
        line = LineDef.from_dict({**line.model_dump(), "budget_usd": budget_usd})
    engine = Engine(
        make_handlers(ws),
        llm=llm if llm is not None else script(),
        audit_store=MemoryAuditStore(),
        clock=SimClock(),
        people_simulated=True,
    )
    run = engine.start(line, triggered_by=STARTER, initial={"ticket": TICKET})
    res = Result(run=run, outbox=ws.outbox)
    rejected_code = False
    while run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None:
        gate = run.pending_gate.gate_id
        seen = dict(run.pending_gate.content_sha256)
        context = shown_context(run, gate)
        if persona == "careful" and gate == "gate_code" and not rejected_code:
            rejected_code = True
            note = "The patch removes rounding to the cent; keep the quantize."
            res.log.append(f"{VALIDATOR.id} rejects at {gate}: {note}")
            engine.decide(
                run,
                run.pending_gate.id,
                principal=VALIDATOR,
                decision=Decision.REJECT,
                note=note,
                seen_sha256=seen,
                seen_context_sha256=context,
            )
            continue
        res.log.append(f"{VALIDATOR.id} approves at {gate}")
        engine.decide(
            run,
            run.pending_gate.id,
            principal=VALIDATOR,
            decision=Decision.APPROVE,
            note="ok",
            seen_sha256=seen,
            seen_context_sha256=context,
        )
    run.audit.verify()
    return res


def line_definition() -> LineDef:
    return load_line(str(resources.files("magister_sdlc") / "change_request.line.yaml"))


def live_worst_case(adapter: LLMAdapter, line: LineDef | None = None) -> WorstCase:
    """The worst case of one live run of this demo's line (or `line`) with `adapter`."""
    return worst_case(
        line if line is not None else line_definition(),
        adapter,
        prompt_bytes=DEMO_PROMPT_BYTES,
        json_repairs=JSON_REPAIRS,
    )


def _budget(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of US dollars") from None
    if not math.isfinite(value) or value <= 0 or value > MAX_LIVE_BUDGET_USD:
        raise argparse.ArgumentTypeError("a positive number of US dollars, at most 1")
    return value


def _models_path(given: str | None) -> Path | None:
    try:
        from magister.live import default_models_path
    except ImportError:  # pragma: no cover - the live module is part of the core
        return Path(given) if given else None
    return Path(given) if given else default_models_path()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="magister demo sdlc")
    ap.add_argument("--persona", choices=["careful", "rubberstamp"], default="careful")
    ap.add_argument("--workdir", type=Path, default=None)
    ap.add_argument(
        "--check-user",
        metavar="USER",
        help="run checks as this unprivileged OS user after proving the boundary (Linux, "
        "one-time setup: packs/sdlc/scripts/setup-check-user.sh; ADR 0014)",
    )
    live = ap.add_argument_group("live model (real, billed API calls with your own key)")
    live.add_argument("--live", action="store_true", help="use a real model (needs --check-user)")
    live.add_argument("--provider", help="provider name from the models config (with --live)")
    live.add_argument("--model", help="override the provider's model (with --live)")
    live.add_argument("--models", help="models config (default: ./magister.models.yaml)")
    live.add_argument("--ledger", type=Path, help="SQLite spend ledger (with --live)")
    live.add_argument(
        "--budget-usd",
        type=_budget,
        help="run budget for --live (default: the line's worst case with that model, printed "
        f"at start; at most {MAX_LIVE_BUDGET_USD:g})",
    )
    live.add_argument(
        "--allow-low-budget",
        action="store_true",
        help="accept a --budget-usd below the line's worst case (the run may then stop at "
        "the Andon before it ends)",
    )
    args = ap.parse_args(argv)
    if not args.live and (
        args.provider
        or args.model
        or args.models
        or args.ledger
        or args.budget_usd
        or args.allow_low_budget
    ):
        ap.error("--provider, --model, --models, --ledger and the budget options need --live")
    if args.live and not args.provider:
        ap.error("--live needs --provider NAME (see: magister models list)")
    if args.live and not args.check_user:
        print(
            "error: --live runs model-written code; it needs an isolated check user "
            "(--check-user magister-check, see packs/sdlc/README.md). Refused.",
            file=sys.stderr,
        )
        return 2

    isolation = None
    if args.check_user:
        secret_paths = [CODESPACES_SECRETS]
        models = _models_path(args.models) if args.live else None
        if models is not None:
            secret_paths.append(str(models.resolve()))
        isolation = SeparateUser(
            user=args.check_user,
            secret_paths=tuple(secret_paths),
        )
        proof = prove(isolation)  # before any key is loaded or any call is made
        print("·", summary(proof))
        if proof.get("passed") is not True:
            if args.live:
                print("error: live model refused: the boundary is not proven.", file=sys.stderr)
            else:
                print("error: checks refused: the boundary is not proven.", file=sys.stderr)
            return 2
        if args.live and not proof.get("secrets_probed"):
            print(
                "error: live model refused: no models file was found to probe; a live run "
                "needs the file that holds the key (--models), chmod 600.",
                file=sys.stderr,
            )
            return 2

    adapter = None
    registry = None
    if args.live:
        try:
            from magister.live import ModelRegistry

            registry = ModelRegistry.from_file(args.models, ledger=args.ledger)
            adapter = registry.adapter(args.provider, model=args.model)
        except MagisterError as exc:
            if registry is not None:
                registry.close()
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except sqlite3.Error as exc:
            print(f"error: cannot open the spend ledger: {type(exc).__name__}", file=sys.stderr)
            return 2
        worst = live_worst_case(adapter)
        if args.budget_usd is None:
            args.budget_usd = min(default_budget_usd(worst), MAX_LIVE_BUDGET_USD)
        print(f"Live model: {adapter.provider} / {adapter.model}. This makes real, billed calls.")
        print(f"  {worst.describe()}; run budget ${args.budget_usd:.4f}")
        if args.budget_usd < worst.total_usd and not args.allow_low_budget:
            print(
                "error: the run budget is below the line's worst case (at most "
                f"{MAX_LIVE_BUDGET_USD:g} USD here), so a normal run could stop before it ends: "
                "choose a cheaper model, or pass --allow-low-budget",
                file=sys.stderr,
            )
            adapter.close()
            registry.close()
            return 2

    root = args.workdir or Path(tempfile.mkdtemp(prefix="magister-sdlc-demo-"))
    try:
        res = run_demo(
            args.persona,
            root,
            isolation=isolation,
            llm=adapter,
            budget_usd=args.budget_usd if adapter is not None else None,
        )
    finally:
        if adapter is not None:
            adapter.close()
        if registry is not None:
            registry.close()
    for line in res.log:
        print("·", line)
    print(f"run {res.run.id}: {res.run.status.value}, cost ${res.run.cost_usd:.6f}")
    print("PR opened:" if res.pr_opened else "No PR opened.", res.outbox if res.pr_opened else "")
    if res.pr_opened:
        pr = json.loads((res.outbox / f"{TICKET['key']}.pr.json").read_text())
        print(f"  {pr['title']}  ({pr['source_branch']} -> {pr['destination_branch']})")
    if res.run.status is RunStatus.FAILED:
        failed = [r.data for r in res.run.audit.records() if r.type == "station.failed"]
        for f in failed:
            print(f"  station {f.get('station')} refused: {f.get('error')}")
    if args.persona == "rubberstamp" and isolation is not None:
        print(
            "  What stopped it: the checks ran as a separate OS user and were judged by the\n"
            "  engine, and open_pr refuses failed checks whatever the gates said. The boundary\n"
            "  keeps the patch away from your keys and files; it does not stop a patch from\n"
            "  hard-coding the cases: only a person reading the code at gate_code does (ADR 0014)."
        )
    elif args.persona == "rubberstamp":
        print(
            "  What stopped it: the checks ran in a separate process and were judged by the\n"
            "  engine, and open_pr refuses failed checks whatever the gates said. What would not:\n"
            "  the check is not a sandbox, so a malicious patch could cheat from outside the\n"
            "  process; only a person reading the code at gate_code stops that (ADR 0011)."
        )
    print("audit chain verified")
    return 0 if res.run.status is RunStatus.COMPLETED else 1
