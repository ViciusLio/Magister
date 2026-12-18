"""`magister demo spec`: a change request becomes an approved, testable specification.

Offline by default: simulated model, simulated people, a local inbox and a local outbox
standing in for a tracker or a wiki. No model-written code is ever executed. Personas:
- careful: the product owner answers the clarifications by editing them and a second person
  approves the edit; the first criteria leave R4 without a test and are sent back; the
  revised ones pass the consistency check and the spec is published (exit 0).
- rubberstamp: approves every gate without reading. The questions stay open, the spec keeps
  its TODOs and R4 has no criterion; the consistency report says so, the rubber stamp approves
  it anyway, and `publish` refuses. Nothing is published and the command exits 1.

`--live` runs the same line with a real model from your models config and your own key
(docs/models.md). The default run budget is the line's worst case with that model (see
`budget.py`), printed at start. The people are still personas.

Exit codes: 0 the spec was published; 1 the run failed or was rejected, or the audit chain
failed verification; 2 the live model could not be set up; 3 the Andon stopped the run (a
budget or provider cap, or a person): nothing was published and the run waits for a
manager.
"""

from __future__ import annotations

import argparse
import math
import shutil
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

from magister import (
    AuditIntegrityError,
    AuditRecord,
    Engine,
    LineDef,
    MagisterError,
    Run,
    RunStatus,
    SimClock,
    SimulatedLLM,
    SqliteAuditStore,
    load_line,
    verify_records,
)
from magister.engine import TERMINAL
from magister.llm import LLMAdapter
from opentelemetry import trace

from .budget import worst_case
from .handlers import Workspace, make_handlers, read_request_file
from .personas import EVERYONE, PERSONAS, STARTER, make_persona, seen, shown_context
from .stories import DEFAULT_SAMPLE, SAMPLES, STORIES

tracer = trace.get_tracer("magister_spec")
EXIT_STOPPED = 3  # the Andon stopped the run (budget, provider cap or a person)
LIVE_JSON_REPAIRS = 1


def line_definition() -> LineDef:
    return load_line(str(resources.files("magister_spec") / "change_request_spec.line.yaml"))


def copy_sample(name: str, inbox: Path) -> str:
    """Copy a packaged sample request into an inbox; returns its file name."""
    file_name = SAMPLES[name]
    inbox.mkdir(parents=True, exist_ok=True)
    data = (resources.files("magister_spec") / "samples" / file_name).read_bytes()
    (inbox / file_name).write_bytes(data)
    return file_name


@dataclass
class Result:
    run: Run
    workspace: Workspace
    audit_db: Path
    audit_ok: bool
    audit_head: str
    key: str
    records: list[AuditRecord]

    @property
    def published(self) -> bool:
        return (self.workspace.outbox / f"{self.key}.spec.json").exists()


class _Observed:
    """An audit store that also tells a listener about every record, for the live timeline."""

    def __init__(self, inner: SqliteAuditStore, listener: Callable[[AuditRecord], None]) -> None:
        self._inner, self._listener = inner, listener

    def append(self, record: AuditRecord) -> None:
        self._inner.append(record)
        self._listener(record)

    def records(self, run_id: str) -> list[AuditRecord]:
        return self._inner.records(run_id)

    def run_ids(self) -> list[str]:
        return self._inner.run_ids()


def describe(rec: AuditRecord) -> str | None:
    """One timeline line for an audit record, or None for records not worth a line."""
    d = rec.data
    t = rec.type
    if t == "station.started":
        return f"STATION   {d['station']} ({d['kind']}, {d['side_effect']}) attempt {d['attempt']}"
    if t == "llm.call":
        return (
            f"LLM       {d['model']} for {d['station']}: {d['tokens_in']} in / "
            f"{d['tokens_out']} out tokens, ${float(d['cost_usd']):.4f}"
        )
    if t in ("artifact.proposed", "artifact.released"):
        state = "proposed, waits for a person" if t == "artifact.proposed" else "released"
        ai = " [AI]" if d.get("ai_generated") else ""
        return f"ARTIFACT  {d['artifact']}{ai} {state}"
    if t == "artifact.edited":
        return f"EDIT      {rec.actor} edited {d['replaces']} -> {d['artifact']}"
    if t == "gate.requested":
        return f"GATE      {d['gate']} opened: review {', '.join(d['artifacts'])}"
    if t == "gate.decided":
        note = f' "{d["note"]}"' if d.get("note") else ""
        return f"DECISION  {d['gate']}: {d['decision'].upper()} by {rec.actor}{note}"
    if t == "station.failed":
        return f"REFUSED   {d['station']}: {d.get('error')}"
    if t == "andon.pulled":
        return f"ANDON     pulled by {rec.actor}: {d.get('reason')}"
    if t in ("run.ended", "run.completed"):
        return f"END       {d.get('status')}: {d.get('reason')}"
    return None


def run_demo(
    persona: str,
    root: Path,
    *,
    sample: str = DEFAULT_SAMPLE,
    request_file: Path | None = None,
    llm: LLMAdapter | None = None,
    budget_usd: float | None = None,
    out: Callable[[str], None] = print,
) -> Result:
    """Run the line once in `root` (inbox, outbox, audit.db) with simulated people.

    Without `llm` the simulated model plays the sample's script; samples without a script and
    your own `request_file` need a real model. Raises ValueError on invalid choices."""
    if persona not in PERSONAS:
        raise ValueError(f"unknown persona {persona!r}")
    story = STORIES.get(sample) if request_file is None else None
    if llm is None and story is None:
        raise ValueError(
            "only the scripted samples run with the simulated model "
            f"({', '.join(sorted(STORIES))}); use --live for {request_file or sample}"
        )
    ws = Workspace(inbox=root / "inbox", outbox=root / "outbox")
    if request_file is not None:
        ws.inbox.mkdir(parents=True, exist_ok=True)
        name = request_file.name
        shutil.copyfile(request_file, ws.inbox / name)
        read_request_file(ws.inbox, name)  # fail early on a name or size the line refuses
    else:
        name = copy_sample(sample, ws.inbox)
    key = Path(name).stem
    line = line_definition()
    if budget_usd is not None:
        line = LineDef.from_dict({**line.model_dump(), "budget_usd": budget_usd})
    model: LLMAdapter = llm if llm is not None else SimulatedLLM(dict(story.script))  # type: ignore[union-attr]
    reviewer = make_persona(persona, story.answers if (story and llm is None) else None)
    audit_db = root / "audit.db"

    def on_record(rec: AuditRecord) -> None:
        text = describe(rec)
        if text:
            out(f"  {rec.ts[11:19]}  {text}")

    with tracer.start_as_current_span(
        "magister_spec.demo",
        attributes={"magister.persona": persona, "magister.live": llm is not None},
    ):
        sqlite = SqliteAuditStore(audit_db)
        try:
            engine = Engine(
                make_handlers(ws, json_repairs=LIVE_JSON_REPAIRS if llm is not None else 0),
                llm=model,
                audit_store=_Observed(sqlite, on_record),
                clock=SimClock(),
                people_simulated=True,  # personas; the model fact follows the adapter (ADR 0008)
                directory={p.id: p for p in EVERYONE},
            )
            run_id = f"spec-{key.lower()}-{persona}{'-live' if llm is not None else ''}"
            run = engine.start(
                line, triggered_by=STARTER, initial={"request_file": name}, run_id=run_id
            )
            _drive(engine, run, reviewer, out)
        finally:
            sqlite.close()
        ok, head = True, ""
        fresh = SqliteAuditStore(audit_db)
        records: list[AuditRecord] = []
        try:
            records = fresh.records(run.id)
            head = verify_records(
                records,
                expect_head=run.audit.head,
                require_sealed=run.status in TERMINAL,
            )
        except AuditIntegrityError as exc:
            ok = False
            out(f"  audit chain FAILED: {exc}")
        finally:
            fresh.close()
    return Result(
        run=run,
        workspace=ws,
        audit_db=audit_db,
        audit_ok=ok,
        audit_head=head,
        key=key,
        records=records,
    )


def _drive(engine: Engine, run: Run, reviewer: Any, out: Callable[[str], None]) -> None:
    for _ in range(30):  # a safety bound; the stories need fewer than ten decisions
        if run.status is not RunStatus.AWAITING_GATE or run.pending_gate is None:
            return
        verdict = reviewer.review(run)
        if verdict is None:
            return
        out(f"            {verdict.principal.id}: {verdict.reasoning}")
        engine.decide(
            run,
            run.pending_gate.id,
            principal=verdict.principal,
            decision=verdict.decision,
            note=verdict.note,
            replacements=verdict.replacements,
            seen_sha256=seen(run),
            seen_context_sha256=shown_context(run),
        )


def _budget(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of US dollars") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("a positive, finite number of US dollars")
    return value


def _outcome(res: Result, persona: str, live: bool) -> str:
    run = res.run
    if live:
        return (
            f"Live run with a real model: {run.status.value} ({run.end_reason or 'not ended'}). "
            "A real model does not follow the scripted story; the checks are the same."
        )
    if persona == "careful" and run.status is RunStatus.COMPLETED:
        return (
            "The owner answered the open questions (a second person approved the edit), the "
            "missing criterion for R4 was sent back and added, the consistency check passed "
            "and the approved spec was published."
        )
    if persona == "rubberstamp" and run.status is RunStatus.FAILED and not res.published:
        return (
            "Every gate was approved without reading. The consistency report listed open "
            "questions, TODOs and a requirement without a criterion; publish re-ran the checks "
            "and refused. Nothing was published."
        )
    return f"Unexpected outcome: {run.status.value} ({run.end_reason or 'no reason recorded'})."


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="magister demo spec",
        description="From a change request to an approved, testable specification.",
    )
    ap.add_argument(
        "--persona",
        choices=PERSONAS,
        default="careful",
        help="the people at the gates (default: careful)",
    )
    ap.add_argument(
        "--sample",
        choices=sorted(SAMPLES),
        default=DEFAULT_SAMPLE,
        help=f"packaged request (default {DEFAULT_SAMPLE}; HR-12 needs --live)",
    )
    ap.add_argument(
        "--request",
        type=Path,
        dest="request_file",
        help="your own request file (.json Jira-like export, .md or .txt; "
        "named after its key, e.g. PAY-31.md); needs --live",
    )
    ap.add_argument("--workdir", type=Path, help="output folder (default: a new temp folder)")
    live = ap.add_argument_group("live model (real API calls with your own key; docs/models.md)")
    live.add_argument("--live", action="store_true", help="use a real model instead of the script")
    live.add_argument("--provider", help="provider name from the models config (with --live)")
    live.add_argument("--model", help="override the provider's model (with --live)")
    live.add_argument(
        "--models", help="models config (default: $MAGISTER_MODELS or ./magister.models.yaml)"
    )
    live.add_argument(
        "--ledger",
        type=Path,
        help="SQLite file where provider spend persists "
        "across runs (with --live; default: this run only)",
    )
    live.add_argument(
        "--budget-usd",
        type=_budget,
        help="run budget for --live (default: the line's worst case with that model, "
        "printed at start)",
    )
    ap.add_argument(
        "--allow-low-budget",
        action="store_true",
        help="accept a --budget-usd below the line's worst case (the run may then stop at "
        "the Andon before it ends)",
    )
    args = ap.parse_args(list(argv) if argv is not None else None)
    if not args.live and (args.provider or args.model or args.models or args.ledger):
        ap.error("--provider, --model, --models and --ledger need --live")
    if args.budget_usd is not None and not args.live:
        ap.error("--budget-usd needs --live")
    if args.live and not args.provider:
        ap.error("--live needs --provider NAME (see: magister models list)")
    if args.request_file is not None and not args.live:
        ap.error("--request needs --live (only the packaged samples are scripted)")
    if not args.live and args.sample not in STORIES:
        ap.error(f"sample {args.sample} has no simulated script: add --live")

    adapter: Any = None
    registry: Any = None
    if args.live:
        try:
            from magister.live import ModelRegistry

            registry = ModelRegistry.from_file(args.models, ledger=args.ledger)
            adapter = registry.router(args.provider, model=args.model)  # ADR 0023
        except MagisterError as exc:
            if registry is not None:
                registry.close()
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except sqlite3.Error as exc:
            print(f"error: cannot open the spend ledger: {type(exc).__name__}", file=sys.stderr)
            return 2
        worst = worst_case(line_definition(), adapter, LIVE_JSON_REPAIRS)
        if args.budget_usd is None:
            # a hair above the worst case, so float sums never stop the last call
            args.budget_usd = round(worst.total_usd + 0.0001, 4)
        print(f"Live model: {adapter.provider} / {adapter.model}. This makes real, billed calls.")
        print(f"  {worst.describe()}; run budget ${args.budget_usd:.4f}")
        if args.budget_usd < worst.total_usd and not args.allow_low_budget:
            print(
                "error: --budget-usd is below the line's worst case, so a normal run could "
                "stop before it ends: raise it, or pass --allow-low-budget",
                file=sys.stderr,
            )
            if registry is not None:
                registry.close()
            return 2
        if args.budget_usd < worst.total_usd:
            print(
                "  the budget is below the worst case: the run may stop at the Andon "
                f"(exit {EXIT_STOPPED}) before the spec is published"
            )

    root: Path = args.workdir or Path(tempfile.mkdtemp(prefix="magister-spec-demo-"))
    root.mkdir(parents=True, exist_ok=True)
    what = args.request_file.name if args.request_file else args.sample
    print(
        f"Change request to approved specification | request {what} | persona {args.persona}"
        f" | model {'live' if args.live else 'simulated'}"
    )
    try:
        res = run_demo(
            args.persona,
            root,
            sample=args.sample,
            request_file=args.request_file,
            llm=adapter,
            budget_usd=args.budget_usd if args.live else None,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if adapter is not None:
            adapter.close()
        if registry is not None:
            registry.close()

    run = res.run
    print()
    print("Outcome")
    print("-------")
    print(_outcome(res, args.persona, args.live))
    print(f"  final status   {run.status.value}")
    if res.published:
        print(f"  published      {res.workspace.outbox / (res.key + '.spec.md')}")
        print(f"                 {res.workspace.outbox / (res.key + '.spec.json')}")
    else:
        print("  published      nothing")
    calls = sum(r.type == "llm.call" for r in res.records)
    print(f"  model cost     ${run.cost_usd:.4f} over {calls} calls")
    audit = f"verified, head {res.audit_head[:16]}" if res.audit_ok else "FAILED"
    print(f"  audit chain    {audit}")
    print(f"  verify again   magister audit verify --db {res.audit_db} --run {run.id}")
    if args.persona == "rubberstamp" and not args.live:
        print(
            "  What stopped it: deterministic checks in publish, whatever the gates said. What\n"
            "  would not: a complete but wrong spec (every check green, wrong business rule);\n"
            "  only a person who reads it stops that (packs/spec/README.md)."
        )
    if not res.audit_ok:
        return 1
    if run.status is RunStatus.STOPPED:
        reason = run.andon.reason if run.andon is not None else "unknown"
        print(
            f"  The Andon stopped the run ({reason}): nothing was published and it waits "
            f"for a manager. Exit {EXIT_STOPPED}."
        )
        return EXIT_STOPPED
    return 0 if run.status is RunStatus.COMPLETED else 1


if __name__ == "__main__":
    raise SystemExit(main())
