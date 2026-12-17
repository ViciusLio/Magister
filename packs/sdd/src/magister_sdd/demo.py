"""`magister demo sdd`: feature request SHOP-7 goes from an idea to a published spec and patch,
through requirements, design, tasks and code, each approved by a person.

Offline: simulated model, simulated people, a local copy of a toy repository with Kiro-style
steering files, and a local outbox. Personas:

- careful: approves requirements, design and tasks; at gate_code sees that exactly 50.00 EUR
  still pays shipping and that an empty cart would too, finds no rule for the empty cart in the
  spec and sends the work back to the requirements (spec rework). The requirements gain REQ-2,
  the design, tasks and code are redone and approved again, every acceptance criterion has a
  passing check, the agent's claims are all confirmed, and the spec is published.
- rubberstamp: approves everything at once. The first code charges exactly 50.00 EUR and an
  empty cart. The agent claims both tasks done with passing checks; the check for 50.00 fails,
  and the matrix shows the agent's claim disagreeing with the evidence. The check for the empty
  cart fails too and verifies a criterion the spec does not have, so `publish` refuses even
  though every gate was approved. Exit code 1.

Every decision is bound to what the person was shown: `seen_sha256` for the content under review
and `seen_context_sha256` (ADR 0009) for what the side-effect steps after the gate will read.

`--live` is refused in this version: see `live_refusal`.
"""

from __future__ import annotations

import argparse
import importlib
import json
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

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
from magister.line import LineDef
from magister_sdlc.demo import shown_context

from .handlers import CheckRunner, Workspace, make_handlers

STARTER = Principal.human("marco", Role.MANAGER)
VALIDATOR = Principal.human("giulia", Role.VALIDATOR)

REQUEST = {
    "key": "SHOP-7",
    "title": "Free shipping from 50 EUR",
    "description": (
        "Customers abandon carts because of the 4.90 EUR shipping fee. Ship for free when "
        "the order total is 50.00 EUR or more; keep the fee below that."
    ),
    "allowed_paths": ["shipping.py"],
    "checks": ["check_shipping.py"],
}

REWORK_NOTE = (
    "Two problems. Exactly 50.00 EUR still pays shipping (the code uses > instead of >=). "
    "And an empty cart (total 0.00) would pay 4.90 EUR: the spec has no rule for an empty "
    "cart. Add one to the requirements and carry it through design, tasks and code."
)


def _j(obj: Any) -> str:
    return "```json\n" + json.dumps(obj) + "\n```"


_REQ_1 = {
    "id": "REQ-1",
    "title": "Free shipping threshold",
    "user_story": "As a customer, I want free shipping on larger orders, so that I order more.",
    "criteria": [
        {
            "id": "REQ-1.AC-1",
            "text": "WHEN the order total is below 50.00 EUR, THE checkout SHALL charge a "
            "shipping fee of 4.90 EUR",
        },
        {
            "id": "REQ-1.AC-2",
            "text": "WHEN the order total is 50.00 EUR or more, THE checkout SHALL charge no "
            "shipping fee",
        },
    ],
}
_REQ_2 = {
    "id": "REQ-2",
    "title": "Empty cart",
    "user_story": "As a customer, I want an empty cart to cost nothing, so that totals make sense.",
    "criteria": [
        {
            "id": "REQ-2.AC-1",
            "text": "IF the order total is 0.00 EUR, THEN THE checkout SHALL charge no "
            "shipping fee",
        }
    ],
}
_INTRO = "Shipping fees for the checkout (request SHOP-7)."


def _design(reqs: list[str], risks: list[str]) -> dict[str, Any]:
    return {
        "overview": "Replace the flat fee with a rule on the order total in shipping.py.",
        "components": [
            {
                "name": "Shipping fee rule",
                "responsibility": "Compute the fee from the order total, in EUR, two decimals.",
                "requirements": reqs,
                "files": ["shipping.py"],
            }
        ],
        "data": ["FREE_FROM = Decimal('50.00'); FLAT_FEE = Decimal('4.90')"],
        "interfaces": ["shipping_fee(total: Decimal) -> Decimal, unchanged signature"],
        "risks": risks,
    }


_TASKS_V1 = [
    {
        "id": "T-1",
        "title": "Add the FREE_FROM threshold constant",
        "serves": ["REQ-1.AC-2"],
        "depends_on": [],
        "files": ["shipping.py"],
    },
    {
        "id": "T-2",
        "title": "Charge 0.00 from the threshold and the flat fee below it",
        "serves": ["REQ-1"],
        "depends_on": ["T-1"],
        "files": ["shipping.py"],
    },
]
_TASK_3 = {
    "id": "T-3",
    "title": "Charge nothing for an empty cart",
    "serves": ["REQ-2.AC-1"],
    "depends_on": ["T-2"],
    "files": ["shipping.py"],
}

_HEAD = (
    '"""Shipping fees (SHOP-7)."""\n\nfrom decimal import Decimal\n\n'
    'FLAT_FEE = Decimal("4.90")\nFREE_FROM = Decimal("50.00")\nFREE = Decimal("0.00")\n\n\n'
    "def shipping_fee(total: Decimal) -> Decimal:\n"
)
# v1 has a boundary bug (> instead of >=): the case for exactly 50.00 fails, though the agent
# claims both tasks done with passing checks. The traceability matrix shows the disagreement.
_CODE_V1 = _HEAD + "    if total > FREE_FROM:\n        return FREE\n    return FLAT_FEE\n"
_CODE_V2 = (
    _HEAD + "    if total == 0 or total >= FREE_FROM:\n        return FREE\n    return FLAT_FEE\n"
)


def _claim(task: str, note: str) -> dict[str, Any]:
    return {"task_id": task, "claimed_status": "done", "claimed_checks_passing": True, "note": note}


_CLAIMS_V1 = [_claim("T-1", "Threshold constant added."), _claim("T-2", "Rule done, tested.")]
_CLAIMS_V2 = [
    _claim("T-1", "Threshold constant added."),
    _claim("T-2", "Inclusive threshold."),
    _claim("T-3", "Empty cart is free."),
]


def _code(content: str, why: str, claims: list[dict[str, Any]] | None = None) -> str:
    answer: dict[str, Any] = {
        "changes": [{"path": "shipping.py", "content": content}],
        "rationale": why,
    }
    if claims is not None:
        answer["claims"] = claims
    return _j(answer)


def script_entries() -> dict[str, list[str | When]]:
    """The simulated model's answers per station. Second answers are given only if the
    reviewer's note reached the agent (the `feedback` section of its prompt): the rework is
    shown to depend on the note."""

    def after_rework(answer: str) -> When:
        return When(answer, ["empty cart"], section="feedback")

    return {
        "requirements": [
            _j({"introduction": _INTRO, "requirements": [_REQ_1]}),
            after_rework(_j({"introduction": _INTRO, "requirements": [_REQ_1, _REQ_2]})),
        ],
        "design": [
            _j(_design(["REQ-1"], ["The boundary at exactly 50.00 EUR."])),
            after_rework(
                _j(
                    _design(
                        ["REQ-1", "REQ-2"],
                        ["The boundary at exactly 50.00 EUR.", "An empty cart is free."],
                    )
                )
            ),
        ],
        "tasks": [
            _j({"tasks": _TASKS_V1}),
            after_rework(_j({"tasks": [*_TASKS_V1, _TASK_3]})),
        ],
        "implement": [
            _code(_CODE_V1, "Free shipping from FREE_FROM; flat fee below.", _CLAIMS_V1),
            after_rework(
                _code(_CODE_V2, "Free shipping from FREE_FROM and for an empty cart.", _CLAIMS_V2)
            ),
        ],
    }


def script() -> SimulatedLLM:
    return SimulatedLLM(script_entries())


@dataclass
class Result:
    run: Run
    outbox: Path
    log: list[str] = field(default_factory=list)
    matrices: list[str] = field(default_factory=list)  # what gate_release showed

    @property
    def published(self) -> bool:
        return (self.outbox / str(REQUEST["key"])).is_dir()


def line() -> LineDef:
    return load_line(str(resources.files("magister_sdd") / "sdd_feature.line.yaml"))


def prepare_repo(root: Path) -> Path:
    repo = root / "repo"
    if not repo.exists():
        src = resources.files("magister_sdd") / "fixture_repo"
        with resources.as_file(src) as p:
            shutil.copytree(p, repo, ignore=shutil.ignore_patterns("__pycache__"))
    return repo


def run_demo(persona: str, root: Path, *, check_runner: CheckRunner | None = None) -> Result:
    repo = prepare_repo(root)
    ws = Workspace(repo=repo, outbox=root / "outbox")
    if check_runner is not None:  # tests on hosts without POSIX process groups
        ws = Workspace(repo=repo, outbox=root / "outbox", check_runner=check_runner)
    engine = Engine(
        make_handlers(ws),
        llm=script(),
        audit_store=MemoryAuditStore(),
        clock=SimClock(),
        people_simulated=True,
    )
    run = engine.start(line(), triggered_by=STARTER, initial={"request": REQUEST})
    res = Result(run=run, outbox=ws.outbox)
    reworked = False
    while run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None:
        gate = run.pending_gate.gate_id
        seen = dict(run.pending_gate.content_sha256)
        context = shown_context(run, gate)
        if gate == "gate_release":
            report = [a for a in run.artifacts.current("traceability") if a.name == "report"]
            res.matrices += [str(a.payload) for a in report]
        if persona == "careful" and gate == "gate_code" and not reworked:
            reworked = True
            res.log.append(
                f"{VALIDATOR.id} rejects at {gate} -> back to requirements: {REWORK_NOTE}"
            )
            engine.decide(
                run,
                run.pending_gate.id,
                principal=VALIDATOR,
                decision=Decision.REJECT,
                note=REWORK_NOTE,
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


def live_refusal() -> str:
    """Why `--live` is refused. In this version it always is: a live model writes the code,
    and the checks run that code with the SDLC pack's runner, which is not an isolation
    boundary (ADR 0011). Two things must exist first: the isolated sandbox with a passing
    self-test (work in progress in the SDLC pack), and this pack running its checks through
    it. Only then may `Workspace.live_sandbox_verified` be set."""
    try:
        sandbox = importlib.import_module("magister_sdlc.sandbox")
    except ImportError:
        return (
            "--live is refused: the SDLC pack has no isolated sandbox yet "
            "(magister_sdlc.sandbox), and a live model's code would run on this host with "
            "your user's rights. Run the offline demo, or see ADR 0015 for what is missing."
        )
    if not callable(getattr(sandbox, "self_test", None)):
        return "--live is refused: magister_sdlc.sandbox has no self_test()."
    return (
        "--live is refused: an SDLC sandbox is installed, but this version of the SDD pack "
        "still runs its checks with the in-process-group runner, not through the sandbox. "
        "Routing the checks through it comes first (ADR 0015)."
    )


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="magister demo sdd")
    ap.add_argument("--persona", choices=["careful", "rubberstamp"], default="careful")
    ap.add_argument("--workdir", type=Path, default=None)
    ap.add_argument(
        "--live",
        action="store_true",
        help="use a real model with your key (refused until an isolated sandbox exists)",
    )
    args = ap.parse_args(argv)
    if args.live:
        print(live_refusal())
        return 2
    root = args.workdir or Path(tempfile.mkdtemp(prefix="magister-sdd-demo-"))
    res = run_demo(args.persona, root)
    for entry in res.log:
        print("·", entry)
    for matrix in res.matrices:
        print("\nTraceability matrix shown at gate_release:")
        print("  " + matrix.replace("\n", "\n  "))
    print(f"\nrun {res.run.id}: {res.run.status.value}, cost ${res.run.cost_usd:.6f}")
    if res.published:
        folder = res.outbox / str(REQUEST["key"])
        print(f"Published to {folder}:")
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                print("  " + p.relative_to(folder).as_posix())
    else:
        print("Nothing published.")
    if res.run.status is RunStatus.FAILED:
        for r in res.run.audit.records():
            if r.type == "station.failed":
                print(f"  station {r.data.get('station')} refused: {r.data.get('error')}")
    if args.persona == "rubberstamp":
        print(
            "  What stopped it: publish recomputes the traceability matrix and refuses while a\n"
            "  criterion lacks a passing check or a check traces to nothing, whatever the gates\n"
            "  said. What would not: a check proves only its listed cases, and a patch that\n"
            "  cheats from outside the check process is stopped only by a person at gate_code."
        )
    print("audit chain verified")
    return 0 if res.run.status is RunStatus.COMPLETED else 1
