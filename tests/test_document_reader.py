"""The built-in document reader and the YAML-only document-triage example (ADR 0026, ADR 0028)."""

from __future__ import annotations

import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from magister import Engine, LineDef, Principal, Role
from magister.builtins import PromptDataError, builtin_handlers, load_answers, simulated_model
from magister.cli import main as cli
from magister.documents import extract
from magister.engine import RunStatus, StationContext
from magister.errors import LineDefinitionError
from magister.line import load_line
from magister.prompt_spec import DEFAULT_FRAMING, READER_NOTICE

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "document-triage"
LINE_FILE = EXAMPLE / "triage.line.yaml"
DOCUMENT = EXAMPLE / "supplier-onboarding-request.md"
ANSWERS = EXAMPLE / "triage.answers.yaml"

SMALL = """
name: reader_toy
version: 1
max_tokens: 300
run_inputs: {max_files: 2, max_extracted_bytes: 20000, intake_station: intake}
stations:
  - {id: intake, kind: tool, side_effect: read, handler: builtin.document_reader}
  - id: sum
    kind: agent
    handler: builtin.prompt_agent
    inputs: [intake]
    prompt:
      instructions: Summarise the section "doc".
      data: {doc: inputs.intake.document.text}
      output_schema: {type: object, properties: {text: {type: string, maxLength: 200}}}
  - {id: review, kind: gate, reviews: [sum]}
"""


def edit(text: str, old: str, new: str) -> str:
    assert old in text
    return text.replace(old, new)


def entries(line: LineDef, *texts: str) -> list[dict[str, Any]]:
    assert line.run_inputs is not None
    return [
        extract(t.encode(), name=f"doc{i}.md", media_type="", limits=line.run_inputs,
                supplied_by="alice")
        for i, t in enumerate(texts)
    ]  # fmt: skip


# ------------------------------------------------------------------------------ load rules
@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        ("{id: intake, kind: tool, side_effect: read,", "{id: intake, kind: tool, "
         "side_effect: write,", "is a tool with side_effect read"),
        ("handler: builtin.document_reader}", "handler: builtin.document_reader, inputs: [sum]}",
         "reads the run inputs, no stations"),
        ("  - {id: review,", "  - {id: again, kind: tool, side_effect: read, "
         "handler: builtin.document_reader}\n  - {id: review,", "must be the line's run_inputs"),
        ("inputs.intake.document.text", "inputs.intake.document.raw", "fields text and manifest"),
        ("inputs.intake.document.text", "inputs.intake.other", "releases 'document'"),
    ],
)  # fmt: skip
def test_the_reader_is_checked_at_load(old: str, new: str, reason: str) -> None:
    with pytest.raises(LineDefinitionError, match=reason):
        LineDef.from_yaml(edit(SMALL, old, new))


def test_a_line_without_run_inputs_cannot_use_the_reader() -> None:
    text = edit(SMALL, "run_inputs: {max_files: 2, max_extracted_bytes: 20000, "
                "intake_station: intake}\n", "")  # fmt: skip
    with pytest.raises(LineDefinitionError, match="intake_station"):
        LineDef.from_yaml(text)


# ------------------------------------------------------------------------------- the reader
def test_the_reader_releases_the_text_and_the_manifest() -> None:
    line = LineDef.from_yaml(SMALL)
    engine = Engine(builtin_handlers(line), llm=simulated_model(line), simulated=True)
    run = engine.start(
        line,
        triggered_by=Principal.human("alice", Role.MANAGER),
        run_inputs=entries(line, "# One\nfirst", "second"),
    )
    assert run.status is RunStatus.AWAITING_GATE
    (art,) = run.artifacts.current("intake")
    document = art.payload
    assert document["text"].startswith("file: doc0.md (md)\n\n# One\nfirst")
    assert "file: doc1.md" in document["text"]
    assert [m["name"] for m in document["manifest"]] == ["doc0.md", "doc1.md"]
    assert all("text" not in m for m in document["manifest"])


def test_the_reader_checks_each_text_against_its_hash() -> None:
    line = LineDef.from_yaml(SMALL)
    handler = builtin_handlers(line)["builtin.document_reader"]
    (entry,) = entries(line, "the real text")
    ctx = cast(StationContext, SimpleNamespace(initial={"run_inputs": [{**entry, "text": "x"}]}))
    with pytest.raises(PromptDataError, match="does not match its hash"):
        handler(ctx)
    ctx = cast(StationContext, SimpleNamespace(initial={"run_inputs": []}))
    with pytest.raises(PromptDataError, match="no uploaded documents"):
        handler(ctx)
    ok = cast(StationContext, SimpleNamespace(initial={"run_inputs": [entry]}))
    assert handler(ok)["document"]["text"].endswith("the real text")


# ---------------------------------------------------------------------- the triage example
def test_the_triage_example_loads_with_computed_bounds() -> None:
    line = load_line(LINE_FILE)
    assert line.run_inputs is not None and line.run_inputs.intake_station == "intake"
    assert set(load_answers(ANSWERS)) == {"triage", "brief", "checklist"}
    assert "Imballi Delta" in DOCUMENT.read_text(encoding="utf-8")


def run_cli(args: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = cli(args)
    out, err = capsys.readouterr()
    return code, out, err


def test_the_triage_line_runs_from_the_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    decisions = tmp_path / "d.yaml"
    decisions.write_text(
        textwrap.dedent("""\
            - {gate: plan_review, by: vera, decision: reject, note: "Finance approves the tooling."}
            - {gate: plan_review, by: vera, decision: approve}
            - {gate: final_review, by: hugo, decision: approve}
        """),
        encoding="utf-8",
    )
    code, out, err = run_cli(
        ["run", str(LINE_FILE), "--as", "alice", "--file", str(DOCUMENT),
         "--answers", str(ANSWERS), "--decisions", str(decisions), "--db", str(tmp_path / "a.db")],
        capsys,
    )  # fmt: skip
    assert code == 0, out + err
    assert "Who approves the EUR 4,800 tooling cost" in out  # the first plan asks
    assert "vera rejected at plan_review: Finance approves the tooling." in out
    assert '"owner_role": "finance"' in out  # the second plan used the answer
    assert "vera approved at plan_review" in out and "hugo approved at final_review" in out
    assert ": completed" in out and "audit chain verified" in out


def test_files_are_checked_against_the_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = run_cli(["run", str(LINE_FILE), "--as", "alice"], capsys)
    assert code == 2 and "needs at least 1 --file" in err
    code, _, err = run_cli(
        ["run", str(LINE_FILE), "--as", "alice", "--file", str(DOCUMENT), "--file", str(DOCUMENT)],
        capsys,
    )
    assert code == 2 and "at most 1" in err
    run_cli(["new", "line", "greet", "--dir", str(tmp_path)], capsys)
    code, _, err = run_cli(
        ["run", str(tmp_path / "greet.line.yaml"), "--as", "alice", "--input", "request=x",
         "--file", str(DOCUMENT)],
        capsys,
    )  # fmt: skip
    assert code == 2 and "takes no --file" in err


def test_a_document_is_always_framed_as_data_even_with_empty_framing() -> None:
    text = edit(SMALL, "      data: {doc: inputs.intake.document.text}",
                '      framing: ""\n      data: {doc: inputs.intake.document.text}')  # fmt: skip
    line = LineDef.from_yaml(text)
    seen: list[str] = []
    llm = simulated_model(line)

    class Recorder:
        simulated = True
        provider = "simulated"

        def complete(self, *, system: str, prompt: str, station_id: str) -> Any:
            seen.append(system)
            return llm.complete(system=system, prompt=prompt, station_id=station_id)

    engine = Engine(builtin_handlers(line), llm=Recorder(), simulated=True)
    run = engine.start(
        line, triggered_by=Principal.human("alice", Role.MANAGER), run_inputs=entries(line, "x")
    )
    assert run.status is RunStatus.AWAITING_GATE  # within the bound computed with the notice
    assert seen and READER_NOTICE.format(names='"doc"') in seen[0]
    assert DEFAULT_FRAMING not in seen[0]


@pytest.mark.parametrize("bad", ["a\x00b", "a\ud800b"])
def test_the_reader_refuses_control_characters_cleanly(bad: str) -> None:
    line = LineDef.from_yaml(SMALL)
    handler = builtin_handlers(line)["builtin.document_reader"]
    (entry,) = entries(line, "fine")
    ctx = cast(StationContext, SimpleNamespace(initial={"run_inputs": [{**entry, "text": bad}]}))
    with pytest.raises(PromptDataError, match="control characters and lone surrogates"):
        handler(ctx)


def test_a_file_over_the_limit_is_refused_before_it_is_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    line = tmp_path / "small.line.yaml"
    line.write_text(edit(SMALL, "max_files: 2,", "max_files: 2, max_input_bytes: 100,"),
                    encoding="utf-8")  # fmt: skip
    big = tmp_path / "big.md"
    big.write_bytes(b"x" * 101)
    code, _, err = run_cli(["run", str(line), "--as", "alice", "--file", str(big)], capsys)
    assert code == 2 and "big.md is larger than 100 bytes" in err
