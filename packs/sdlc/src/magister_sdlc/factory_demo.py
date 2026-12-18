"""`magister demo factory`: the flagship line `orchestrated_change`, "the factory that built
Magister" (ADR 0025, docs/usecases/factory-that-built-magister.md).

Offline: simulated model, simulated people, a local copy of a toy repository and a local
outbox standing in for Bitbucket. A deterministic master plans four rounds; the workers of each
round run in parallel; a supervisor checks every wave; Giulia approves every plan, Ada (the
Architect) approves the whole change at `gate_architect` after opening every artifact, and
Giulia releases it. Nothing runs model-written code: the tests are proposed in the pull request.

Personas:
- careful: Ada opens every artifact before she approves.
- rubberstamp: Ada opens nothing; the audit records every artifact as `unopened`.
"""

from __future__ import annotations

import argparse
import shutil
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
    MemoryAuditStore,
    Principal,
    Role,
    Run,
    RunStatus,
    SimClock,
    load_line,
)

from .demo import shown_context
from .factory import FactoryWorkspace, make_factory_handlers
from .factory_script import TICKET, simulated_model

STARTER = Principal.human("marco", Role.MANAGER)
VALIDATOR = Principal.human("giulia", Role.VALIDATOR)
ARCHITECT = Principal.human("ada", Role.ARCHITECT)
END_GATE = "gate_architect"


def load_factory_line() -> LineDef:
    return load_line(str(resources.files("magister_sdlc") / "orchestrated_change.line.yaml"))


def copy_repo(root: Path) -> FactoryWorkspace:
    """A fresh copy of the toy repository and an empty outbox under `root`."""
    repo = root / "repo"
    src = resources.files("magister_sdlc") / "factory_repo"
    shutil.copytree(str(src), repo, ignore=shutil.ignore_patterns("__pycache__"))
    return FactoryWorkspace(repo=repo, outbox=root / "bitbucket_outbox")


@dataclass
class Result:
    run: Run
    outbox: Path
    log: list[str] = field(default_factory=list)

    @property
    def pr_opened(self) -> bool:
        return (self.outbox / f"{TICKET['key']}.pr.json").exists()


def _who(gate_id: str) -> Principal:
    return ARCHITECT if gate_id == END_GATE else VALIDATOR


def decide_all(engine: Engine, run: Run, persona: str, log: list[str]) -> None:
    """Approve every gate: plans and the release by Giulia, the change by Ada."""
    while run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None:
        gate = run.pending_gate
        who = _who(gate.gate_id)
        internal = gate.gate_id not in {s.id for s in run.line.stations}
        context = None if internal else shown_context(run, gate.gate_id)
        opened = None
        if gate.closure:
            opened = (
                list(dict.fromkeys([*gate.artifact_ids, *gate.closure]))
                if persona == "careful"
                else []
            )
        what = gate.gate_id
        if internal:
            plan = run.artifacts.get(gate.artifact_ids[0]).payload
            kinds = [t["kind"] for t in plan.get("tasks", [])]
            what = f"{gate.gate_id} ({', '.join(kinds)})"
        elif gate.closure:
            n_open = len(opened or [])
            what = f"{gate.gate_id} (bundle + {len(gate.closure)} messages, opened {n_open})"
        log.append(f"{who.id} approves {what}")
        engine.decide(
            run,
            gate.id,
            principal=who,
            decision=Decision.APPROVE,
            note="ok",
            seen_sha256=dict(gate.content_sha256),
            seen_context_sha256=context,
            opened=opened,
        )


def run_demo(persona: str, root: Path) -> Result:
    ws = copy_repo(root)
    engine = Engine(
        make_factory_handlers(ws),
        audit_store=MemoryAuditStore(),
        llm=simulated_model(),
        clock=SimClock(),
        simulated=True,
    )
    run = engine.start(
        load_factory_line(),
        triggered_by=STARTER,
        initial={"ticket": TICKET},
        run_id=f"factory-{persona}",  # a fixed id: the rehearsal's chain is reproducible
    )
    res = Result(run=run, outbox=ws.outbox)
    decide_all(engine, run, persona, res.log)
    run.audit.verify()
    return res


def waves(run: Run) -> list[str]:
    """One line per round: the tasks of its wave, from the audit records."""
    out = []
    for r in run.audit.records():
        if r.type == "parallel.started" and isinstance(r.data.get("tasks"), list):
            kinds = []
            for tid in r.data["tasks"]:
                kinds.append(tid)
            out.append(f"{r.data['group']}: {len(kinds)} workers at once ({', '.join(kinds)})")
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="magister demo factory")
    ap.add_argument("--persona", choices=["careful", "rubberstamp"], default="careful")
    ap.add_argument("--workdir", type=Path, default=None)
    args = ap.parse_args(argv)
    root = args.workdir or Path(tempfile.mkdtemp(prefix="magister-factory-"))
    root.mkdir(parents=True, exist_ok=True)
    res = run_demo(args.persona, root)
    print(f"run {res.run.id}  orchestrated_change  status {res.run.status.value}")
    for line in res.log:
        print(f"  {line}")
    for line in waves(res.run):
        print(f"  {line}")
    unopened = [
        r.data.get("unopened") for r in res.run.audit.records()
        if r.type == "gate.decided" and "unopened" in r.data
    ]  # fmt: skip
    if unopened:
        print(f"  unopened at {END_GATE}: {len(unopened[-1] or [])}")
    where = "proposal written to " + str(res.outbox) if res.pr_opened else "none"
    print(f"  pull request: {where} (no real pull request is opened)")
    print("  tests: written by the workers, NOT RUN by this line (sandbox run: follow-up, Linux)")
    return 0 if res.run.status is RunStatus.COMPLETED else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
