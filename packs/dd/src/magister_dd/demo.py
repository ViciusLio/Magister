"""`magister demo dd`: three reviewer agents working at the same time, under human control.

A synthetic vendor dossier, a simulated model and simulated people by default; with `--live`,
real models with your own key (legal and financial on the `large` tier, the others on `small`),
bounded by the line's worst case (ADR 0024); the people stay simulated.

- careful: the validator reads the three reviews side by side and rejects them with a note (the
  financial review misses a provision for a claim the legal review cites; a technical finding
  cites a page that does not exist). The three reviewers run again, at the same time, with the
  note. The report is filed.
- rubberstamp: approves everything. The citation check stops the line: nothing is filed.
- `--chaos`: a cost spike on the financial reviewer's second call. The automatic Andon stops all
  three branches at their next check; the manager releases it with extra budget and only the
  reviewers that had not finished run again.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from pathlib import Path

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
from magister.audit import AuditRecord
from magister.llm import LLMAdapter
from opentelemetry import trace

from . import dossier
from .budget import LIVE_BUDGET_USD, MAX_LIVE_BUDGET_USD, station_bounds, worst_case
from .handlers import Workspace, make_handlers
from .personas import PERSONAS, PROCUREMENT, Persona
from .script import simulated_model

MAX_DECISIONS = 20
EXTRA_BUDGET_USD = 1.0  # what the manager grants when the chaos spike stops the run
LIVE_JSON_REPAIRS = 1
EXIT_STOPPED = 3
tracer = trace.get_tracer("magister_dd")


def load_dd_line() -> LineDef:
    return load_line(str(resources.files("magister_dd") / "vendor_due_diligence.line.yaml"))


def load_evaluated_line() -> LineDef:
    """The same line with the automatic citation check before gate_reviews (ADR 0027)."""
    return load_line(
        str(resources.files("magister_dd") / "vendor_due_diligence_evaluated.line.yaml")
    )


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
    def filed(self) -> list[Path]:
        if not self.workspace.outbox.exists():
            return []
        return sorted(self.workspace.outbox.iterdir())


def drive(engine: Engine, run: Run, persona: Persona, log: list[str], *, release: bool) -> None:
    """Decide at every gate as the persona would; release a budget stop once (the manager)."""
    released = False
    for _ in range(MAX_DECISIONS):
        if run.status is RunStatus.STOPPED and run.andon is not None:
            if not release or released or run.andon.reason != "budget_exceeded":
                log.append(f"the Andon stopped the run ({run.andon.reason}); nobody releases it")
                return
            released = True
            log.append(
                f"{PROCUREMENT.id} releases the budget Andon with ${EXTRA_BUDGET_USD:.2f} more: "
                "only the reviewers that had not finished run again"
            )
            engine.release_andon(
                run, PROCUREMENT, "cost spike checked", extra_budget_usd=EXTRA_BUDGET_USD
            )
            continue
        if run.status is not RunStatus.AWAITING_GATE or run.pending_gate is None:
            return
        gate = run.pending_gate.gate_id
        verdict = persona.review(run)
        if verdict is None:
            log.append(f"nobody decides at {gate}: the run waits (gates never auto-approve)")
            return
        note = f": {verdict.note}" if verdict.note else ""
        log.append(f"{verdict.principal.id} {verdict.decision.value}s at {gate} "
                   f"({verdict.reasoning}){note}")  # fmt: skip
        engine.decide(
            run,
            run.pending_gate.id,
            principal=verdict.principal,
            decision=verdict.decision,
            note=verdict.note,
            seen_sha256=dict(run.pending_gate.content_sha256),
        )


def run_demo(
    persona: str,
    root: Path,
    *,
    chaos: bool = False,
    llm: LLMAdapter | None = None,
    budget_usd: float | None = None,
    json_repairs: int = 1,
) -> Result:
    if persona not in PERSONAS:
        raise ValueError(f"unknown persona '{persona}'")
    if chaos and llm is not None:
        raise ValueError("--chaos is a rehearsal: it needs the simulated model")
    ws = Workspace(incoming=root / "incoming", outbox=root / "outbox")
    dossier.write(ws.incoming)
    reviewer = PERSONAS[persona]()
    line = load_dd_line()
    if budget_usd is not None:
        line = LineDef.from_dict({**line.model_dump(), "budget_usd": budget_usd})
    model: LLMAdapter = llm if llm is not None else simulated_model(chaos=chaos)
    simulated = getattr(model, "simulated", False) is True
    store = SqliteAuditStore(root / "audit.db")
    with tracer.start_as_current_span(
        "magister_dd.demo", attributes={"magister.persona": persona, "magister.chaos": chaos}
    ):
        engine = Engine(
            make_handlers(ws, json_repairs=json_repairs),
            llm=model,
            audit_store=store,
            clock=SimClock(),
            people_simulated=True,  # personas; the model fact follows the adapter (ADR 0008)
            directory={p.id: p for p in (PROCUREMENT, *reviewer.people)},
        )
        try:
            run = engine.start(
                line,
                triggered_by=PROCUREMENT,
                initial={"dossier_id": dossier.DOSSIER_ID},
                run_id=f"dd-{persona}{'-chaos' if chaos else ''}{'' if simulated else '-live'}",
                # ADR 0016, question 9: a real model needs the per-station table
                station_bounds=None if simulated else station_bounds(line, model, json_repairs),
            )
            result = Result(run=run, workspace=ws, root=root, store=store)
            drive(engine, run, reviewer, result.log, release=chaos)
            run.audit.verify()
        except BaseException:
            store.close()
            raise
    return result


# ------------------------------------------------------------------------------- report
def lanes(records: Sequence[AuditRecord]) -> list[list[str]]:
    """The parallel steps of a chain as lanes (ADR 0016, section 4): for each step, one line
    per branch with its start, its end and its model calls. Overlapping intervals are what
    show that the agents worked at the same time."""
    steps: list[list[str]] = []
    current: dict[str, dict[str, object]] | None = None
    for r in records:
        station = str(r.data.get("station", ""))
        if r.type == "parallel.started":
            current = {s: {"calls": 0, "cost": 0.0} for s in r.data["stations"]}
            group = r.data["group"]
            steps.append([f"parallel step '{group}' ({len(current)} agents)"])
        elif current is None:
            continue
        elif r.type == "station.started" and station in current:
            current[station]["start"] = r.ts
            current[station]["attempt"] = r.data.get("attempt")
        elif r.type == "llm.call" and station in current:
            current[station]["calls"] = int(str(current[station]["calls"])) + 1
            current[station]["cost"] = float(str(current[station]["cost"])) + r.data["cost_usd"]
        elif r.type in ("station.finished", "station.cancelled", "station.failed"):
            if station in current:
                current[station]["end"] = r.ts
                current[station]["how"] = {
                    "station.finished": "done",
                    "station.cancelled": f"cancelled ({r.data.get('reason')})",
                    "station.failed": "failed",
                }[r.type]
        elif r.type == "parallel.joined":
            for sid, lane in current.items():
                steps[-1].append(
                    f"  {sid:<18} attempt {lane.get('attempt', '-')}  "
                    f"{_hms(lane.get('start'))} -> {_hms(lane.get('end'))}  "
                    f"{lane['calls']} call(s), ${float(str(lane['cost'])):.4f}  "
                    f"{lane.get('how', 'not started')}"
                )
            steps[-1].append(f"  joined: {r.data['outcome']}")
            current = None
    return steps


def _hms(ts: object) -> str:
    if not isinstance(ts, str):
        return "--:--:--"
    return datetime.fromisoformat(ts).strftime("%H:%M:%S")


def report(res: Result) -> None:
    run = res.run
    records = run.audit.records()
    print("Vendor due diligence on a synthetic dossier: three reviewer agents in parallel.\n")
    for step in lanes(records):
        for text in step:
            print(text)
        print()
    for entry in res.log:
        print("·", entry)
    print()
    print(f"run {run.id}: {run.status.value}, model cost ${run.cost_usd:.6f}")
    for r in records:
        if r.type == "station.failed":
            print(f"  station {r.data.get('station')} refused: {r.data.get('error')}")
    if res.filed:
        print("Filed:")
        for p in res.filed:
            print(f"  {p}")
    else:
        print("Nothing filed.")
    print(f"audit chain verified ({len(records)} records, one total order)")
    print(f"  verify again: magister audit verify --db {res.root / 'audit.db'} --run {run.id}")


def _budget(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of US dollars") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("a positive, finite number of US dollars")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="magister demo dd",
        description="Vendor due diligence: three reviewer agents in parallel, people at the gates.",
    )
    ap.add_argument("--persona", choices=sorted(PERSONAS), default="careful")
    ap.add_argument("--chaos", action="store_true", help="a cost spike in the middle of the step")
    ap.add_argument("--workdir", type=Path, help="output folder (default: a new temp folder)")
    live = ap.add_argument_group("live model (real, billed API calls with your own key)")
    live.add_argument("--live", action="store_true", help="use real models instead of the script")
    live.add_argument("--provider", help="provider name from the models config (with --live)")
    live.add_argument("--model", help="override the provider's default model (with --live)")
    live.add_argument(
        "--models", help="models config (default: $MAGISTER_MODELS or ./magister.models.yaml)"
    )
    live.add_argument("--ledger", type=Path, help="SQLite file where provider spend persists")
    live.add_argument(
        "--budget-usd",
        type=_budget,
        help="run budget for --live (default: $3; at most $7)",
    )
    live.add_argument(
        "--allow-low-budget",
        action="store_true",
        help="accept a --budget-usd below the worst case (the run may stop at the Andon)",
    )
    args = ap.parse_args(list(argv) if argv is not None else None)
    if not args.live and (args.provider or args.model or args.models or args.ledger):
        ap.error("--provider, --model, --models and --ledger need --live")
    if args.budget_usd is not None and not args.live:
        ap.error("--budget-usd needs --live")
    if args.live and not args.provider:
        ap.error("--live needs --provider NAME (see: magister models list)")
    if args.live and args.chaos:
        ap.error("--chaos is a rehearsal: it needs the simulated model")

    adapter = None
    registry = None
    if args.live:
        try:
            from magister.live import ModelRegistry

            registry = ModelRegistry.from_file(args.models, ledger=args.ledger)
            adapter = registry.router(args.provider, model=args.model)  # ADR 0023
            adapter.check_line(load_dd_line())
        except MagisterError as exc:
            if registry is not None:
                registry.close()
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except sqlite3.Error as exc:
            print(f"error: cannot open the spend ledger: {type(exc).__name__}", file=sys.stderr)
            return 2
        print(f"Live models: provider {args.provider}. This makes real, billed calls.")
        worst = worst_case(load_dd_line(), adapter, LIVE_JSON_REPAIRS)
        refusal = None
        if args.budget_usd is None:  # the owner's $3: never raised silently
            if worst.total_usd > LIVE_BUDGET_USD and not args.allow_low_budget:
                refusal = (
                    f"the line's worst case ${worst.total_usd:.4f} is above the default "
                    f"${LIVE_BUDGET_USD:.2f}: pass --budget-usd (at most "
                    f"${MAX_LIVE_BUDGET_USD:.2f})"
                )
            args.budget_usd = LIVE_BUDGET_USD
        elif args.budget_usd > MAX_LIVE_BUDGET_USD:
            refusal = f"--budget-usd is above the owner's ${MAX_LIVE_BUDGET_USD:.2f} a run"
        if refusal is not None:
            print(f"error: {refusal}", file=sys.stderr)
            registry.close()
            return 2
        print(f"  {worst.describe()}; run budget ${args.budget_usd:.4f}")
        if args.budget_usd < worst.total_usd and not args.allow_low_budget:
            print(
                "error: --budget-usd is below the line's worst case: raise it, or pass "
                "--allow-low-budget",
                file=sys.stderr,
            )
            registry.close()
            return 2
        cap_left = adapter.remaining_budget_usd()
        if cap_left is not None and cap_left < worst.total_usd and not args.allow_low_budget:
            print(
                f"error: the provider cap has ${cap_left:.4f} left, below the line's worst case "
                f"${worst.total_usd:.4f}: raise budget_usd in the models config, or pass "
                "--allow-low-budget",
                file=sys.stderr,
            )
            registry.close()
            return 2

    root: Path = args.workdir or Path(tempfile.mkdtemp(prefix="magister-dd-demo-"))
    try:
        res = run_demo(
            args.persona,
            root,
            chaos=args.chaos,
            llm=adapter,
            budget_usd=args.budget_usd if adapter is not None else None,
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
        report(res)
    finally:
        res.close()
    if res.run.status is RunStatus.STOPPED:
        print("The Andon stopped the run: a manager must decide whether to go on.")
        return EXIT_STOPPED
    return 0 if res.run.status is RunStatus.COMPLETED else 1


if __name__ == "__main__":
    raise SystemExit(main())
