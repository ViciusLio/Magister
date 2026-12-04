"""`magister demo sdlc`: ticket SHOP-142 goes from Jira to a pull request under human control.

Offline: simulated model, simulated people, a local copy of a toy repository, and a local
outbox standing in for Bitbucket. Personas:
- careful: rejects the first patch at gate_code (it drops the rounding); the revised patch
  passes the checks and a PR is written to the outbox.
- rubberstamp: approves everything; the broken patch fails the sandbox checks and open_pr
  refuses, so no PR is opened even though every gate was approved.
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
            "review": [
                '```json\n{"verdict": "concerns", "notes": ["Rounding to the cent was removed."]}\n```',
                '```json\n{"verdict": "looks_good", "notes": ["Minimal change, rounding kept."]}\n```',
            ],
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
        if persona == "careful" and gate == "gate_code" and not rejected_code:
            rejected_code = True
            note = "The patch removes rounding to the cent; keep the quantize."
            res.log.append(f"{VALIDATOR.id} rejects at {gate}: {note}")
            engine.decide(
                run, run.pending_gate.id, principal=VALIDATOR, decision=Decision.REJECT, note=note
            )
            continue
        res.log.append(f"{VALIDATOR.id} approves at {gate}")
        engine.decide(
            run, run.pending_gate.id, principal=VALIDATOR, decision=Decision.APPROVE, note="ok"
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
    print("audit chain verified")
    return 0
