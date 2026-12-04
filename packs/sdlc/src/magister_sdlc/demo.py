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
"""

from __future__ import annotations

import argparse
import json
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from magister import (
    Decision,
    Engine,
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
from magister.engine import INITIAL_KEY
from magister.line import SideEffect

from .handlers import Workspace, make_handlers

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


def run_demo(persona: str, root: Path) -> Result:
    repo = root / "repo"
    if not repo.exists():
        src = resources.files("magister_sdlc") / "fixture_repo"
        with resources.as_file(src) as p:
            shutil.copytree(p, repo, ignore=shutil.ignore_patterns("__pycache__"))
    ws = Workspace(repo=repo, outbox=root / "bitbucket_outbox")
    line = load_line(str(resources.files("magister_sdlc") / "change_request.line.yaml"))
    engine = Engine(
        make_handlers(ws),
        llm=script(),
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


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="magister demo sdlc")
    ap.add_argument("--persona", choices=["careful", "rubberstamp"], default="careful")
    ap.add_argument("--workdir", type=Path, default=None)
    args = ap.parse_args(argv)
    root = args.workdir or Path(tempfile.mkdtemp(prefix="magister-sdlc-demo-"))
    res = run_demo(args.persona, root)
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
    if args.persona == "rubberstamp":
        print(
            "  What stopped it: the checks ran in a separate process and were judged by the\n"
            "  engine, and open_pr refuses failed checks whatever the gates said. What would not:\n"
            "  the check is not a sandbox, so a malicious patch could cheat from outside the\n"
            "  process; only a person reading the code at gate_code stops that (ADR 0011)."
        )
    print("audit chain verified")
    return 0 if res.run.status is RunStatus.COMPLETED else 1
