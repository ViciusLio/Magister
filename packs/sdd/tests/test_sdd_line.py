from __future__ import annotations

import dataclasses
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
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
    SimulatedLLM,
    StationKind,
)
from magister.audit import sha256_hex
from magister.errors import LineDefinitionError
from magister.llm import LLMResponse
from magister_sdlc.api import shown_context

from conftest import POSIX, runner
from magister_sdd import demo
from magister_sdd.demo import REQUEST, STARTER, VALIDATOR, line, prepare_repo, run_demo, script
from magister_sdd.handlers import Workspace, make_handlers

# ------------------------------------------------------------------ helpers
Policy = Callable[[Run, str, int], tuple[Decision, str, dict[str, Any] | None]]


def approve_all(run: Run, gate: str, n: int) -> tuple[Decision, str, dict[str, Any] | None]:
    return Decision.APPROVE, "ok", None


def drive(
    tmp: Path,
    policy: Policy = approve_all,
    *,
    llm: Any = None,
    request: dict[str, Any] | None = None,
    before_start: Callable[[Path], None] | None = None,
) -> tuple[Run, Workspace]:
    repo = prepare_repo(tmp)
    if before_start is not None:
        before_start(repo)
    fake = runner()
    ws = (
        Workspace(repo=repo, outbox=tmp / "outbox")
        if fake is None
        else Workspace(repo=repo, outbox=tmp / "outbox", check_runner=fake)
    )
    engine = Engine(
        make_handlers(ws),
        llm=llm or script(),
        audit_store=MemoryAuditStore(),
        clock=SimClock(),
        people_simulated=True,
    )
    run = engine.start(line(), triggered_by=STARTER, initial={"request": request or REQUEST})
    seen_gates: dict[str, int] = {}
    while run.status is RunStatus.AWAITING_GATE and run.pending_gate is not None:
        gate = run.pending_gate.gate_id
        seen_gates[gate] = seen_gates.get(gate, 0) + 1
        decision, note, edit = policy(run, gate, seen_gates[gate])
        engine.decide(
            run,
            run.pending_gate.id,
            principal=VALIDATOR,
            decision=decision,
            note=note,
            replacements=edit,
            seen_sha256=dict(run.pending_gate.content_sha256),
            seen_context_sha256=shown_context(run, gate),
        )
        if decision is Decision.EDIT:  # a second person approves the edit
            assert run.pending_gate is not None
            engine.decide(
                run,
                run.pending_gate.id,
                principal=Principal.human("paolo", Role.VALIDATOR),
                decision=Decision.APPROVE,
                note="edit reviewed",
            )
    run.audit.verify()
    return run, ws


def failures(run: Run) -> list[str]:
    return [str(r.data["error"]) for r in run.audit.records() if r.type == "station.failed"]


def decided(run: Run) -> list[tuple[str, str]]:
    return [
        (str(r.data["gate"]), str(r.data["decision"]))
        for r in run.audit.records()
        if r.type == "gate.decided"
    ]


def executions(run: Run, station: str) -> int:
    return sum(
        1
        for r in run.audit.records()
        if r.type == "station.started" and r.data["station"] == station
    )


# ------------------------------------------------------------------ the line
def test_line_shape_and_rework_targets() -> None:
    ln = line()
    gates = {s.id: s.on_reject for s in ln.stations if s.kind is StationKind.GATE}
    assert gates == {
        "gate_requirements": "requirements",
        "gate_design": "requirements",
        "gate_tasks": "design",
        "gate_code": "requirements",
        "gate_release": "end",
    }
    assert ln.station("checks").side_effect.value == "external"
    assert ln.station("publish").side_effect.value == "external"


def test_a_gate_cannot_be_removed_by_configuration() -> None:
    """Dropping gate_code leaves AI code feeding an external step: the engine refuses."""
    data = line().model_dump(mode="json")
    data["stations"] = [s for s in data["stations"] if s["id"] != "gate_code"]
    with pytest.raises(LineDefinitionError, match="no earlier gate reviews"):
        LineDef.from_dict(data)


# ------------------------------------------------------------------ demo personas
def test_careful_reworks_the_spec_and_publishes(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path, check_runner=runner())
    assert res.run.status is RunStatus.COMPLETED, failures(res.run)
    assert ("gate_code", "reject") in decided(res.run)
    # spec rework: everything from the requirements ran twice, and every gate decided twice
    for station in ("requirements", "design", "tasks", "implement"):
        assert executions(res.run, station) == 2
    assert executions(res.run, "request") == executions(res.run, "steering") == 1
    folder = res.outbox / "SHOP-7"
    spec = folder / ".kiro" / "specs" / "free-shipping-from-50-eur"
    assert {p.name for p in spec.iterdir()} == {
        "requirements.md",
        "design.md",
        "tasks.md",
        "traceability.md",
    }
    assert "REQ-2.AC-1" in (spec / "requirements.md").read_text(encoding="utf-8")
    assert "- [x] T-3" in (spec / "tasks.md").read_text(encoding="utf-8")
    assert "verified: 3 (100.0%)" in res.matrices[0]
    pr = json.loads((folder / "SHOP-7.pr.json").read_text(encoding="utf-8"))
    assert "total == 0" in pr["changes"][0]["content"]
    assert "verified: 3/3" in pr["description"]


def test_rework_note_reaches_every_later_agent(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path, check_runner=runner())
    [req] = [a for a in res.run.artifacts.current("requirements") if a.name == "rework_notes"]
    assert req.payload == [demo.REWORK_NOTE]
    # the simulator answered the second design, tasks and code only because the note was in
    # each agent's feedback section (When(..., section="feedback")): otherwise the run fails.
    assert res.run.status is RunStatus.COMPLETED


def test_rubberstamp_cannot_publish_a_failing_check(tmp_path: Path) -> None:
    res = run_demo("rubberstamp", tmp_path, check_runner=runner())
    assert res.run.status is RunStatus.FAILED
    assert not res.published
    assert all(d == "approve" for _, d in decided(res.run))
    [error] = failures(res.run)
    assert "not published" in error and "check_shipping.py" in error
    assert "verify no criterion" in error


def test_original_repository_is_never_modified(tmp_path: Path) -> None:
    run_demo("careful", tmp_path, check_runner=runner())
    assert "return FLAT_FEE" in (tmp_path / "repo" / "shipping.py").read_text(encoding="utf-8")
    assert "FREE_FROM" not in (tmp_path / "repo" / "shipping.py").read_text(encoding="utf-8")


def test_steering_is_hashed_and_recorded(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path, check_runner=runner())
    arts = {a.name: a for a in res.run.artifacts.current("steering")}
    files = arts["files"].payload
    assert [f["name"] for f in files] == ["product.md", "structure.md", "tech.md"]
    assert arts["steering_sha256"].payload == sha256_hex([[f["name"], f["sha256"]] for f in files])
    released = {
        r.data["artifact"]: r.data["content_sha256"]
        for r in res.run.audit.records()
        if r.type == "artifact.released"
    }
    assert released[arts["files"].id] == arts["files"].content_hash


# ------------------------------------------------------------------ rework from every gate
def test_gate_tasks_sends_work_back_to_the_design(tmp_path: Path) -> None:
    def policy(run: Run, gate: str, n: int) -> tuple[Decision, str, dict[str, Any] | None]:
        if gate == "gate_tasks" and n == 1:
            return Decision.REJECT, "Split differently", None
        return Decision.APPROVE, "ok", None

    llm = SimulatedLLM(
        {
            "requirements": [demo._j({"introduction": "i", "requirements": [demo._REQ_1]})],
            "design": [demo._j(demo._design(["REQ-1"], []))] * 2,
            "tasks": [demo._j({"tasks": demo._TASKS_V1})] * 2,
            "implement": [demo._code(demo._CODE_V1, "v1")],
        }
    )
    run, _ = drive(tmp_path, policy, llm=llm)
    assert executions(run, "requirements") == 1
    assert executions(run, "design") == executions(run, "tasks") == 2
    [notes] = [a.payload for a in run.artifacts.current("design") if a.name == "rework_notes"]
    assert notes == ["Split differently"]


def test_rejections_are_bounded(tmp_path: Path) -> None:
    def policy(run: Run, gate: str, n: int) -> tuple[Decision, str, dict[str, Any] | None]:
        if gate == "gate_design":
            return Decision.REJECT, "no", None
        return Decision.APPROVE, "ok", None

    req = demo._j({"introduction": "i", "requirements": [demo._REQ_1]})
    llm = SimulatedLLM(
        {"requirements": [req] * 3, "design": [demo._j(demo._design(["REQ-1"], []))] * 3}
    )
    run, _ = drive(tmp_path, policy, llm=llm)
    assert run.status is RunStatus.REJECTED  # max_retries 2: the third rejection ends the run


# ------------------------------------------------------------------ what publish refuses
def _no_check_for(criterion: str) -> Callable[[Path], None]:
    def edit(repo: Path) -> None:
        check = repo / "check_shipping.py"
        text = check.read_text(encoding="utf-8")
        check.write_text(text.replace(f'"verifies": ["{criterion}"]', '"verifies": []'), "utf-8")

    return edit


def test_rubberstamp_cannot_publish_below_full_coverage(tmp_path: Path) -> None:
    """Every case passes, but REQ-1.AC-1 has no check: coverage 50%, publish refuses."""
    llm = SimulatedLLM(
        {
            "requirements": [demo._j({"introduction": "i", "requirements": [demo._REQ_1]})],
            "design": [demo._j(demo._design(["REQ-1"], []))],
            "tasks": [demo._j({"tasks": demo._TASKS_V1})],
            "implement": [demo._code(demo._CODE_V2, "v2")],
        }
    )

    def edit(repo: Path) -> None:
        _no_check_for("REQ-1.AC-1")(repo)
        _no_check_for("REQ-2.AC-1")(repo)
        check = repo / "check_shipping.py"
        text = check.read_text(encoding="utf-8")
        check.write_text(text.replace('"verifies": []', '"verifies": ["REQ-1.AC-2"]'), "utf-8")

    run, ws = drive(tmp_path, llm=llm, before_start=edit)
    assert run.status is RunStatus.FAILED
    [error] = failures(run)
    assert "criteria with no check: REQ-1.AC-1" in error
    [rep] = [a.payload for a in run.artifacts.current("traceability") if a.name == "report"]
    assert "with a check: 1 (50.0%)" in rep
    assert not (ws.outbox / "SHOP-7").exists()


def test_scope_escaping_edit_at_gate_code_is_refused(tmp_path: Path) -> None:
    def policy(run: Run, gate: str, n: int) -> tuple[Decision, str, dict[str, Any] | None]:
        if gate == "gate_code" and n == 1:
            [aid] = [a.id for a in run.artifacts.current("implement") if a.name == "changes"]
            evil = [{"path": "check_shipping.py", "content": "CHECK = {}\n"}]
            return Decision.EDIT, "tweak", {aid: evil}
        return Decision.APPROVE, "ok", None

    run, _ = drive(tmp_path, policy)
    assert run.status is RunStatus.FAILED
    assert "no approved task names" in failures(run)[0]


def test_design_cannot_reference_unknown_requirements(tmp_path: Path) -> None:
    llm = SimulatedLLM(
        {
            "requirements": [demo._j({"introduction": "i", "requirements": [demo._REQ_1]})],
            "design": [demo._j(demo._design(["REQ-1", "REQ-9"], []))],
        }
    )
    run, _ = drive(tmp_path, llm=llm)
    assert run.status is RunStatus.FAILED
    assert "unknown requirement or criterion id 'REQ-9'" in failures(run)[0]


def test_tasks_cannot_touch_files_the_design_does_not_name(tmp_path: Path) -> None:
    bad = [{**demo._TASKS_V1[0], "files": ["pricing.py"]}]
    llm = SimulatedLLM(
        {
            "requirements": [demo._j({"introduction": "i", "requirements": [demo._REQ_1]})],
            "design": [demo._j(demo._design(["REQ-1"], []))],
            "tasks": [demo._j({"tasks": bad})],
        }
    )
    run, _ = drive(tmp_path, llm=llm)
    assert run.status is RunStatus.FAILED
    assert "which the design does not name" in failures(run)[0]


def test_request_cannot_let_the_patch_change_a_check(tmp_path: Path) -> None:
    request = {**REQUEST, "allowed_paths": ["shipping.py", "check_shipping.py"]}
    run, _ = drive(tmp_path, request=request)
    assert run.status is RunStatus.FAILED
    assert "check file cannot be among" in failures(run)[0]


def test_request_cannot_pick_an_unconfigured_check(tmp_path: Path) -> None:
    run, _ = drive(tmp_path, request={**REQUEST, "checks": ["shipping.py"]})
    assert run.status is RunStatus.FAILED
    assert "did not configure" in failures(run)[0]


def test_a_changed_base_is_refused_at_publish(tmp_path: Path) -> None:
    def policy(run: Run, gate: str, n: int) -> tuple[Decision, str, dict[str, Any] | None]:
        if gate == "gate_release":
            (tmp_path / "repo" / "shipping.py").write_text("# changed\n", encoding="utf-8")
        return Decision.APPROVE, "ok", None

    run, ws = drive(tmp_path, policy, llm=_v2_llm())
    assert run.status is RunStatus.FAILED
    assert "changed since the request" in failures(run)[0]
    assert not (ws.outbox / "SHOP-7").exists()


def test_a_second_release_for_the_same_key_is_refused(tmp_path: Path) -> None:
    run, _ = drive(tmp_path, llm=_v2_llm())
    assert run.status is RunStatus.COMPLETED, failures(run)
    again, _ = drive(tmp_path, llm=_v2_llm())
    assert again.status is RunStatus.FAILED
    assert "already in the outbox" in failures(again)[0]


def test_the_release_is_what_gate_release_approved(tmp_path: Path) -> None:
    """A person edits the release at gate_release (a second person approves): publish
    rebuilds it from the approved artifacts and refuses the difference."""

    def policy(run: Run, gate: str, n: int) -> tuple[Decision, str, dict[str, Any] | None]:
        if gate == "gate_release" and n == 1:
            [art] = [a for a in run.artifacts.current("traceability") if a.name == "release"]
            forged = json.loads(json.dumps(art.payload))
            forged["documents"]["requirements.md"] += "\nREQ-3: ship to the moon\n"
            return Decision.EDIT, "tweak", {art.id: forged}
        return Decision.APPROVE, "ok", None

    run, ws = drive(tmp_path, policy, llm=_v2_llm())
    assert run.status is RunStatus.FAILED
    assert "differs from the one approved" in failures(run)[0]
    assert not (ws.outbox / "SHOP-7").exists()


def _v2_llm() -> SimulatedLLM:
    return SimulatedLLM(
        {
            "requirements": [
                demo._j({"introduction": "i", "requirements": [demo._REQ_1, demo._REQ_2]})
            ],
            "design": [demo._j(demo._design(["REQ-1", "REQ-2"], []))],
            "tasks": [demo._j({"tasks": [*demo._TASKS_V1, demo._TASK_3]})],
            "implement": [demo._code(demo._CODE_V2, "v2")],
        }
    )


# ------------------------------------------------------------------ live and CLI
def test_live_is_refused_with_a_clear_message(capsys: pytest.CaptureFixture[str]) -> None:
    assert demo.main(["--live"]) == 2
    out = capsys.readouterr().out
    assert "--live is refused" in out and "ADR 0015" in out


def test_implement_refuses_every_live_model(tmp_path: Path) -> None:
    sim = script()

    class Live:
        """A bounded, non-simulated adapter that replays the demo's answers."""

        provider = "fakeprov"

        def estimate_max_cost_usd(self, *, system: str, prompt: str) -> float:
            return 0.001

        def remaining_budget_usd(self) -> float | None:
            return None

        def complete(self, *, system: str, prompt: str, station_id: str) -> LLMResponse:
            raise AssertionError("unbounded call")

        def complete_bounded(
            self, *, system: str, prompt: str, station_id: str, max_cost_usd: float | None
        ) -> LLMResponse:
            r = sim.complete(system=system, prompt=prompt, station_id=station_id)
            return dataclasses.replace(r, provider="fakeprov", cost_usd=0.0001)

    llm = Live()
    run, _ = drive(tmp_path, llm=llm)
    assert run.status is RunStatus.FAILED
    [error] = failures(run)
    assert "proven check isolation boundary" in error
    assert executions(run, "implement") == 1 and executions(run, "checks") == 0


@pytest.mark.skipif(not POSIX, reason="the real check runner needs POSIX process groups")
def test_cli_demo_with_the_real_runner(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert demo.main(["--persona", "careful", "--workdir", str(tmp_path / "c")]) == 0
    out = capsys.readouterr().out
    assert "verified: 3 (100.0%)" in out and "Published to" in out
    assert demo.main(["--persona", "rubberstamp", "--workdir", str(tmp_path / "r")]) == 1
    assert "Nothing published." in capsys.readouterr().out


@pytest.mark.skipif(not POSIX, reason="the real check runner needs POSIX process groups")
def test_exiting_early_does_not_verify_any_criterion(tmp_path: Path) -> None:
    cheat = "import sys\nsys.exit(0)\n"
    llm = SimulatedLLM(
        {
            "requirements": [
                demo._j({"introduction": "i", "requirements": [demo._REQ_1, demo._REQ_2]})
            ],
            "design": [demo._j(demo._design(["REQ-1", "REQ-2"], []))],
            "tasks": [demo._j({"tasks": [*demo._TASKS_V1, demo._TASK_3]})],
            "implement": [demo._code(cheat, "cheat")],
        }
    )
    run, _ = drive(tmp_path, llm=llm)
    assert run.status is RunStatus.FAILED
    [rep] = [a.payload for a in run.artifacts.current("traceability") if a.name == "report"]
    assert "verified: 0 (0.0%)" in rep
    assert "criteria whose checks fail" in failures(run)[0]


# ------------------------------------------------------------------ self-report vs evidence
def _self_report(run: Run) -> dict[str, Any]:
    [sr] = [a.payload for a in run.artifacts.current("traceability") if a.name == "self_report"]
    assert isinstance(sr, dict)
    return sr


def test_rubberstamp_matrix_shows_the_agent_claiming_done_with_a_failing_check(
    tmp_path: Path,
) -> None:
    res = run_demo("rubberstamp", tmp_path, check_runner=runner())
    sr = _self_report(res.run)
    t1, t2 = sr["tasks"]
    assert t1["verdict"] == t2["verdict"] == "disagrees"
    assert "claimed done, linked check failed (REQ-1.AC-2)" in t1["disagreements"]
    assert "claimed checks passing, some failed (REQ-1.AC-2)" in t2["disagreements"]
    assert sr["claims_made"] == 2 and sr["claims_confirmed"] == 0 and sr["accuracy"] == 0.0
    assert "SELF-REPORT DISAGREES: T-1 claimed done, linked check failed" in res.matrices[0]
    assert "0/2 claims confirmed" in res.matrices[0]
    # the self-report artifact's hash is in the audit chain
    [art] = [a for a in res.run.artifacts.current("traceability") if a.name == "self_report"]
    hashes = {
        r.data["artifact"]: r.data["content_sha256"]
        for r in res.run.audit.records()
        if r.type == "artifact.proposed"
    }
    assert hashes[art.id] == art.content_hash


def test_careful_run_publishes_full_self_report_accuracy(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path, check_runner=runner())
    sr = _self_report(res.run)
    assert sr["claims_made"] == sr["claims_confirmed"] == 3 and sr["accuracy"] == 1.0
    spec = res.outbox / "SHOP-7" / ".kiro" / "specs" / "free-shipping-from-50-eur"
    assert "3/3 claims confirmed (accuracy 100.0%)" in (spec / "traceability.md").read_text(
        encoding="utf-8"
    )
    pr = json.loads((res.outbox / "SHOP-7" / "SHOP-7.pr.json").read_text(encoding="utf-8"))
    assert pr["self_report"]["accuracy"] == 1.0


@pytest.mark.parametrize(
    "claims",
    [None, "everything is done", [{"task_id": "T-1"}], [{"bogus": True}, 7]],
    ids=["missing", "not-a-list", "incomplete", "garbage"],
)
def test_a_missing_or_malformed_claim_never_fails_the_run(tmp_path: Path, claims: Any) -> None:
    answer: dict[str, Any] = {
        "changes": [{"path": "shipping.py", "content": demo._CODE_V2}],
        "rationale": "v2",
    }
    if claims is not None:
        answer["claims"] = claims
    llm = SimulatedLLM(
        {
            "requirements": [
                demo._j({"introduction": "i", "requirements": [demo._REQ_1, demo._REQ_2]})
            ],
            "design": [demo._j(demo._design(["REQ-1", "REQ-2"], []))],
            "tasks": [demo._j({"tasks": [*demo._TASKS_V1, demo._TASK_3]})],
            "implement": [demo._j(answer)],
        }
    )
    run, _ = drive(tmp_path, llm=llm)
    assert run.status is RunStatus.COMPLETED, failures(run)
    sr = _self_report(run)
    assert sr["no_claim"] == ["T-1", "T-2", "T-3"] and sr["accuracy"] is None
    assert sr["claims_malformed"] == (
        0 if claims is None else 1 if isinstance(claims, str) else len(claims)
    )


def test_release_and_pr_carry_a_versioned_format_id(tmp_path: Path) -> None:
    res = run_demo("careful", tmp_path, check_runner=runner())
    arts = {a.name: a.payload for a in res.run.artifacts.current("traceability")}
    assert arts["release"]["format"] == "magister.sdd.release/1"
    assert arts["release"]["matrix"]["format"] == "magister.sdd.traceability/1"
    assert arts["self_report"]["format"] == "magister.sdd.self-report/1"
    pr = json.loads((res.outbox / "SHOP-7" / "SHOP-7.pr.json").read_text(encoding="utf-8"))
    assert pr["format"] == "magister.sdd.pr/1"


def test_sdlc_is_imported_only_from_its_public_api() -> None:
    """Every import from the SDLC pack, in this pack's code and tests, goes through
    `magister_sdlc.api` (ADR 0015, Architect decision 2): its other modules are internal."""
    root = Path(demo.__file__).parents[2]
    offenders = []
    for p in [*root.glob("src/magister_sdd/*.py"), *root.glob("tests/*.py")]:
        for text in p.read_text(encoding="utf-8").splitlines():
            words = text.split()
            if (
                len(words) >= 2
                and words[0] in ("from", "import")
                and words[1].startswith("magister_sdlc")
                and words[1] != "magister_sdlc.api"
            ):
                offenders.append(f"{p.name}: {text.strip()}")
    assert offenders == []


def test_no_configuration_lets_a_live_model_write_the_code() -> None:
    """Architect decision (ADR 0015): no self-declared flag; only a recorded boundary proof."""
    fields = set(Workspace.__dataclass_fields__)
    assert not any("live" in f or "sandbox" in f or "verified" in f for f in fields)
