"""Built-in handlers, so a line can be YAML only (ADR 0028).

`builtin.prompt_agent` asks the model with the instructions written in the station's `prompt:`
block, sends each declared data value in its own labelled section (never inside the
instructions), and returns one artifact validated against the block's JSON Schema subset.

The engine treats it as any other handler: gates, separation of duties, audit and budget are
the engine's. What this module adds is checked **before any model call**: every data value is
found and re-validated (a reviewer's edit is not validated by the engine), and the request is
within the byte bound the worst-case budget was computed from (decision 5).

    from magister.builtins import builtin_handlers, simulated_model
    engine = Engine(builtin_handlers(line), llm=simulated_model(line), simulated=True)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from .audit import canonical_json
from .budget import runs_per_station
from .documents.limits import INITIAL_KEY, RunInputs, sha256_text
from .engine import Handler, StationContext, parallel_safe
from .errors import MagisterError, SimulationError
from .line import LineDef, StationDef
from .prompt_spec import (
    BYTES_PER_CHAR,
    DOCUMENT_ARTIFACT,
    DOCUMENT_READER,
    NOTE_CHARS,
    PROMPT_AGENT,
    READER_NOTICE,
    PromptDef,
    check_text,
    example_value,
    parse_path,
    subschema,
    text_bound,
    validate_value,
)
from .simulation import SimulatedLLM, When, compose_prompt
from .structured import complete_structured, extract_json_object

__all__ = [
    "PromptDataError",
    "builtin_handlers",
    "generic_answers",
    "load_answers",
    "parse_answers",
    "prompt_bytes",
    "simulated_model",
]

# compose_prompt section overhead: "\n" + "⟦section NAME⟧\n" + body + "\n⟦/section⟧"
# (⟦ and ⟧ are 3 bytes each in UTF-8): 31 bytes plus the name. One spare byte.
_SECTION_OVERHEAD = 32
# A repair adds two sections to the first prompt (structured.py): the fixed repair text with an
# error of at most 300 characters, and the echoed answer of at most 2,000 characters.
_REPAIR_BYTES = (
    2 * _SECTION_OVERHEAD
    + len("repair")
    + len("previous_answer")
    + 200  # the fixed repair sentences (about 130 bytes)
    + 300 * BYTES_PER_CHAR
    + 2_000 * BYTES_PER_CHAR
)


class PromptDataError(MagisterError):
    """A prompt agent's data is missing, malformed or over its bound: the station fails
    before any model call."""


# ------------------------------------------------------------------------------- the request
def _document_sections(line: LineDef, p: PromptDef) -> list[str]:
    """The data sections of `p` that carry text a person uploaded (a reader's output)."""
    names = []
    for name, entry in p.data.items():
        parts = parse_path(entry.path)
        if parts[0] == "inputs" and line.station(parts[1]).handler == DOCUMENT_READER:
            names.append(name)
    return names


def _system(line: LineDef, p: PromptDef) -> str:
    """The station's system text, then its framing, then (ADR 0026, 5b) the fixed notice for
    uploaded documents, which no line can leave out."""
    parts = [t for t in (p.system, p.framing) if t]
    documents = _document_sections(line, p)
    if documents:
        parts.append(READER_NOTICE.format(names=", ".join(f'"{n}"' for n in documents)))
    return "\n\n".join(parts)


def _instructions(p: PromptDef) -> str:
    schema = canonical_json(p.output_schema).decode("utf-8")
    return f"{p.instructions}\n\n{p.schema_instruction}\n{schema}"


def _utf8(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


# The document reader (decision 8): each file's heading ("file: NAME (fmt); flags: ...") and
# separator, and each file's manifest as JSON, counted generously (names are at most 120
# characters, ADR 0026). The run-time check holds the reader to these bounds.
_FILE_HEADING_BYTES = 512 + 120 * BYTES_PER_CHAR
_FILE_MANIFEST_BYTES = 2_048 + 120 * BYTES_PER_CHAR


def document_bounds(limits: RunInputs) -> dict[str, int]:
    """The most bytes the reader's `document` takes when sent: its text, its manifest (JSON)
    and the whole artifact (JSON: text escaping at most doubles it, C0 being refused)."""
    text = limits.max_extracted_bytes + limits.max_files * _FILE_HEADING_BYTES
    manifest = 2 + limits.max_files * (_FILE_MANIFEST_BYTES + 1)
    return {"text": text, "manifest": manifest, "": 2 * text + manifest + 64}


def _value_bound(line: LineDef, station: StationDef, name: str) -> int | None:
    """The most bytes data `name` of `station` may take when sent, or None if unbounded."""
    entry = station.prompt.data[name]  # type: ignore[union-attr]
    if entry.max_bytes is not None:
        return entry.max_bytes
    parts = parse_path(entry.path)
    if parts[0] == "inputs":
        source = line.station(parts[1])
        limits = getattr(line, "run_inputs", None)
        if source.handler == DOCUMENT_READER and limits is not None:
            return document_bounds(limits)[parts[3] if len(parts) > 3 else ""]
        if source.prompt is not None:
            sub = subschema(source.prompt.output_schema, parts[3:])
            return None if sub is None else text_bound(sub)
    return None


def prompt_bytes(line: LineDef, station_id: str) -> int | None:
    """The largest request (system plus prompt, UTF-8 bytes) station `station_id` can send,
    a repair included; None when a data value has no bound (refused for live use)."""
    st = line.station(station_id)
    p = st.prompt
    if p is None:
        raise MagisterError(f"station '{station_id}' is not a prompt agent")
    total = _utf8(_system(line, p)) + _utf8(_instructions(p))
    for name in p.data:
        bound = _value_bound(line, st, name)
        if bound is None:
            return None
        total += _SECTION_OVERHEAD + len(name) + bound
    notes = runs_per_station(line).get(station_id, 1) - 1
    if notes > 0:
        total += _SECTION_OVERHEAD + len("feedback") + notes * (NOTE_CHARS * BYTES_PER_CHAR + 1)
    if p.repairs > 0:
        total += _REPAIR_BYTES
    return total


def _resolve(ctx: StationContext, path: str) -> Any:
    parts = parse_path(path)
    if parts[0] == "initial":
        node: Any = ctx.initial
        rest = parts[1:]
        where = "initial data"
    else:
        artifacts = ctx.inputs.get(parts[1])
        if artifacts is None:
            raise PromptDataError(f"data '{path}': nothing read from '{parts[1]}'")
        if parts[2] not in artifacts:
            raise PromptDataError(f"data '{path}': '{parts[1]}' released no '{parts[2]}'")
        node = artifacts[parts[2]]
        rest = parts[3:]
        where = f"'{parts[1]}.{parts[2]}'"
    for field in rest:
        if not isinstance(node, Mapping) or field not in node:
            raise PromptDataError(f"data '{path}': {where} has no field '{field}'")
        node = node[field]
    return node


def _render(value: Any) -> str:
    return value if isinstance(value, str) else canonical_json(value).decode("utf-8")


def _prompt_agent(line: LineDef) -> Handler:
    bounds: dict[str, int | None] = {
        s.id: prompt_bytes(line, s.id) for s in line.stations if s.prompt is not None
    }

    @parallel_safe  # uses only its context and immutable data bound here (ADR 0016, rule 6)
    def handler(ctx: StationContext) -> Mapping[str, Any]:
        st = ctx.station
        p = st.prompt
        if p is None:  # the line validator makes this impossible; kept for library misuse
            raise PromptDataError(f"station '{st.id}' has no prompt block")
        sections: dict[str, str] = {}
        for name, entry in p.data.items():
            value = _resolve(ctx, entry.path)
            parts = parse_path(entry.path)
            if parts[0] == "inputs" and line.station(parts[1]).prompt is not None:
                schema = subschema(line.station(parts[1]).prompt.output_schema, parts[3:])  # type: ignore[union-attr]
                if schema is not None:
                    try:  # a reviewer's edit is not validated by the engine (ADR 0028, 3d)
                        validate_value(schema, value, entry.path)
                    except ValueError as exc:
                        raise PromptDataError(
                            f"data '{name}' does not match the schema of '{parts[1]}' "
                            f"(an edit at a gate?): {exc}"
                        ) from None
            if parts[0] == "inputs" and line.station(parts[1]).handler == DOCUMENT_READER:
                _check_document_value(value, parts[3:], name)
            text = _render(value)
            bound = _value_bound(line, st, name)
            if bound is not None and _utf8(text) > bound:
                raise PromptDataError(f"data '{name}' is larger than its bound of {bound} bytes")
            sections[name] = text
        notes = [n for n in ctx.feedback if n]
        for note in notes:
            if len(note) > NOTE_CHARS:
                raise PromptDataError(f"a reviewer's note is longer than {NOTE_CHARS} characters")
        if notes:
            sections["feedback"] = "\n".join(notes)
        system = _system(line, p)
        prompt = compose_prompt(_instructions(p), **sections)
        size = _utf8(system) + _utf8(prompt) + (_REPAIR_BYTES if p.repairs else 0)
        bound = bounds.get(st.id)
        if bound is not None and size > bound:
            raise PromptDataError(
                f"the request ({size} bytes) is above the bound the budget was computed "
                f"from ({bound} bytes)"
            )
        schema = p.output_schema

        def parse(answer: str) -> Any:
            value = extract_json_object(answer)
            validate_value(schema, value)
            return value

        value, _ = complete_structured(
            ctx.llm, system=system, prompt=prompt, parse=parse, repairs=p.repairs
        )
        return {p.output: value}

    return handler


def _check_document_value(value: Any, fields: tuple[str, ...], name: str) -> None:
    """A reviewer may edit the document artifact at a gate: its shape is checked again."""
    ok = {
        (): isinstance(value, Mapping) and set(value) == {"text", "manifest"},
        ("text",): isinstance(value, str),
        ("manifest",): isinstance(value, list),
    }.get(fields, False)
    if not ok:
        raise PromptDataError(f"data '{name}' is not the document the reader released")


def _document_reader(line: LineDef) -> Handler:
    limits = getattr(line, "run_inputs", None)

    @parallel_safe  # reads only its context and the line's limits (ADR 0016, rule 6)
    def handler(ctx: StationContext) -> Mapping[str, Any]:
        if limits is None:  # the line validator makes this impossible
            raise PromptDataError("this line declares no run_inputs")
        entries = ctx.initial.get(INITIAL_KEY)
        if not isinstance(entries, list) or not entries:
            raise PromptDataError("this run has no uploaded documents")
        limits.check_counts(len(entries))
        parts: list[str] = []
        manifest: list[dict[str, Any]] = []
        total = 0
        for entry in entries:
            text = entry.get("text") if isinstance(entry, Mapping) else None
            if not isinstance(text, str):
                raise PromptDataError("an uploaded document has no extracted text")
            try:  # before hashing: a lone surrogate cannot even be encoded
                check_text(text, f"'{entry.get('name')}'")
            except ValueError as exc:
                raise PromptDataError(str(exc)) from None
            if sha256_text(text) != entry.get("text_sha256"):
                raise PromptDataError(f"'{entry.get('name')}': the text does not match its hash")
            if entry.get("format") not in limits.formats:
                raise PromptDataError(f"'{entry.get('name')}': format not accepted by this line")
            total += len(text.encode("utf-8"))
            meta = {k: v for k, v in entry.items() if k != "text"}
            manifest.append(meta)
            head = f"file: {meta.get('name')} ({meta.get('format')})"
            if meta.get("flags"):
                head += f"; flags: {', '.join(str(f) for f in meta['flags'])}"
            parts.append(f"{head}\n\n{text}")
        if total > limits.max_extracted_bytes:
            raise PromptDataError(
                f"the extracted text ({total} bytes) is above max_extracted_bytes"
            )
        text = "\n\n".join(parts)
        bounds = document_bounds(limits)
        too_long = _utf8(text) > bounds["text"]
        if too_long or len(canonical_json(manifest)) > bounds["manifest"]:
            raise PromptDataError("the document is above the bound the budget was computed from")
        return {DOCUMENT_ARTIFACT: {"text": text, "manifest": manifest}}

    return handler


def builtin_handlers(line: LineDef) -> dict[str, Handler]:
    """The built-in handlers bound to `line` (they read upstream schemas from it)."""
    handlers: dict[str, Handler] = {}
    if any(s.prompt is not None for s in line.stations):
        handlers[PROMPT_AGENT] = _prompt_agent(line)
    if any(s.handler == DOCUMENT_READER for s in line.stations):
        handlers[DOCUMENT_READER] = _document_reader(line)
    return handlers


# ------------------------------------------------------------------------------- simulation
def generic_answers(line: LineDef) -> dict[str, str]:
    """For every prompt agent, the smallest valid answer of its schema (decision 6)."""
    return {
        s.id: canonical_json(example_value(s.prompt.output_schema, s.id)).decode("utf-8")
        for s in line.stations
        if s.prompt is not None
    }


def _answer_text(value: Any, where: str) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return canonical_json(dict(value)).decode("utf-8")
    raise SimulationError(f"{where}: an answer is text or a mapping")


def _when(item: Mapping[str, Any], where: str) -> When:
    unknown = set(item) - {"when", "section", "answer"}
    if unknown or "answer" not in item:
        raise SimulationError(f"{where}: a conditional answer has when, answer and section")
    return When(_answer_text(item["answer"], where), item["when"], section=item.get("section"))


def _is_when(item: Any) -> bool:
    return (
        isinstance(item, Mapping) and "when" in item and set(item) <= {"when", "section", "answer"}
    )


def load_answers(path: str | Path) -> dict[str, list[Any]]:
    """An answers file (decision 6): station id -> list of answers. Each answer is a text, a
    mapping (sent as JSON), `{when: [fragments], section: feedback, answer: ...}`, or a list of
    such conditional answers tried in order."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise SimulationError(f"cannot read the answers file: {type(exc).__name__}") from None
    return parse_answers(text)


def parse_answers(text: str) -> dict[str, list[Any]]:
    """The answers file's text, parsed and checked (see `load_answers`)."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SimulationError(f"cannot read the answers file: {type(exc).__name__}") from None
    if not isinstance(data, Mapping):
        raise SimulationError("an answers file maps station ids to lists of answers")
    script: dict[str, list[Any]] = {}
    for station, answers in data.items():
        if not isinstance(station, str) or not isinstance(answers, list):
            raise SimulationError(f"answers for '{station}' must be a list")
        entries: list[Any] = []
        for n, item in enumerate(answers):
            where = f"answers for '{station}', #{n + 1}"
            if _is_when(item):
                entries.append(_when(item, where))
            elif isinstance(item, list) and item and all(_is_when(i) for i in item):
                entries.append(tuple(_when(i, where) for i in item))
            else:
                entries.append(_answer_text(item, where))
        script[station] = entries
    return script


def simulated_model(
    line: LineDef, answers: str | Path | Mapping[str, Sequence[Any]] | None = None
) -> SimulatedLLM:
    """The simulator for a YAML line: a station the answers file scripts gets its scripted
    answers (and fails when they run out, as a pack's script does); every other prompt agent
    gets its generic answer each time. `answers`: a file, or a script already parsed."""
    if answers is None:
        script: Mapping[str, Sequence[Any]] = {}
    elif isinstance(answers, Mapping):
        script = answers
    else:
        script = load_answers(answers)
    unknown = sorted(set(script) - {s.id for s in line.stations})
    if unknown:
        raise SimulationError(f"the answers file names unknown station '{unknown[0]}'")
    fallback = {k: v for k, v in generic_answers(line).items() if k not in script}
    return SimulatedLLM(script, fallback=fallback)
