"""`magister run`, `magister check` and `magister new line`: a YAML line from the terminal
(ADR 0028, decision 2).

The identities typed here are **self-asserted**: the CLI is for trying and testing a line, not
evidence that two different people decided. Separation of duties is still enforced by the
engine: the person deciding a gate must not be the one who started the run.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, TextIO

import yaml

from .audit import AuditStore, MemoryAuditStore, SqliteAuditStore
from .budget import default_budget_usd, station_bounds, worst_case
from .engine import Engine, GateRequest, Run, RunStatus
from .errors import MagisterError
from .line import LineDef
from .principals import Principal, Role
from .yamlline import PYTHON_STATION_PROMPT_BYTES, YamlLine, live_terms

SHOWN_CHARS = 2_000
EXIT_OK, EXIT_ENDED, EXIT_USAGE, EXIT_WAITING = 0, 1, 2, 3

_HELP_IDS = (
    "identities are self-asserted: this command is for trying a line, not evidence that two "
    "different people decided"
)


def add_parsers(sub: Any) -> None:
    run = sub.add_parser(
        "run",
        help="run a line from a YAML file (simulated unless --live; see docs/first-line.md)",
        description=f"Run a line from a YAML file. {_HELP_IDS}.",
    )
    run.add_argument("line", help="the line's YAML file")
    run.add_argument("--as", dest="starter", required=True, help="who starts the run (an id)")
    _common(
        run,
        "Python file defining HANDLERS (your own tools). It is imported, so its code runs: "
        "use only a file you trust",
    )
    run.add_argument(
        "--input", action="append", default=[], metavar="KEY=VALUE", help="initial data (text)"
    )
    run.add_argument("--input-file", help="initial data from a YAML or JSON mapping")
    run.add_argument(
        "--file",
        action="append",
        default=[],
        metavar="PATH",
        help="a document for a line with run_inputs (text, Markdown, CSV; xlsx, docx and pdf "
        "with magister[documents]); extracted and checked as the Control Room does (ADR 0026). "
        "With --live, its text is sent to the model provider",
    )
    run.add_argument(
        "--decisions",
        help="gate decisions from a YAML list of {gate, by, decision: approve|reject, note}; "
        "without it, and without a terminal, the run stops at the first gate",
    )
    run.add_argument("--db", help="SQLite audit database (default: in memory, this run only)")
    live = run.add_argument_group("live model (real, billed calls with your own key)")
    live.add_argument(
        "--live", action="store_true", help="use a real model instead of the simulator"
    )
    live.add_argument("--provider", help="provider name from the models config (with --live)")
    live.add_argument("--model", help="override the provider's default model (with --live)")
    live.add_argument(
        "--models", help="models config (default: $MAGISTER_MODELS or ./magister.models.yaml)"
    )
    live.add_argument(
        "--budget-usd", type=_dollars, help="run budget (default: the line's worst case)"
    )
    live.add_argument(
        "--allow-low-budget",
        action="store_true",
        help="accept a --budget-usd below the worst case (the run may stop at the Andon)",
    )

    check = sub.add_parser(
        "check",
        help="load a YAML line with every check and print its stations and worst case",
    )
    check.add_argument("line", help="the line's YAML file")
    _common(
        check,
        "Python file defining HANDLERS: only its names are read, the file is not run",
    )
    check.add_argument("--provider", help="price the worst case with this provider's models")
    check.add_argument("--model", help="override the provider's default model")
    check.add_argument(
        "--models", help="models config (default: $MAGISTER_MODELS or ./magister.models.yaml)"
    )

    new = sub.add_parser("new", help="create a starting point").add_subparsers(
        dest="new_command", required=True
    )
    new_line = new.add_parser("line", help="write a small working line and its answers file")
    new_line.add_argument("name", help="line name: a-z, 0-9 and _, starting with a letter")
    new_line.add_argument("--dir", default=".", help="folder to write into (default: here)")


def _common(p: argparse.ArgumentParser, handlers_help: str) -> None:
    p.add_argument("--handlers", help=handlers_help)
    p.add_argument("--answers", help="scripted answers for the simulator (YAML)")


def _dollars(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of US dollars") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("a positive, finite number of US dollars")
    return value


def main(
    args: argparse.Namespace, *, stdin: TextIO | None = None, out: TextIO | None = None
) -> int:
    out = out or sys.stdout
    if args.command == "new":
        return _new_line(args.name, Path(args.dir), out)
    try:
        loaded = YamlLine.load(
            args.line,
            handlers=args.handlers,
            answers=args.answers,
            import_handlers=args.command != "check",  # check runs nothing (B-1)
        )
    except MagisterError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if args.command == "check":
        return _check(loaded, args, out)
    return _run(loaded, args, stdin or sys.stdin, out)


# ----------------------------------------------------------------------------------- check
def _check(loaded: YamlLine, args: argparse.Namespace, out: TextIO) -> int:
    line = loaded.line
    print(f"line {line.name} (version {line.version}): OK", file=out)
    print(f"  fingerprint {line.fingerprint()}", file=out)
    for st in line.stations:
        extra = ""
        if st.kind.value == "gate":
            extra = f" reviews {', '.join(st.reviews)}; rejections go to {st.on_reject}"
        elif st.handler:
            extra = f" handler {st.handler}"
            if st.inputs:
                extra += f"; reads {', '.join(st.inputs)}"
            if st.save is not None:
                extra += f"; saves '{st.save.artifact}' through connector '{st.save.to}'"
        print(f"  {st.id:<18} {st.kind.value:<9}{extra}", file=out)
    try:
        terms = live_terms(line)
    except MagisterError as exc:
        print(f"not runnable with a real model: {exc}", file=out)
        return EXIT_OK
    for sid, size in terms.station_prompt_bytes.items():
        repairs = terms.station_json_repairs.get(sid, 1)
        print(f"  largest request of {sid}: {size} bytes, {repairs} repair(s)", file=out)
    if not args.provider:
        print("  (give --provider to price the worst case with your models config)", file=out)
        return EXIT_OK
    registry, adapter = _router(args, line)
    if registry is None:
        return EXIT_USAGE
    try:
        worst = worst_case(
            line,
            adapter,
            prompt_bytes=PYTHON_STATION_PROMPT_BYTES,
            station_prompt_bytes=terms.station_prompt_bytes,
            station_json_repairs=terms.station_json_repairs,
        )
        print(f"  {worst.describe()}", file=out)
    finally:
        registry.close()
    return EXIT_OK


def _router(args: argparse.Namespace, line: LineDef) -> tuple[Any, Any]:
    try:
        from .live import ModelRegistry
    except ImportError:  # pragma: no cover - the live package is in the core
        print("error: real models need: pip install 'magister[live]'", file=sys.stderr)
        return None, None
    registry = None
    try:
        registry = ModelRegistry.from_file(args.models)
        adapter = registry.router(args.provider, model=args.model)
        adapter.check_line(line)
        return registry, adapter
    except (MagisterError, sqlite3.Error) as exc:
        if registry is not None:
            registry.close()
        print(f"error: {exc}", file=sys.stderr)
        return None, None


# ------------------------------------------------------------------------------------- run
def _initial(args: argparse.Namespace) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if args.input_file:
        try:
            loaded = yaml.safe_load(Path(args.input_file).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError, UnicodeDecodeError) as exc:
            raise MagisterError(f"cannot read --input-file: {type(exc).__name__}") from None
        if not isinstance(loaded, Mapping):
            raise MagisterError("--input-file must hold a mapping")
        data.update(loaded)
    for item in args.input:
        key, sep, value = item.partition("=")
        if not sep or not key:
            raise MagisterError(f"--input '{item}': use KEY=VALUE")
        data[key] = value
    return data


def _documents(line: LineDef, paths: list[str], starter: str) -> list[dict[str, Any]] | None:
    """The `--file` documents, extracted with the line's limits (ADR 0026); None without any."""
    if not paths:
        if line.run_inputs is not None and line.run_inputs.min_files > 0:
            raise MagisterError(f"this line needs at least {line.run_inputs.min_files} --file")
        return None
    if line.run_inputs is None:
        raise MagisterError("this line declares no run_inputs: it takes no --file")
    from .documents import extract

    limits = line.run_inputs
    limits.check_counts(len(paths))
    entries: list[dict[str, Any]] = []
    left = limits.max_extracted_bytes
    for name in paths:
        path = Path(name)
        cap = limits.max_input_bytes
        try:  # the size first, then never more than the cap plus one byte (no whole-file read)
            if path.stat().st_size > cap:
                raise MagisterError(f"{path.name} is larger than {cap} bytes (max_input_bytes)")
            with path.open("rb") as fh:
                raw = fh.read(cap + 1)
        except OSError as exc:
            raise MagisterError(f"cannot read {path.name}: {type(exc).__name__}") from None
        if len(raw) > cap:
            raise MagisterError(f"{path.name} is larger than {cap} bytes (max_input_bytes)")
        entry = extract(
            raw, name=path.name, media_type="", limits=limits, supplied_by=starter, budget=left
        )
        left -= len(str(entry["text"]).encode("utf-8"))
        entries.append(entry)
    return entries


def _decisions(path: str | None) -> Iterator[dict[str, Any]] | None:
    if path is None:
        return None
    try:
        items = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, UnicodeDecodeError) as exc:
        raise MagisterError(f"cannot read --decisions: {type(exc).__name__}") from None
    if not isinstance(items, list):
        raise MagisterError("--decisions must be a YAML list")
    for n, item in enumerate(items):
        if (
            not isinstance(item, Mapping)
            or set(item) - {"gate", "by", "decision", "note"}
            or not {"gate", "by", "decision"} <= set(item)
            or item["decision"] not in ("approve", "reject")
        ):
            raise MagisterError(
                f"--decisions #{n + 1}: needs gate, by and decision (approve or reject), "
                "and may have a note"
            )
    return iter([dict(i) for i in items])


def _run(loaded: YamlLine, args: argparse.Namespace, stdin: TextIO, out: TextIO) -> int:
    line = loaded.line
    if any(s.save is not None for s in line.stations):  # ADR 0031, decision 3
        print(
            "error: this line saves an approved result through a connector, which `magister run` "
            "cannot do: here people state who they are themselves. Host the line in the Control "
            "Room (magister serve) and let two people start and approve it",
            file=sys.stderr,
        )
        return EXIT_USAGE
    if not args.live and (args.provider or args.model or args.models):
        print("error: --provider, --model and --models need --live", file=sys.stderr)
        return EXIT_USAGE
    if args.budget_usd is not None and not args.live:
        print("error: --budget-usd needs --live", file=sys.stderr)
        return EXIT_USAGE
    if args.live and not args.provider:
        print("error: --live needs --provider NAME (see: magister models list)", file=sys.stderr)
        return EXIT_USAGE
    try:
        initial = _initial(args)
        decisions = _decisions(args.decisions)
        starter = Principal.human(args.starter, Role.MANAGER)
        documents = _documents(line, args.file, starter.id)
    except (MagisterError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    registry = None
    bounds = None
    host = dict(loaded.host_data)
    if args.live:
        prepared = _live(loaded, args, out)
        if prepared is None:
            return EXIT_USAGE
        registry, model, budget, bounds = prepared
        line = LineDef.from_dict({**line.model_dump(), "budget_usd": budget})
        host.pop("answers_sha256", None)
    else:
        model = loaded.simulated_model()
        label = (
            "generic answers" if loaded.answers is None else f"answers from {loaded.answers.name}"
        )
        print(f"Simulated model ({label}): no key, nothing billed.", file=out)
    print(f"Note: {_HELP_IDS}.", file=out)
    store: AuditStore = SqliteAuditStore(args.db) if args.db else MemoryAuditStore()
    try:
        engine = Engine(
            loaded.handlers,
            llm=model,
            audit_store=store,
            people_simulated=decisions is not None,  # a file decides, not a person (ADR 0008)
        )
        run = engine.start(
            line,
            triggered_by=starter,
            initial=initial,
            host_data=host,
            station_bounds=bounds,
            run_inputs=documents,
        )
        status = _drive(engine, run, decisions, stdin, out)
        _report(run, out)
        head = run.audit.verify()
        print(
            f"audit chain verified ({len(run.audit.records())} records, head {head[:16]})", file=out
        )
        if args.db:
            print(f"  verify again: magister audit verify --db {args.db} --run {run.id}", file=out)
        return status
    except MagisterError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    finally:
        close = getattr(store, "close", None)
        if callable(close):
            close()
        if registry is not None:
            registry.close()


def _live(
    loaded: YamlLine, args: argparse.Namespace, out: TextIO
) -> tuple[Any, Any, float, dict[str, dict[str, Any]]] | None:
    try:
        terms = live_terms(loaded.line)
    except MagisterError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return None
    registry, adapter = _router(args, loaded.line)
    if registry is None:
        return None
    sizes = dict(terms.station_prompt_bytes)
    kwargs: dict[str, Any] = dict(
        prompt_bytes=PYTHON_STATION_PROMPT_BYTES,
        station_prompt_bytes=sizes,
        station_json_repairs=terms.station_json_repairs,
    )
    worst = worst_case(loaded.line, adapter, **kwargs)
    budget = default_budget_usd(worst) if args.budget_usd is None else float(args.budget_usd)
    print(f"Live models: provider {args.provider}. This makes real, billed calls.", file=out)
    print(f"  {worst.describe()}; run budget ${budget:.4f}", file=out)
    if budget < worst.total_usd and not args.allow_low_budget:
        print(
            "error: --budget-usd is below the line's worst case: raise it, leave it out, or "
            "pass --allow-low-budget",
            file=sys.stderr,
        )
        registry.close()
        return None
    bounds = station_bounds(loaded.line, adapter, **kwargs)
    return registry, adapter, budget, bounds


def _show(value: Any) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
    if len(text) > SHOWN_CHARS:
        text = text[:SHOWN_CHARS] + f"\n... ({len(text) - SHOWN_CHARS} more characters)"
    return text


def _ask(stdin: TextIO, out: TextIO, question: str) -> str:
    print(question, end="", file=out, flush=True)
    answer = stdin.readline()
    if not answer:
        raise EOFError
    return answer.strip()


def _show_evaluation(
    run: Run, request: GateRequest, out: TextIO
) -> tuple[dict[str, str] | None, list[str]]:
    """Print the automatic checks a gate carries (ADR 0027): every verdict, and every attempt
    that is not itself under review. Returns the hashes of exactly what was printed, for the
    decision to bind (None without an evaluation), and the ids that were printed only in part.
    The hashes are never copied from the request: what is not printed is not bound, and the
    engine refuses the decision."""
    if not request.evaluation_sha256:
        return None, []
    seen: dict[str, str] = {}
    partial: list[str] = []

    def show(aid: str, title: str) -> None:
        artifact = run.artifacts.get(aid)
        # Always as JSON, a plain text too: line breaks and terminal codes stay escaped, so a
        # returned attempt cannot imitate a verdict or clear the screen.
        whole = "".join(
            c if c.isprintable() or c == "\n" else f"\\u{ord(c):04x}"
            for c in json.dumps(artifact.payload, ensure_ascii=False, indent=2)
        )
        text = _show(whole)
        print(f"--- {aid} ({title})\n{text}", file=out)
        seen[aid] = artifact.content_hash
        if text != whole:
            partial.append(aid)

    for loop in request.evaluation:
        removed = f", {loop['items_removed']} item(s) removed" if "items_removed" in loop else ""
        print(
            f"\nAutomatic check of '{loop['station']}': {len(loop['attempts'])} attempt(s), "
            f"ended: {loop['ended']}{removed}. It approves nothing: the decision is yours.",
            file=out,
        )
        for attempt in loop["attempts"]:
            number = attempt["auto_attempt"]
            for aid in attempt["artifacts"]:
                if aid not in request.artifact_ids:  # those under review are printed above
                    show(aid, f"attempt {number}, not under review")
            show(attempt["evaluation"], f"check of attempt {number}: {attempt['outcome']}")
    return seen, partial


def _drive(
    engine: Engine,
    run: Run,
    decisions: Iterator[dict[str, Any]] | None,
    stdin: TextIO,
    out: TextIO,
) -> int:
    interactive = decisions is None and stdin.isatty()
    on_screen = interactive and out.isatty()
    while run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None:
        request = run.pending_gate
        print(f"\nGate '{request.gate_id}' waits for a decision on:", file=out)
        for aid in request.artifact_ids:
            artifact = run.artifacts.get(aid)
            print(f"--- {aid}\n{_show(artifact.payload)}", file=out)
        seen_evaluation, partial = _show_evaluation(run, request, out)
        if decisions is not None:
            item = next(decisions, None)
            if item is None:
                print(f"no decision left for gate '{request.gate_id}': the run waits", file=out)
                return EXIT_WAITING
            if item["gate"] != request.gate_id:
                print(
                    f"error: the next decision is for gate '{item['gate']}', but gate "
                    f"'{request.gate_id}' is waiting",
                    file=sys.stderr,
                )
                return EXIT_USAGE
            by, choice, note = str(item["by"]), item["decision"], str(item.get("note", ""))
        elif interactive:
            try:
                choice = ""
                while choice not in ("approve", "reject"):
                    raw = _ask(stdin, out, "approve, reject or quit? [a/r/q] ").lower()
                    if raw in ("q", "quit"):
                        print("stopped: the run waits at this gate", file=out)
                        return EXIT_WAITING
                    choice = {"a": "approve", "r": "reject"}.get(raw, raw)
                by = _ask(stdin, out, f"who decides (an id other than {run.triggered_by.id})? ")
                note = _ask(stdin, out, "note for the agent: ") if choice == "reject" else ""
            except EOFError:
                print("\nstopped: the run waits at this gate", file=out)
                return EXIT_WAITING
        else:
            print("no terminal and no --decisions: the run waits at this gate", file=out)
            return EXIT_WAITING
        try:
            engine.decide(
                run,
                request.id,
                principal=Principal.human(by, Role.VALIDATOR),
                decision=choice,
                note=note,
                seen_sha256=dict(request.content_sha256),
                seen_evaluation_sha256=seen_evaluation,
                # Left out, the engine records all of it as unopened: a file opened nothing,
                # and output sent elsewhere was not on the person's screen.
                unopened=partial if on_screen and seen_evaluation is not None else None,
            )
        except (MagisterError, ValueError) as exc:  # PermissionDenied for separation of duties
            print(f"refused: {exc}", file=out)
            if not interactive:
                return EXIT_USAGE
            continue
        done = "approved" if choice == "approve" else "rejected"
        print(f"{by} {done} at {request.gate_id}" + (f": {note}" if note else ""), file=out)
    if run.status is RunStatus.COMPLETED:
        return EXIT_OK
    if run.status in (RunStatus.STOPPED, RunStatus.AWAITING_GATE):
        return EXIT_WAITING
    return EXIT_ENDED


def _report(run: Run, out: TextIO) -> None:
    print(f"\nrun {run.id}: {run.status.value}, model cost ${run.cost_usd:.6f}", file=out)
    if run.end_reason:
        print(f"  {run.end_reason}", file=out)
    for r in run.audit.records():
        if r.type == "station.failed":
            print(f"  station {r.data.get('station')} failed: {r.data.get('error')}", file=out)
    if run.status is RunStatus.COMPLETED:
        for st in run.line.stations:
            for a in run.artifacts.current(st.id):
                print(f"--- {a.id} ({a.status.value})\n{_show(a.payload)}", file=out)


# --------------------------------------------------------------------------------- new line
_TEMPLATE = """\
# A line made by `magister new line`. Run it: magister run {name}.line.yaml --as alice
# Every station below is checked when the line loads: an AI station cannot write anything,
# and every AI answer is reviewed by a person at a gate before anything uses it.
name: {name}
version: 1
budget_usd: 1.0
max_tokens: 800            # the most an agent may answer (needed for the worst-case budget)
stations:
  - id: draft
    kind: agent
    handler: builtin.prompt_agent
    prompt:
      system: You write short, plain answers for a busy team.
      instructions: |
        Answer the request in the section "request" in at most three sentences.
        Then list up to three open questions.
      data:
        request: {{path: initial.request, max_bytes: 4000}}
      output: answer
      output_schema:
        type: object
        properties:
          text: {{type: string, maxLength: 1000}}
          questions: {{type: array, maxItems: 3, items: {{type: string, maxLength: 200}}}}
        required: [text, questions]

  - id: review              # a person approves, or rejects with a note the agent reads
    kind: gate
    reviews: [draft]
    on_reject: draft
    max_retries: 2
"""

_ANSWERS = """\
# Scripted answers for `magister run --answers`. Without this file every prompt agent gets a
# generic answer that matches its schema.
draft:
  - {{text: "A first draft.", questions: ["Who is the audience?"]}}
  - when: ["shorter"]
    section: feedback
    answer: {{text: "A shorter draft.", questions: []}}
"""


def _new_line(name: str, folder: Path, out: TextIO) -> int:
    from .yamlline import _KEY, MAX_NAME

    if not _KEY.match(name) or len(name) > MAX_NAME:
        print(f"error: a line name is 1 to {MAX_NAME} of a-z, 0-9 and _", file=sys.stderr)
        return EXIT_USAGE
    line_path = folder / f"{name}.line.yaml"
    answers_path = folder / f"{name}.answers.yaml"
    for path in (line_path, answers_path):
        if path.exists():
            print(f"error: {path} exists; nothing written", file=sys.stderr)
            return EXIT_USAGE
    folder.mkdir(parents=True, exist_ok=True)
    line_path.write_text(_TEMPLATE.format(name=name), encoding="utf-8")
    answers_path.write_text(_ANSWERS.format(), encoding="utf-8")
    print(f"wrote {line_path} and {answers_path}", file=out)
    print(
        f'try: magister run {line_path} --as alice --input request="..." --answers {answers_path}',
        file=out,
    )
    return EXIT_OK
