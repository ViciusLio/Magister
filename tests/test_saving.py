"""ADR 0031, first slice, on the engine: the gate rule, the binding of the exact bytes, failure,
Andon, crash and restart. The adapter here is the contract's in-memory fake; the folder adapter
has its own files, and `tests/server/test_connectors_server.py` puts everything together."""

# The tests read a run's status again after it changed, which mypy cannot see, and pass short
# lambdas to `change`.
# mypy: disable-error-code="comparison-overlap, misc"

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from magister import (
    Engine,
    LineDef,
    Principal,
    Role,
    SimulatedLLM,
    SqliteAuditStore,
    verify_records,
)
from magister.audit import canonical_json, sha256_hex
from magister.connectors import ConnectorError, Receipt, idempotency_key, target_mac
from magister.engine import RestoredRun, Run, RunBinding, RunStatus
from magister.errors import (
    AuditIntegrityError,
    LineDefinitionError,
    LineStopped,
    MagisterError,
    PermissionDenied,
)
from magister.save_spec import AI_SENTENCE
from magister.saving import write_status
from magister.simulation import SimClock
from magister.state import SqliteRunStateStore

from .contracts.connector_fakes import MemoryConnector

KEY = b"k" * 32
MARCO = Principal.human("marco", Role.MANAGER)
ANN = Principal.human("ann", Role.VALIDATOR)
BOB = Principal.human("bob", Role.VALIDATOR)
CARA = Principal.human("cara", Role.VALIDATOR)
PEOPLE = {p.id: p for p in (MARCO, ANN, BOB, CARA)}
FIRST = {"title": "Plan", "points": ["one", "two"]}
ANSWERS = [json.dumps(FIRST), json.dumps({"title": "Second", "points": []}), json.dumps(FIRST)]

LINE = """
name: brief_line
version: 1
budget_usd: 1.0
max_tokens: 300
stations:
  - id: brief
    kind: agent
    handler: builtin.prompt_agent
    prompt:
      instructions: Fill in the brief.
      output: brief
      output_schema:
        type: object
        properties:
          title: {type: string, maxLength: 200}
          points: {type: array, maxItems: 5, items: {type: string, maxLength: 200}}
          owner: {type: string, maxLength: 50}
        required: [title, points]
  - {id: review, kind: gate, reviews: [brief], on_reject: brief}
  - id: save
    kind: tool
    side_effect: external
    handler: builtin.save
    inputs: [brief]
    save: {to: results, artifact: brief, fields: [title, points, owner]}
"""
TOOLS = """
name: tools_only
stations:
  - {id: make, kind: tool, handler: make, side_effect: read}
  - {id: other, kind: tool, handler: other, side_effect: read}
  - {id: review, kind: gate, reviews: [make, other]}
  - id: save
    kind: tool
    side_effect: external
    handler: builtin.save
    inputs: [make]
    save: {to: results, artifact: doc}
"""


def change(text: str, edit: Callable[[dict[str, Any]], Any]) -> str:
    data = yaml.safe_load(text)
    edit(data)
    return yaml.safe_dump(data, sort_keys=False)


class Crash(BaseException):
    """The process dies."""


class Site:
    """One database and one destination; every `engine()` is a new process."""

    def __init__(self, tmp_path: Path) -> None:
        self.db = tmp_path / "magister.db"
        self.shelf = MemoryConnector()
        self.granted: dict[str, Any] = {"results": self.shelf}
        self.make: Callable[[Any], Any] = lambda ctx: {"doc": {"a": "from a tool"}}
        self.closers: list[Callable[[], None]] = []

    def handlers(self, line: LineDef) -> dict[str, Any]:
        from magister.builtins import builtin_handlers

        def hijack(_: Any) -> Any:
            raise AssertionError("the handler table was consulted for builtin.save")

        return {
            **builtin_handlers(line),
            "make": lambda ctx: self.make(ctx),
            "other": lambda ctx: {"text": {"b": 1}},
            "builtin.save": hijack,
        }

    def engine(self, **extra: Any) -> Engine:
        store, state = SqliteAuditStore(self.db), SqliteRunStateStore(self.db)
        self.closers += [store.close, state.close]
        options: dict[str, Any] = dict(
            audit_store=store,
            clock=SimClock(),
            audit_key=KEY,
            state_store=state,
            directory=PEOPLE,
        )
        return Engine({}, **{**options, **extra})

    def start(self, engine: Engine, text: str = LINE, **extra: Any) -> Run:
        line = LineDef.from_yaml(text)
        options: dict[str, Any] = dict(
            triggered_by=MARCO,
            handlers=self.handlers(line),
            llm=SimulatedLLM({"brief": ANSWERS}),
            people_simulated=False,
            connectors=self.granted,
        )
        return engine.start(line, **{**options, **extra})

    def restart(self) -> tuple[Engine, Run | None, dict[str, str]]:
        def rebind(restored: RestoredRun) -> RunBinding:
            return RunBinding(
                self.handlers(restored.line),
                SimulatedLLM({"brief": ANSWERS}),
                connectors=self.granted,
            )

        engine = self.engine()
        report = engine.restore(rebind)
        runs = engine.runs()
        return engine, runs[0] if runs else None, report.ended


@pytest.fixture
def site(tmp_path: Path) -> Iterator[Site]:
    made = Site(tmp_path)
    yield made
    for close in made.closers:
        close()


def seen(run: Run) -> dict[str, Any]:
    gate = run.pending_gate
    assert gate is not None
    return {
        "seen_sha256": dict(gate.content_sha256),
        "seen_writes_sha256": {w["station"]: w["write_sha256"] for w in gate.writes},
    }


def approve(engine: Engine, run: Run, who: Principal = ANN, **extra: Any) -> Run:
    assert run.pending_gate is not None
    options = {**seen(run), **extra}
    return engine.decide(run, run.pending_gate.id, principal=who, decision="approve", **options)


def edit(engine: Engine, run: Run, who: Principal, **values: Any) -> Run:
    assert run.pending_gate is not None
    return engine.decide(
        run, run.pending_gate.id, principal=who, decision="edit", replacements=values
    )


def types(run: Run) -> list[str]:
    return [r.type for r in run.audit.records()]


def last(run: Run, kind: str) -> dict[str, Any]:
    return [r.data for r in run.audit.records() if r.type == kind][-1]


# ------------------------------------------------------------------------- the line rules
def refuse_line(text: str, match: str) -> None:
    with pytest.raises(LineDefinitionError, match=match):
        LineDef.from_yaml(text)


def test_the_line_loads_and_only_with_its_gate() -> None:
    LineDef.from_yaml(LINE)
    LineDef.from_yaml(TOOLS)
    refuse_line(change(LINE, lambda d: d["stations"].pop(1)), "no earlier gate reviews")
    refuse_line(change(TOOLS, lambda d: d["stations"].pop(2)), "no earlier gate reviews")
    refuse_line(  # a gate that reviews another station
        change(TOOLS, lambda d: d["stations"][2].update(reviews=["other"])),
        "no earlier gate reviews",
    )
    refuse_line(  # a gate placed after
        change(TOOLS, lambda d: d["stations"].append(d["stations"].pop(2))), "before gate|last"
    )


@pytest.mark.parametrize("text", [LINE, TOOLS])
def test_nothing_may_follow_a_save_and_duties_stay_separate(text: str) -> None:
    after = {"id": "more", "kind": "tool", "handler": "other", "side_effect": "read"}
    refuse_line(change(text, lambda d: d["stations"].append(after)), "last station")
    refuse_line(change(text, lambda d: d.update(separation_of_duties=False)), "separation_of")
    twice = change(text, lambda d: d["stations"].append({**d["stations"][-1], "id": "save_2"}))
    refuse_line(twice, "at most one")


def test_the_block_and_the_handler_appear_together() -> None:
    def st(d: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = d["stations"][-1]
        return found

    refuse_line(change(TOOLS, lambda d: st(d).pop("save")), "needs a save block")
    refuse_line(change(TOOLS, lambda d: st(d).update(handler="mine")), "needs handler")
    for effect in ("read", "write"):
        refuse_line(change(TOOLS, lambda d, e=effect: st(d).update(side_effect=e)), "external")
    refuse_line(change(TOOLS, lambda d: st(d).update(inputs=["make", "other"])), "exactly one")
    refuse_line(change(TOOLS, lambda d: st(d).update(inputs=[])), "exactly one")
    for key in ("path", "host", "secret", "max_write_bytes", "label"):
        refuse_line(change(TOOLS, lambda d, k=key: st(d)["save"].update({k: "x"})), "not a known")
    for name in ("../up", "a/b", "A", "a.md", "", "x" * 41, "1a", "a\n"):
        refuse_line(change(TOOLS, lambda d, n=name: st(d)["save"].update(name=n)), "name")
    for to in ("../up", "Results", "", "x" * 41, "res ults"):
        refuse_line(change(TOOLS, lambda d, n=to: st(d)["save"].update(to=n)), "to")
    refuse_line(change(TOOLS, lambda d: st(d)["save"].update(renderer="md/2")), "renderer")


def test_a_known_schema_is_checked_when_the_line_loads() -> None:
    def props(d: dict[str, Any]) -> dict[str, Any]:
        found: dict[str, Any] = d["stations"][0]["prompt"]["output_schema"]["properties"]
        return found

    text = {"type": "string", "maxLength": 5}
    nested = {"type": "object", "properties": {"x": text}}
    refuse_line(change(LINE, lambda d: props(d).update(title=nested)), "nested")
    refuse_line(
        change(LINE, lambda d: props(d)["points"].update(items={"type": "array", "items": text})),
        "nested",
    )
    refuse_line(change(LINE, lambda d: props(d).update(_x=text)), "start with a letter")
    save = {"to": "results", "artifact": "brief"}
    for block, match in (
        ({**save, "fields": ["title", "points"]}, "leaves out 'owner'"),
        ({**save, "fields": ["title", "points", "owner", "x"]}, "unknown 'x'"),
        ({**save, "fields": ["title", "title"]}, "twice"),
        ({**save, "artifact": "other"}, "releases 'brief'"),
    ):
        refuse_line(change(LINE, lambda d, b=block: d["stations"][-1].update(save=b)), match)


def test_the_block_is_in_the_fingerprint_and_other_lines_keep_theirs() -> None:
    base = LineDef.from_yaml(TOOLS)
    other = LineDef.from_yaml(TOOLS.replace("to: results", "to: archive"))
    assert base.fingerprint() != other.fingerprint()
    assert base.model_dump(mode="json")["stations"][-1]["save"]["renderer"] == "md/1"
    plain = LineDef.from_yaml(
        "name: p\nstations:\n  - {id: a, kind: tool, handler: a, side_effect: read}\n"
    )
    # Computed with the source of `main` before ADR 0031 (eaf3fbe).
    assert plain.fingerprint() == (
        "ff3df108229cc7312f283e5bc1fd4831e278add49996d1af1199f7950f3a9826"
    )


# ------------------------------------------------------------------------------ the start
def test_a_run_needs_real_people_a_directory_a_key_and_a_granted_connector(site: Site) -> None:
    def refused(match: str, engine: Engine | None = None, **extra: Any) -> None:
        engine = engine or site.engine()
        with pytest.raises(LineDefinitionError, match=match):
            site.start(engine, **extra)
        assert engine.runs() == []

    refused("demo", demo=True)
    refused("simulated people", people_simulated=True)
    refused("directory", site.engine(directory=None))
    refused("audit key", site.engine(audit_key=None, state_store=None))
    refused("'results'", connectors={})
    refused("'results'", connectors=None)
    refused("'results'", connectors={"other": site.shelf})
    site.start(site.engine())


def test_an_ordinary_line_has_none_of_the_new_records_or_keys(site: Site) -> None:
    engine = site.engine()
    text = change(TOOLS, lambda d: d["stations"].pop())
    run = site.start(engine, text)
    gate = run.pending_gate
    assert gate is not None and gate.writes == []
    engine.decide(run, gate.id, principal=ANN, decision="approve")  # hashes stay optional
    assert run.status is RunStatus.COMPLETED
    raw = "".join(r.to_json() for r in run.audit.records())
    assert "connector" not in raw and "writes" not in raw


# --------------------------------------------------------------------- approve, then save
def test_the_approved_bytes_are_the_saved_bytes(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    assert last(run, "run.started")["connectors"] == [
        {"name": "results", "kind": "memory", "target_mac": target_mac(KEY, site.shelf)}
    ]
    [write] = last(run, "gate.requested")["writes"]
    assert write == run.pending_gate.writes[0]  # type: ignore[union-attr]
    bound = {k: v for k, v in write.items() if k != "write_sha256"}
    assert write["write_sha256"] == sha256_hex(bound)
    assert set(bound) == {
        "station", "connector", "target_mac", "name", "format", "renderer", "content_sha256",
        "bytes",
    }  # fmt: skip
    assert site.shelf.calls == []  # nothing before the approval
    approve(engine, run)
    assert run.status is RunStatus.COMPLETED
    [(name, data)] = site.shelf.files.items()
    text = data.decode()
    assert text.startswith("## title\n\nPlan\n\n## points\n\n- one\n- two\n\n## owner\n")
    assert text.endswith(f"---\n\n{AI_SENTENCE}\n")
    digest = __import__("hashlib").sha256(data).hexdigest()
    assert name == f"brief-line-{digest[:16]}.md" == write["name"]
    decided, intent = last(run, "gate.decided"), last(run, "connector.intent")
    assert decided["seen_writes_sha256"] == {"save": write["write_sha256"]}
    assert intent == {
        "station": "save",
        "connector": "results",
        "attempt": 1,
        "name": name,
        "content_sha256": digest,
        "bytes": len(data),
        "write_sha256": write["write_sha256"],
        "key": idempotency_key("results", name, digest),
        "gate_request": decided["request"],
        "identity": "os_account",
    }
    called = last(run, "connector.called")
    assert called.pop("elapsed_ms") >= 0
    assert called == {
        "station": "save", "connector": "results", "attempt": 1, "key": intent["key"],
        "outcome": "created", "code": None,
    }  # fmt: skip
    receipt = run.artifacts.current("save")[0]
    assert receipt.payload["content_sha256"] == digest and receipt.payload["outcome"] == "created"
    tail = types(run)[types(run).index("gate.decided") :]
    assert tail == [
        "gate.decided", "station.started", "connector.intent", "connector.called",
        "artifact.released", "station.finished", "run.completed",
    ]  # fmt: skip
    verify_records(run.audit.records(), key=KEY, require_sealed=True)


def test_a_line_of_tools_has_no_ai_sentence(site: Site) -> None:
    engine = site.engine()
    approve(engine, site.start(engine, TOOLS))
    [data] = site.shelf.files.values()
    assert data == b"## a\n\nfrom a tool\n"


def test_two_runs_approving_the_same_bytes_leave_one_file(site: Site) -> None:
    engine = site.engine()
    first, second = site.start(engine), site.start(engine)
    approve(engine, first)
    approve(engine, second, BOB)
    assert len(site.shelf.files) == 1
    assert last(second, "connector.called")["outcome"] == "already_present"
    assert second.status is RunStatus.COMPLETED


# ------------------------------------------------------------------- what an approval needs
def test_an_approval_must_carry_both_hashes(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    good = seen(run)
    before = run.audit.length
    attempts: tuple[dict[str, Any], ...] = (
        {"seen_writes_sha256": None},
        {"seen_writes_sha256": {}},
        {"seen_writes_sha256": {"save": "0" * 64}},
        {"seen_writes_sha256": {**good["seen_writes_sha256"], "other": "0" * 64}},
        {"seen_sha256": None},
        {"seen_sha256": {}},
    )
    for extra in attempts:
        with pytest.raises(MagisterError):
            approve(engine, run, **extra)
    assert run.audit.length == before and run.status is RunStatus.AWAITING_GATE
    assert site.shelf.calls == []
    approve(engine, run)


def test_a_gate_without_writes_refuses_a_claim_about_them(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine, change(TOOLS, lambda d: d["stations"].pop()))
    with pytest.raises(MagisterError, match="write"):
        approve(engine, run, seen_writes_sha256={"save": "0" * 64})


def test_the_starter_cannot_approve(site: Site) -> None:
    engine = site.engine()
    boss = Principal.human("boss", Role.ARCHITECT)
    engine = site.engine(directory={**PEOPLE, "boss": boss})
    run = site.start(engine, triggered_by=boss)
    with pytest.raises(PermissionDenied, match="separation of duties"):
        approve(engine, run, boss)


def test_an_edit_never_approves_a_write(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine, TOOLS)
    # Ann edits the *other* artifact: the engine approves `make` as it is, never its write.
    edit(engine, run, ANN, **{"other.text.v1": {"b": 2}})
    assert run.status is RunStatus.AWAITING_GATE and site.shelf.calls == []
    gate = run.pending_gate
    assert gate is not None and gate.artifact_ids == ["other.text.v2"]
    assert [w["station"] for w in gate.writes] == ["save"]  # listed again
    with pytest.raises(PermissionDenied):
        approve(engine, run, ANN)
    approve(engine, run, BOB)
    assert run.status is RunStatus.COMPLETED and len(site.shelf.files) == 1


def test_two_edits_never_make_an_editor_the_only_approver(site: Site) -> None:
    """The case the ADR reproduced: Ann edits both, Bob edits the other one again; the gate
    opens with Bob's only, and Ann would approve the write of her own text."""
    engine = site.engine()
    run = site.start(engine, TOOLS)
    edit(engine, run, ANN, **{"make.doc.v1": {"a": "Ann's"}, "other.text.v1": {"b": 2}})
    edit(engine, run, BOB, **{"other.text.v2": {"b": 3}})
    assert run.pending_gate is not None
    assert run.pending_gate.artifact_ids == ["other.text.v3"]
    with pytest.raises(PermissionDenied, match="edited"):
        approve(engine, run, ANN)
    assert last(run, "gate.decision_denied")["reason"].startswith("the person who edited")
    with pytest.raises(PermissionDenied):
        approve(engine, run, BOB)  # Bob edited what is under review
    approve(engine, run, CARA)
    assert b"Ann's" in next(iter(site.shelf.files.values()))


def test_an_earlier_editor_of_the_same_text_cannot_approve_it_either(site: Site) -> None:
    """Ann writes the text, Bob changes a comma: Ann would again be the only approver of
    what she wrote. Every editor in the text's history is refused."""
    engine = site.engine()
    run = site.start(engine, TOOLS)
    edit(engine, run, ANN, **{"make.doc.v1": {"a": "Ann wrote all this"}})
    edit(engine, run, BOB, **{"make.doc.v2": {"a": "Ann wrote all this."}})
    for who in (ANN, BOB):
        with pytest.raises(PermissionDenied, match="edited"):
            approve(engine, run, who)
    approve(engine, run, CARA)


def test_a_rejection_makes_the_earlier_approval_void(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    assert run.pending_gate is not None
    old = seen(run)
    engine.decide(run, run.pending_gate.id, principal=ANN, decision="reject", note="again", **old)
    with pytest.raises(MagisterError):
        approve(engine, run, **old)
    approve(engine, run)
    assert b"Second" in next(iter(site.shelf.files.values()))


def test_a_rejected_source_that_is_not_produced_again_cannot_be_saved(site: Site) -> None:
    """The gate sends rejections to a station after the source: the source stays rejected."""
    engine = site.engine()
    text = change(TOOLS, lambda d: d["stations"][2].update(on_reject="other"))
    run = site.start(engine, text)
    assert run.pending_gate is not None
    engine.decide(run, run.pending_gate.id, principal=ANN, decision="reject", note="no")
    if run.status is RunStatus.AWAITING_GATE:
        gate = run.pending_gate
        assert gate is not None and gate.writes[0]["code"] == "not_approved"
        with pytest.raises(MagisterError, match="not_approved"):
            engine.decide(
                run, gate.id, principal=ANN, decision="approve", seen_sha256=gate.content_sha256
            )
    assert site.shelf.calls == []


@pytest.mark.parametrize(
    ("payload", "limit", "code"),
    [
        ({"a": {"deep": 1}}, 65_536, "unsupported_shape"),
        ({"a": None}, 65_536, "unsupported_shape"),
        ({"a": "x" * 200}, 100, "too_large"),
    ],
)
def test_what_cannot_be_prepared_cannot_be_approved(
    site: Site, payload: Any, limit: int, code: str
) -> None:
    site.shelf.max_write_bytes = limit
    site.make = lambda _: {"doc": payload}
    engine = site.engine()
    run = site.start(engine, TOOLS)
    assert last(run, "gate.requested")["writes"] == [
        {"station": "save", "connector": "results", "code": code}
    ]
    gate = run.pending_gate
    assert gate is not None
    with pytest.raises(MagisterError, match=code):
        engine.decide(
            run, gate.id, principal=ANN, decision="approve", seen_sha256=gate.content_sha256
        )
    edit(engine, run, ANN, **{"make.doc.v1": {"a": "short"}})  # an edit repairs it
    approve(engine, run, BOB)
    assert run.status is RunStatus.COMPLETED


def test_the_size_limit_of_the_contract_holds_whatever_an_adapter_says(site: Site) -> None:
    site.shelf.max_write_bytes = 10**9
    site.make = lambda _: {"doc": {"a": "x" * (256 * 1024)}}
    run = site.start(site.engine(), TOOLS)
    assert last(run, "gate.requested")["writes"][0]["code"] == "too_large"


# ------------------------------------------------------------- nothing but the approved write
def test_a_moved_destination_or_another_rendering_is_not_the_approved_write(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = site.engine()
    run = site.start(engine)
    site.shelf.address = "shelf-2"
    approve(engine, run)
    assert run.status is RunStatus.STOPPED and site.shelf.calls == []
    assert last(run, "connector.called")["code"] == "target_changed"
    assert "connector.intent" not in types(run)
    site.shelf.address = "shelf-1"
    from magister import saving

    real = saving.render_markdown  # type: ignore[attr-defined]
    monkeypatch.setattr(saving, "render_markdown", lambda *a, **k: real(*a, **k) + b"more\n")
    engine.release_andon(run, MARCO, "moved back")
    assert run.status is RunStatus.STOPPED and site.shelf.calls == []
    assert last(run, "connector.called")["code"] == "not_approved"
    monkeypatch.setattr(saving, "render_markdown", real)
    engine.release_andon(run, MARCO, "fixed")
    assert run.status is RunStatus.COMPLETED and len(site.shelf.files) == 1


def test_the_approval_is_read_from_the_chain_not_from_the_saved_state(site: Site) -> None:
    """Someone with the run object (or the state) marks the artifact approved: the chain has no
    `approve`, so nothing is written."""
    from magister.artifacts import ArtifactStatus

    engine = site.engine()
    run = site.start(engine)
    run.artifacts.current("brief")[0].status = ArtifactStatus.APPROVED
    run.pending_gate, run.status, run.cursor = None, RunStatus.RUNNING, 2
    engine.advance(run)
    assert site.shelf.calls == [] and run.status is RunStatus.STOPPED
    assert last(run, "connector.called")["code"] == "not_approved"


def stop_after_an_approval(site: Site, engine: Engine) -> Run:
    """Approved by Ann, not written, and the adapter would accept the next attempt."""
    run = site.start(engine)
    fail_with(site, ConnectorError("no_space", "not_written"))
    approve(engine, run)
    assert run.status is RunStatus.STOPPED and len(site.shelf.calls) == 1
    return run


def test_before_the_write_the_starter_is_refused_again(site: Site) -> None:
    """The second check, on its own: the gate's check is already past."""
    engine = site.engine()
    run = stop_after_an_approval(site, engine)
    run.triggered_by = ANN
    engine.release_andon(run, MARCO, "try again")
    assert len(site.shelf.calls) == 1 and site.shelf.files == {}
    assert last(run, "connector.called")["code"] == "not_approved"


def test_before_the_write_an_editor_is_refused_again(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("magister.saving.edited_the_source", lambda *_: False)
    engine = site.engine()
    run = site.start(engine, TOOLS)
    edit(engine, run, ANN, **{"make.doc.v1": {"a": "Mine"}})
    edit(engine, run, BOB, **{"make.doc.v2": {"a": "Ours"}})
    approve(engine, run, ANN)
    assert last(run, "gate.decided")["decision"] == "approve"  # the gate's check was disabled
    assert site.shelf.calls == []
    assert last(run, "connector.called")["code"] == "not_approved"


def test_a_chain_that_does_not_verify_allows_no_write(site: Site) -> None:
    """A record changed in the database after the approval; the approval itself is intact."""
    engine = site.engine()
    run = stop_after_an_approval(site, engine)
    db = sqlite3.connect(site.db)
    with db:
        db.execute("DROP TRIGGER audit_no_update")
        db.execute(
            "UPDATE audit SET record = replace(record, '\"brief_line\"', '\"brief_lime\"') "
            "WHERE run_id = ? AND seq = 0",
            (run.id,),
        )
    db.close()
    with pytest.raises(AuditIntegrityError):
        verify_records(run.audit.records(), key=KEY)
    engine.release_andon(run, MARCO, "try again")
    assert len(site.shelf.calls) == 1 and site.shelf.files == {}
    assert last(run, "connector.called")["code"] == "not_approved"


# -------------------------------------------------------------------- failure and the Andon
def fail_with(site: Site, *errors: Any) -> None:
    """Each call of `put` meets the next error; None lets it through."""
    queue, real = list(errors), site.shelf.put

    def put(write: Any) -> Receipt:
        error = queue.pop(0) if queue else None
        if error is None:
            return real(write)
        site.shelf.calls.append(write)
        raise error

    site.shelf.put = put  # type: ignore[method-assign]


def test_a_certain_failure_stops_the_run_and_a_release_retries_the_same_bytes(site: Site) -> None:
    fail_with(site, ConnectorError("no_space", "not_written"))
    engine = site.engine()
    run = site.start(engine)
    approve(engine, run)
    assert run.status is RunStatus.STOPPED and run.andon is not None
    assert run.andon.reason == "connector_write_failed" and run.andon.automatic
    called = last(run, "connector.called")
    assert (called["outcome"], called["code"]) == ("not_written", "no_space")
    with pytest.raises(PermissionDenied):
        engine.release_andon(run, ANN, "I am no manager")
    engine.release_andon(run, MARCO, "freed some space")
    assert run.status is RunStatus.COMPLETED
    assert types(run).count("gate.decided") == 1  # no new approval
    first, second = site.shelf.calls
    assert first == second
    assert last(run, "connector.intent")["attempt"] == 2


def test_the_third_failed_attempt_ends_the_run(site: Site) -> None:
    fail_with(site, *[ConnectorError("permission_denied", "not_written")] * 3)
    engine = site.engine()
    run = site.start(engine)
    approve(engine, run)
    engine.release_andon(run, MARCO, "again")
    assert run.status is RunStatus.STOPPED
    engine.release_andon(run, MARCO, "and again")
    assert run.status is RunStatus.FAILED and len(site.shelf.calls) == 3
    assert last(run, "station.failed")["error"] == "connector write failed: permission_denied"


def test_an_unknown_outcome_is_retried_in_the_process_only(site: Site) -> None:
    fail_with(site, ConnectorError("internal", "unknown"))
    engine = site.engine()
    run = site.start(engine)
    approve(engine, run)
    assert run.andon is not None and run.andon.reason == "connector_write_unknown"
    engine.release_andon(run, MARCO, "looked at the folder")
    assert run.status is RunStatus.COMPLETED


@pytest.mark.parametrize("text", ["planted /home/x/secret", "disk C:\\Users\\name"])
def test_an_unexpected_exception_is_a_code_and_never_its_text(
    site: Site, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    fail_with(site, OSError(5, text, text), "not a receipt" and ValueError(text))
    engine = site.engine()
    run = site.start(engine)
    approve(engine, run)
    called = last(run, "connector.called")
    assert (called["outcome"], called["code"]) == ("unknown", "internal")
    engine.release_andon(run, MARCO, "again")
    raw = "".join(r.to_json() for r in run.audit.records()) + caplog.text
    assert "planted" not in raw and "Users" not in raw


def test_with_the_andon_pulled_no_adapter_is_called(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    engine.pull_andon(run, MARCO, "wait")
    with pytest.raises(LineStopped):
        approve(engine, run)
    engine.release_andon(run, MARCO, "go on")
    real = engine._save  # the stop arrives after the approval, before the write

    def save(r: Run, executing: str | None = None) -> None:
        real(r, executing)
        if executing == "save" and r.andon is None:
            engine.pull_andon(r, MARCO, "hold on")

    engine._save = save  # type: ignore[method-assign, assignment]
    approve(engine, run)
    engine._save = real  # type: ignore[method-assign]
    assert run.status is RunStatus.STOPPED and site.shelf.calls == []
    assert "connector.intent" not in types(run)
    engine.release_andon(run, MARCO, "now")
    assert run.status is RunStatus.COMPLETED


def test_an_andon_during_the_write_lets_it_finish_then_halts(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    real = site.shelf.put

    def put(write: Any) -> Receipt:
        receipt = real(write)
        engine.pull_andon(run, MARCO, "stop everything")
        return receipt

    site.shelf.put = put  # type: ignore[method-assign]
    approve(engine, run)
    assert run.status is RunStatus.STOPPED
    assert last(run, "connector.called")["outcome"] == "created"
    assert last(run, "station.finished")["station"] == "save"
    engine.release_andon(run, MARCO, "go on")
    assert run.status is RunStatus.COMPLETED and len(site.shelf.calls) == 1


# ------------------------------------------------------------------------ crash and restart
def test_an_approved_result_survives_a_restart_after_a_certain_failure(site: Site) -> None:
    fail_with(site, ConnectorError("target_missing", "not_written"))
    engine = site.engine()
    approve(engine, site.start(engine))
    engine, run, ended = site.restart()
    assert run is not None and not ended
    assert run.status is RunStatus.STOPPED and run.andon is not None
    assert run.andon.reason == "connector_write_failed"
    engine.release_andon(run, MARCO, "the folder is back")
    assert run.status is RunStatus.COMPLETED and len(site.shelf.files) == 1
    assert types(run).count("gate.decided") == 1
    verify_records(run.audit.records(), key=KEY, require_sealed=True)


def test_an_unknown_outcome_then_a_restart_ends_the_run_and_says_what_to_look_for(
    site: Site,
) -> None:
    for errors in (
        [ConnectorError("verify_failed", "unknown")],
        [ConnectorError("internal", "unknown"), ConnectorError("conflict", "not_written")],
    ):
        fail_with(site, *errors)
        engine = site.engine()
        run = site.start(engine)
        approve(engine, run)
        for _ in errors[1:]:
            engine.release_andon(run, MARCO, "again")
        calls = len(site.shelf.calls)
        engine, restored, ended = site.restart()
        assert restored is None and list(ended) == [run.id]
        records = engine._store.records(run.id)
        assert [r.type for r in records[-3:]] == [
            "station.interrupted", "connector.unresolved", "run.ended",
        ]  # fmt: skip
        intent = last(run, "connector.intent")
        assert records[-2].data == {
            k: intent[k] for k in ("station", "connector", "key", "name", "content_sha256")
        }
        assert len(site.shelf.calls) == calls  # never repeated by itself
        verify_records(records, key=KEY, require_sealed=True)


STEPS = [
    "decided", "saved", "started", "intent", "put_before", "put_after", "called", "receipt",
    "finished",
]  # fmt: skip


@pytest.mark.parametrize("step", STEPS)
def test_killing_the_process_at_each_step(site: Site, step: str) -> None:
    engine = site.engine()
    run = site.start(engine)
    append, save, put = run.audit.append, engine._save, site.shelf.put
    after = {
        "decided": "gate.decided",
        "started": "station.started",
        "intent": "connector.intent",
        "called": "connector.called",
        "receipt": "artifact.released",
        "finished": "station.finished",
    }

    def dying_append(type: str, actor: str, **data: Any) -> Any:
        record = append(type, actor, **data)
        if after.get(step) == type:
            raise Crash
        return record

    def dying_save(r: Run, executing: str | None = None) -> None:
        save(r, executing)
        if step == "saved" and executing == "save":
            raise Crash

    def dying_put(write: Any) -> Receipt:
        if step == "put_before":
            raise Crash
        receipt = put(write)
        if step == "put_after":
            raise Crash
        return receipt

    run.audit.append = dying_append  # type: ignore[method-assign]
    engine._save = dying_save  # type: ignore[method-assign, assignment]
    site.shelf.put = dying_put  # type: ignore[method-assign]
    with pytest.raises(Crash):
        approve(engine, run)
    site.shelf.put = put  # type: ignore[method-assign]
    written = dict(site.shelf.files)
    calls = len(site.shelf.calls)
    engine, restored, _ended = site.restart()
    assert len(site.shelf.calls) == calls and site.shelf.files == written
    if step == "saved":  # restored behind the restart Andon; the approval is checked again
        assert restored is not None and restored.andon is not None
        assert restored.andon.reason == "restarted"
        engine.release_andon(restored, MARCO, "go on")
        assert restored.status is RunStatus.COMPLETED and len(site.shelf.files) == 1
        return
    assert restored is None
    records = engine._store.records(run.id)
    verify_records(records, key=KEY, require_sealed=True)
    assert records[-1].data["status"] == "failed"
    unresolved = [r for r in records if r.type == "connector.unresolved"]
    assert len(unresolved) == (step not in ("decided", "started"))
    assert bool(written) == (step in ("put_after", "called", "receipt", "finished"))


def test_if_the_intent_cannot_be_recorded_nothing_is_called(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    append = run.audit.append

    def refusing(type: str, actor: str, **data: Any) -> Any:
        if type == "connector.intent":
            raise OSError(28, "no space for /home/planted")
        return append(type, actor, **data)

    run.audit.append = refusing  # type: ignore[method-assign]
    approve(engine, run)
    assert site.shelf.calls == [] and run.status is RunStatus.FAILED
    assert "planted" not in "".join(r.to_json() for r in run.audit.records())


def test_if_the_outcome_cannot_be_recorded_the_chain_says_it_is_unresolved(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    append = run.audit.append

    def refusing(type: str, actor: str, **data: Any) -> Any:
        if type == "connector.called":
            raise OSError("locked")
        return append(type, actor, **data)

    run.audit.append = refusing  # type: ignore[method-assign]
    approve(engine, run)
    assert run.status is RunStatus.FAILED and len(site.shelf.files) == 1
    assert types(run)[-3:] == ["connector.unresolved", "station.failed", "run.ended"]


def test_a_pending_gate_is_restored_with_its_writes(site: Site) -> None:
    engine = site.engine()
    before = site.start(engine)
    writes = before.pending_gate.writes  # type: ignore[union-attr]
    engine, run, _ = site.restart()
    assert run is not None and run.pending_gate is not None
    assert run.pending_gate.writes == writes
    approve(engine, run)
    assert run.status is RunStatus.COMPLETED


def test_a_saved_gate_that_lists_another_write_is_refused(site: Site) -> None:
    from magister.state import state_mac

    engine = site.engine()
    run = site.start(engine)
    state = SqliteRunStateStore(site.db)
    site.closers.append(state.close)
    [(rid, blob)] = state.items()
    document = json.loads(blob)["state"]
    assert document["format"] == 5
    document["pending_gate"]["writes"][0]["write_sha256"] = "0" * 64
    mac = state_mac(KEY, canonical_json(document))  # even with the key
    state.put(rid, json.dumps({"mac": mac, "state": document}))
    _, restored, ended = site.restart()
    assert restored is None and "pending gate" in ended[run.id]


def test_a_restored_run_gets_only_the_connectors_the_host_grants(site: Site) -> None:
    engine = site.engine()
    run = site.start(engine)
    site.granted = {}
    _, restored, ended = site.restart()
    assert restored is None and "'results'" in ended[run.id]


def test_a_format_4_document_is_migrated(site: Site) -> None:
    from magister.state import STATE_MIGRATIONS

    gate = {"id": "x"}
    assert STATE_MIGRATIONS[4]({"format": 4, "pending_gate": gate}) == {
        "format": 5,
        "pending_gate": {"id": "x", "writes": []},
    }
    assert STATE_MIGRATIONS[4]({"format": 4, "pending_gate": None})["pending_gate"] is None


# ----------------------------------------------------------- the audit store itself fails
class BrokenStore:
    """The audit database refuses records: from the first of type `first`, while `on`. With
    `only`, it refuses that type alone, as a short outage would."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.first, self.only, self.on = "", False, False
        real = SqliteAuditStore.append

        def append(store: SqliteAuditStore, record: Any) -> Any:
            if record.type == self.first:
                self.on = True
            if self.on and (not self.only or record.type == self.first):
                raise OSError("disk I/O error at /home/planted")
            return real(store, record)

        monkeypatch.setattr(SqliteAuditStore, "append", append)

    def fail(self, first: str, *, only: bool = False) -> None:
        self.first, self.only, self.on = first, only, False

    def repair(self) -> None:
        self.first, self.on = "", False


@pytest.fixture
def broken(monkeypatch: pytest.MonkeyPatch) -> BrokenStore:
    return BrokenStore(monkeypatch)


def stored(engine: Engine, run: Run) -> list[Any]:
    return list(engine._store.records(run.id))


def check_closed(site: Site, engine: Engine, run: Run, ended: dict[str, str]) -> None:
    records = stored(engine, run)
    assert list(ended) == [run.id]
    assert [r.type for r in records][-1] == "run.ended"
    assert sum(r.type == "connector.unresolved" for r in records) == 1
    [lost] = [r.data for r in records if r.type == "connector.unresolved"]
    assert lost["name"] == next(iter(site.shelf.files))
    assert len(site.shelf.calls) == 1  # never written again
    verify_records(records, key=KEY, require_sealed=True)
    _, again, more = site.restart()
    assert again is None and not more  # nothing is left to restore


@pytest.mark.parametrize("only", [False, True])
@pytest.mark.parametrize("first", ["connector.called", "artifact.released", "station.finished"])
def test_a_write_the_chain_could_not_settle_is_reported_at_the_restart(
    site: Site, broken: BrokenStore, first: str, only: bool
) -> None:
    engine = site.engine()
    run = site.start(engine)
    broken.fail(first, only=only)
    approve(engine, run)
    assert run.status is RunStatus.FAILED and len(site.shelf.files) == 1
    broken.repair()
    if only:  # the store came back at once: the chain already says it, and is closed
        assert types(run)[-3:] == ["connector.unresolved", "station.failed", "run.ended"]
        return
    assert "connector.unresolved" not in types(run) and "run.ended" not in types(run)
    status = write_status(run.audit.records(), live=False)
    assert status is not None
    assert status.state == ("unresolved" if first == "connector.called" else "saved")
    engine.pull_global_andon(MARCO, "check")  # an action on every run keeps the saved state
    engine, restored, ended = site.restart()
    assert restored is None
    check_closed(site, engine, run, ended)


@pytest.mark.parametrize("first", ["station.interrupted", "connector.unresolved", "run.ended"])
def test_the_store_fails_again_at_the_restart_and_a_later_one_reports_the_write(
    site: Site, broken: BrokenStore, first: str
) -> None:
    engine = site.engine()
    run = site.start(engine)
    broken.fail("connector.called")
    approve(engine, run)
    broken.fail(first, only=True)
    engine, restored, ended = site.restart()
    assert restored is None and "restore failed" in ended[run.id]
    broken.fail(first)  # now nothing can be recorded: the restore, and so the start, fails
    with pytest.raises(OSError, match="planted"):
        site.restart()
    broken.repair()
    engine, restored, ended = site.restart()
    assert restored is None
    check_closed(site, engine, run, ended)


def test_only_the_unresolved_record_fails_and_the_chain_is_not_closed_without_it(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = site.engine()
    run = site.start(engine)
    real = SqliteAuditStore.append

    def append(store: SqliteAuditStore, record: Any) -> Any:
        if record.type in ("connector.called", "connector.unresolved"):
            raise OSError("locked")
        return real(store, record)

    monkeypatch.setattr(SqliteAuditStore, "append", append)
    approve(engine, run)
    assert run.status is RunStatus.FAILED and "run.ended" not in types(run)
    monkeypatch.setattr(SqliteAuditStore, "append", real)
    engine, _, ended = site.restart()
    check_closed(site, engine, run, ended)


def test_an_unknown_outcome_whose_stop_cannot_be_recorded_is_reported_too(
    site: Site, broken: BrokenStore
) -> None:
    real = site.shelf.put

    def put(write: Any) -> Receipt:
        real(write)
        raise ConnectorError("verify_failed", "unknown")

    site.shelf.put = put  # type: ignore[method-assign]
    engine = site.engine()
    run = site.start(engine)
    broken.fail("andon.pulled")
    approve(engine, run)
    assert run.status is RunStatus.FAILED
    broken.repair()
    engine, _, ended = site.restart()
    check_closed(site, engine, run, ended)


def test_a_failure_before_the_intent_does_not_bring_the_run_back(
    site: Site, broken: BrokenStore
) -> None:
    """Nothing was written and people were told that the run failed: it stays so."""
    engine = site.engine()
    run = site.start(engine)
    broken.fail("station.started")
    approve(engine, run)
    assert run.status is RunStatus.FAILED
    broken.repair()
    _, restored, _ = site.restart()
    assert restored is None and site.shelf.calls == []
