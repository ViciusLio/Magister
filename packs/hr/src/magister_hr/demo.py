"""`magister demo hr`: a hiring round under human control, offline, in one command.

Synthetic data (English or Italian), a simulated model and simulated people by default; with
`--live`, a real model with your own key, bounded by the line's budget, which covers the
worst case of one real run (the people stay simulated).

- careful: the HR reviewer rejects criterion C5 ("a degree from a top-ranked university"), the
  hiring manager writes the shortlist with reasons and the HR reviewer approves it, the hiring
  manager rejects an interview question about origin. The decision record and the interview
  kit land in the outbox.
- rubberstamp: approves everything without reading. C5 goes through (no check can tell that a
  criterion is not needed for the job), but at gate_shortlist approving the empty form decides
  nothing: `shortlist` refuses, nobody is shortlisted, ranked or rejected, nothing is
  published. Exit code 1, because the run failed.

A REFERENCE IMPLEMENTATION, NOT A COMPLIANT PRODUCT: see packs/hr/README.md.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from magister import (
    Engine,
    LineDef,
    MagisterError,
    Run,
    RunStatus,
    SimClock,
    SqliteAuditStore,
    load_line,
)
from magister.artifacts import CONSUMABLE
from magister.audit import sha256_hex
from magister.engine import INITIAL_KEY
from magister.line import SideEffect
from magister.llm import LLMAdapter
from opentelemetry import trace

from . import generator
from .handlers import Workspace, make_handlers
from .personas import PERSONAS, RECRUITER, Persona, Verdict
from .schemas import Lang
from .script import simulated_model

MAX_DECISIONS = 20
tracer = trace.get_tracer("magister_hr")

DISCLAIMER = (
    "Reference implementation, NOT a compliant product. AI for recruitment is high-risk under "
    "the EU AI Act (Annex III, 4(a)); legal review is needed before any real use."
)


def load_hiring_line() -> LineDef:
    return load_line(str(resources.files("magister_hr") / "hiring_round.line.yaml"))


@dataclass
class Result:
    run: Run
    workspace: Workspace
    root: Path
    store: SqliteAuditStore
    log: list[str] = field(default_factory=list)

    def close(self) -> None:
        self.store.close()

    @property
    def published(self) -> list[Path]:
        if not self.workspace.outbox.exists():
            return []
        return sorted(self.workspace.outbox.iterdir())


def shown_context(run: Run, gate_id: str) -> dict[str, str]:
    """What a gate page shows besides the content under review (ADR 0009): the current
    artifacts the write steps after the gate will read, and the initial data."""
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


def drive(engine: Engine, run: Run, persona: Persona, log: list[str]) -> None:
    for _ in range(MAX_DECISIONS):
        if run.status is not RunStatus.AWAITING_GATE or run.pending_gate is None:
            return
        gate = run.pending_gate.gate_id
        verdict: Verdict | None = persona.review(run)
        if verdict is None:
            log.append(f"nobody decides at {gate}: the run waits (gates never auto-approve)")
            return
        log.append(
            f"{verdict.principal.id} {verdict.decision.value}s at {gate} "
            f"({verdict.reasoning}): {verdict.note}"
        )
        engine.decide(
            run,
            run.pending_gate.id,
            principal=verdict.principal,
            decision=verdict.decision,
            note=verdict.note,
            replacements=verdict.replacements or None,
            seen_sha256=dict(run.pending_gate.content_sha256),
            seen_context_sha256=shown_context(run, gate),
        )


def run_demo(
    persona: str,
    root: Path,
    *,
    lang: Lang = "en",
    seed: int = 7,
    llm: LLMAdapter | None = None,
    budget_usd: float | None = None,
) -> Result:
    if persona not in PERSONAS:
        raise ValueError(f"unknown persona '{persona}'")
    ws = Workspace(incoming=root / "incoming", outbox=root / "outbox")
    data = generator.write(ws.incoming, lang, seed)
    reviewer = PERSONAS[persona]()
    line = load_hiring_line()
    if budget_usd is not None:
        line = LineDef.from_dict({**line.model_dump(), "budget_usd": budget_usd})
    model: LLMAdapter = llm if llm is not None else simulated_model(data)
    simulated = getattr(model, "simulated", False) is True
    store = SqliteAuditStore(root / "audit.db")
    with tracer.start_as_current_span(
        "magister_hr.demo",
        attributes={"magister.persona": persona, "magister.lang": lang, "magister.seed": seed},
    ):
        engine = Engine(
            make_handlers(ws),
            llm=model,
            audit_store=store,
            clock=SimClock(),
            people_simulated=True,  # personas; the model fact follows the adapter (ADR 0008)
            directory={p.id: p for p in (RECRUITER, *reviewer.people)},
        )
        try:
            run = engine.start(
                line,
                triggered_by=RECRUITER,
                initial={"round_id": generator.ROUND_ID, "lang": lang},
                run_id=f"hr-{persona}-{lang}{'' if simulated else '-live'}-seed{seed}",
            )
            result = Result(run=run, workspace=ws, root=root, store=store)
            drive(engine, run, reviewer, result.log)
            run.audit.verify()
        except BaseException:
            store.close()
            raise
    return result


def _budget(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of US dollars") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("a positive, finite number of US dollars")
    return value


def _failures(run: Run) -> list[dict[str, Any]]:
    return [r.data for r in run.audit.records() if r.type == "station.failed"]


def report(res: Result, persona: str) -> None:
    run = res.run
    print(DISCLAIMER)
    print()
    for line in res.log:
        print("·", line)
    repairs = [r for r in run.audit.records() if r.type == "llm.call" and r.data.get("purpose")]
    for r in repairs:
        print(
            f"· the model's answer at {r.data.get('station')} was refused by the schema "
            f"and asked again ({r.data.get('purpose')})"
        )
    print()
    print(f"run {run.id}: {run.status.value}, model cost ${run.cost_usd:.6f}")
    for f in _failures(run):
        print(f"  station {f.get('station')} refused: {f.get('error')}")
    if res.published:
        print("Published to the outbox:")
        for p in res.published:
            print(f"  {p}")
    else:
        print("Nothing published.")
    if persona == "rubberstamp" and run.status is RunStatus.FAILED:
        print(
            "  What held: the line has no way to rank, score or reject anyone (the schemas have\n"
            "  no field for it), and approving the empty shortlist form decides nothing.\n"
            "  What did not: C5, a criterion that is not needed for the job, went through,\n"
            "  because only a person reading it can tell. A rubberstamp is a failure of\n"
            "  oversight (AI Act Art. 14) that the line can expose, not cure."
        )
    print(f"audit chain verified ({len(run.audit.records())} records)")
    print(f"  verify again: magister audit verify --db {res.root / 'audit.db'} --run {run.id}")


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="magister demo hr",
        description="A hiring round (propose-only) with simulated model and people. " + DISCLAIMER,
    )
    ap.add_argument("--persona", choices=sorted(PERSONAS), default="careful")
    ap.add_argument("--lang", choices=["en", "it"], default="en", help="language of the data")
    ap.add_argument("--seed", type=int, default=7, help="seed of the synthetic data")
    ap.add_argument("--workdir", type=Path, help="output folder (default: a new temp folder)")
    live = ap.add_argument_group("live model (real, billed API calls with your own key)")
    live.add_argument("--live", action="store_true", help="use a real model instead of the script")
    live.add_argument("--provider", help="provider name from the models config (with --live)")
    live.add_argument("--model", help="override the provider's model (with --live)")
    live.add_argument(
        "--models", help="models config (default: $MAGISTER_MODELS or ./magister.models.yaml)"
    )
    live.add_argument(
        "--budget-usd",
        type=_budget,
        help="run budget for --live (default: the line's budget, which covers the worst case of "
        "one real run); the provider cap also applies",
    )
    args = ap.parse_args(list(argv) if argv is not None else None)
    if not args.live and (args.provider or args.model or args.models):
        ap.error("--provider, --model and --models need --live")
    if args.live and not args.provider:
        ap.error("--live needs --provider NAME (see: magister models list)")

    adapter = None
    registry = None
    if args.live:
        try:
            from magister.live import ModelRegistry

            registry = ModelRegistry.from_file(args.models)
            adapter = registry.adapter(args.provider, model=args.model)
        except MagisterError as exc:
            if registry is not None:
                registry.close()
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except sqlite3.Error as exc:
            print(f"error: cannot open the spend ledger: {type(exc).__name__}", file=sys.stderr)
            return 2
        print(f"Live model: {adapter.provider} / {adapter.model}. This makes real, billed calls.")
        budget = args.budget_usd or load_hiring_line().budget_usd
        print(f"Run budget: ${budget:.2f} (the line's worst case unless --budget-usd is given).")

    root: Path = args.workdir or Path(tempfile.mkdtemp(prefix="magister-hr-demo-"))
    try:
        res = run_demo(
            args.persona,
            root,
            lang=args.lang,
            seed=args.seed,
            llm=adapter,
            budget_usd=args.budget_usd if adapter is not None else None,  # None: the line's
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if adapter is not None:
            adapter.close()
        if registry is not None:
            registry.close()
    try:
        report(res, args.persona)
    finally:
        res.close()
    if res.run.status is RunStatus.STOPPED:
        print("The Andon stopped the run (budget): a manager must decide whether to go on.")
        return 0
    return 0 if res.run.status is RunStatus.COMPLETED else 1


if __name__ == "__main__":
    raise SystemExit(main())
