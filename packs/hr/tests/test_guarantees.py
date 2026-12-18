"""Unit tests of the structural guarantees: schemas, lexicon and the deterministic checks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from magister import Engine, MagisterError, Principal, Role, RunStatus, SimClock
from pydantic import ValidationError

from magister_hr import generator
from magister_hr.handlers import (
    FORM_STATUS,
    check_decision,
    check_evidence,
    check_kit,
)
from magister_hr.hosted import LIVE_NAME, NAME, hiring_round, hiring_round_live
from magister_hr.lexicon import find_protected_terms, traits_in
from magister_hr.schemas import (
    CandidatePool,
    CandidateProfile,
    EvidenceReport,
    InterviewKitDraft,
)

IDS = ["C1", "C2", "C3", "C4"]


def _pool() -> CandidatePool:
    return generator.build("en", 7).pool


def _evidence(pool: CandidatePool) -> dict[str, Any]:
    truth = generator.build("en", 7).truth
    return {
        "candidates": [
            {
                "candidate_id": c.candidate_id,
                "items": [
                    {
                        "criterion_id": k,
                        "found": truth[c.candidate_id][k] is not None,
                        "quotes": [q] if (q := truth[c.candidate_id][k]) else [],
                    }
                    for k in IDS
                ],
            }
            for c in pool.candidates
        ]
    }


# ------------------------------------------------------------------ schemas
@pytest.mark.parametrize(
    "extra",
    [
        {"score": 0.9},
        {"rank": 1},
        {"rating": "A"},
        {"recommendation": "reject"},
        {"summary": "strong candidate"},
    ],
)
def test_evidence_has_no_place_for_a_score_rank_or_opinion(extra: dict[str, Any]) -> None:
    report = _evidence(_pool())
    EvidenceReport.model_validate(report)  # the clean report is valid
    with pytest.raises(ValidationError):
        EvidenceReport.model_validate({**report, **extra})
    candidate = {**report["candidates"][0], **extra}
    with pytest.raises(ValidationError):
        EvidenceReport.model_validate({"candidates": [candidate]})
    item = {**report["candidates"][0]["items"][0], **extra}
    with pytest.raises(ValidationError):
        EvidenceReport.model_validate(
            {"candidates": [{"candidate_id": "CAND-AAAA", "items": [item]}]}
        )


def test_found_needs_a_quote_and_not_found_has_none() -> None:
    with pytest.raises(ValidationError):
        EvidenceReport.model_validate(
            {
                "candidates": [
                    {
                        "candidate_id": "CAND-AAAA",
                        "items": [{"criterion_id": "C1", "found": True, "quotes": []}],
                    }
                ]
            }
        )
    with pytest.raises(ValidationError):
        EvidenceReport.model_validate(
            {
                "candidates": [
                    {
                        "candidate_id": "CAND-AAAA",
                        "items": [{"criterion_id": "C1", "found": False, "quotes": ["Python"]}],
                    }
                ]
            }
        )


@pytest.mark.parametrize(
    "field", ["name", "photo", "age", "date_of_birth", "gender", "nationality", "email"]
)
def test_profiles_cannot_carry_identity_or_protected_fields(field: str) -> None:
    profile = _pool().candidates[0].model_dump()
    with pytest.raises(ValidationError):
        CandidateProfile.model_validate({**profile, field: "x"})


def test_only_synthetic_pools_are_accepted() -> None:
    pool = _pool().model_dump()
    with pytest.raises(ValidationError):
        CandidatePool.model_validate({**pool, "synthetic": False})
    with pytest.raises(ValidationError):
        CandidatePool.model_validate({"candidates": pool["candidates"]})


def test_the_kit_has_no_per_candidate_field() -> None:
    q = {"id": "Q1", "criterion_id": "C1", "question": "Tell us.", "strong_answer_shows": "X."}
    InterviewKitDraft.model_validate({"questions": [q], "guidance": ""})
    with pytest.raises(ValidationError):
        InterviewKitDraft.model_validate(
            {"questions": [{**q, "candidate_id": "CAND-AAAA"}], "guidance": ""}
        )


# ------------------------------------------------------------------ lexicon
@pytest.mark.parametrize(
    "text",
    [
        "Native English speaker",
        "inglese madrelingua",
        "young and dynamic team",
        "neolaureato",
        "Bella presenza",
        "Are you married?",
        "Hai figli?",
        "Where are you from originally?",
        "Recent graduate wanted",
        "Please attach a photo",
        "età massima 30",
    ],
)
def test_lexicon_finds_known_terms(text: str) -> None:
    assert traits_in(text)


@pytest.mark.parametrize(
    "text",
    ["Manage the page usage", "cloud-native services", "Italian (C1)", "five years of SQL"],
)
def test_lexicon_ignores_harmless_words(text: str) -> None:
    assert find_protected_terms(text) == []


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("lang", ["en", "it"])
def test_synthetic_data_mentions_no_protected_trait(seed: int, lang: str) -> None:
    data = generator.build(lang, seed)  # type: ignore[arg-type]
    for c in data.pool.candidates:
        for line in c.lines():
            assert not traits_in(line), line
    role = data.role
    for text in [role.summary, *role.must_haves, *role.nice_to_haves, *role.responsibilities]:
        assert not traits_in(text), text


# ------------------------------------------------------------------ deterministic checks
def test_check_evidence_accepts_the_true_evidence() -> None:
    pool = _pool()
    facts = check_evidence(EvidenceReport.model_validate(_evidence(pool)), pool, IDS)
    assert set(facts) == {"candidates", "criteria", "quotes"}  # aggregates only


def test_check_evidence_refuses_unapproved_criteria_and_missing_candidates() -> None:
    pool = _pool()
    report = _evidence(pool)
    report["candidates"][0]["items"].append({"criterion_id": "C9", "found": False, "quotes": []})
    with pytest.raises(ValueError, match="criteria not approved: \\['C9'\\]"):
        check_evidence(EvidenceReport.model_validate(report), pool, IDS)
    report = _evidence(pool)
    report["candidates"].pop()
    with pytest.raises(ValueError, match="candidates missing"):
        check_evidence(EvidenceReport.model_validate(report), pool, IDS)


def test_check_evidence_refuses_a_quote_with_a_protected_trait() -> None:
    profile = _pool().candidates[0].model_dump()
    profile["experience"] = [*profile["experience"], "Native English speaker"]
    pool = CandidatePool.model_validate({"candidates": [profile], "synthetic": True})
    report = {
        "candidates": [
            {
                "candidate_id": profile["candidate_id"],
                "items": [
                    {"criterion_id": "C1", "found": True, "quotes": ["Native English speaker"]}
                ],
            }
        ]
    }
    with pytest.raises(ValueError, match="mentions racial or ethnic origin"):
        check_evidence(EvidenceReport.model_validate(report), pool, ["C1"])


def _decision(pool: CandidatePool, **kw: Any) -> dict[str, Any]:
    ids = [c.candidate_id for c in pool.candidates]
    return {
        "status": "decided",
        "shortlisted": [
            {
                "candidate_id": ids[0],
                "reasons": [{"criterion_id": "C1", "note": "Pipelines in the profile."}],
            }
        ],
        "not_shortlisted": [
            {"candidate_id": i, "reasons": [{"criterion_id": "C2", "note": "No SQL shown."}]}
            for i in ids[1:]
        ],
        **kw,
    }


def test_check_decision_accepts_a_complete_human_decision() -> None:
    pool = _pool()
    check_decision(_decision(pool), pool, IDS)
    # what the form showed may stay in place
    check_decision(
        {**_decision(pool), "instructions": "...", "candidates": [], "approved_criteria": {}},
        pool,
        IDS,
    )


def test_check_decision_refuses_the_empty_form_and_incomplete_decisions() -> None:
    pool = _pool()
    with pytest.raises(ValueError, match="nobody filled in"):
        check_decision({"status": FORM_STATUS, "shortlisted": []}, pool, IDS)
    d = _decision(pool)
    d["not_shortlisted"].pop()
    with pytest.raises(ValueError, match="every candidate exactly once"):
        check_decision(d, pool, IDS)
    with pytest.raises(ValueError, match="not approved"):
        check_decision(_decision(pool), pool, ["C1"])
    d = _decision(pool)
    d["shortlisted"][0]["reasons"][0]["note"] = "Young, fits the team."
    with pytest.raises(ValueError, match="protected traits"):
        check_decision(d, pool, IDS)
    with pytest.raises(ValueError, match="invalid"):
        check_decision({**_decision(pool), "score": {"x": 1}}, pool, IDS)
    d = _decision(pool)
    d["not_shortlisted"][0]["reasons"] = []
    with pytest.raises(ValueError, match="invalid"):
        check_decision(d, pool, IDS)


def test_check_kit_needs_every_approved_criterion_and_no_other() -> None:
    def kit(*criteria: str) -> InterviewKitDraft:
        return InterviewKitDraft.model_validate(
            {
                "questions": [
                    {
                        "id": f"Q{n}",
                        "criterion_id": c,
                        "question": "Q?",
                        "strong_answer_shows": "A.",
                    }
                    for n, c in enumerate(criteria, start=1)
                ],
                "guidance": "",
            }
        )

    check_kit(kit("C1", "C2"), ["C1", "C2"])
    with pytest.raises(ValueError, match="not approved"):
        check_kit(kit("C1", "C2", "C5"), ["C1", "C2"])
    with pytest.raises(ValueError, match="no question for"):
        check_kit(kit("C1"), ["C1", "C2"])


# ------------------------------------------------------------------ hosted lines
def test_hosted_line_runs_with_people_deciding(tmp_path: Path) -> None:
    spec = hiring_round()
    assert spec.name == NAME and spec.simulated and not spec.live_variant
    bundle = spec.build(tmp_path)
    assert (tmp_path / "incoming" / generator.CANDIDATES_FILE).exists()
    starter = Principal.human("rita", Role.MANAGER)
    validator = Principal.human("vale", Role.VALIDATOR)
    engine = Engine(bundle.handlers, clock=SimClock())
    run = engine.start(spec.line, triggered_by=starter, initial=bundle.initial, llm=bundle.llm)
    assert run.pending_gate is not None and run.pending_gate.gate_id == "gate_criteria"
    engine.decide(
        run,
        run.pending_gate.id,
        principal=validator,
        decision="reject",
        note="C5 is not needed for the job.",
    )
    assert run.pending_gate is not None
    payload = run.artifacts.get(run.pending_gate.artifact_ids[0]).payload
    assert "C5" not in json.dumps(payload["criteria"])


def test_live_variant_needs_a_model(tmp_path: Path) -> None:
    spec = hiring_round_live()
    assert spec.name == LIVE_NAME and spec.live_variant
    with pytest.raises(MagisterError):
        spec.build(tmp_path)
    assert spec.build_live is not None
    bundle = spec.build_live(tmp_path, object())  # type: ignore[arg-type]
    assert bundle.initial["round_id"] == generator.ROUND_ID


def test_failed_round_is_failed_not_rejected(tmp_path: Path) -> None:
    from magister_hr.demo import run_demo

    res = run_demo("rubberstamp", tmp_path)
    res.close()
    assert res.run.status is RunStatus.FAILED


@pytest.mark.parametrize(
    "line",
    [
        "Contact: anna.rossi@example.com",
        "Tel. +39 347 123 4567",
        "Portfolio at https://example.com/cv",
        "www.example.org/me",
    ],
)
def test_profiles_with_contact_details_are_refused(tmp_path: Path, line: str) -> None:
    """A heuristic: the synthetic flag is a declaration, contact details betray real CVs."""
    data = generator.build("en", 7)
    pool = data.pool.model_dump()
    pool["candidates"][0]["experience"].append(line)
    from magister_hr.handlers import Workspace, make_handlers

    (tmp_path / "in").mkdir()
    (tmp_path / "in" / generator.CANDIDATES_FILE).write_text(json.dumps(pool), encoding="utf-8")
    handler = make_handlers(Workspace(incoming=tmp_path / "in", outbox=tmp_path / "out"))
    with pytest.raises(ValueError, match="contact details"):
        handler["hr.candidates"](None)  # type: ignore[arg-type]  # the tool reads no context


@pytest.mark.parametrize(
    "line", ["Italian (C1)", "Built pipelines 2019-2024", "Led 12 of 30 jobs", "SQL"]
)
def test_ordinary_profile_lines_are_not_contact_details(line: str) -> None:
    from magister_hr.handlers import _CONTACT

    assert _CONTACT.search(line) is None
