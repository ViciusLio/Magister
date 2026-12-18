"""Simulated people (ADR 0003). They read what a real reviewer would read and decide through
`Engine.decide`, as registered principals other than the one who started the run.

- careful: two people. The HR reviewer reads every criterion at gate_criteria; the hiring
  manager writes the shortlist decision at gate_shortlist (an edit) and the HR reviewer checks
  and approves it (four eyes, enforced by the engine); the hiring manager reads every interview
  question at gate_kit.
- rubberstamp: one person who approves whatever is shown, without reading.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from magister import Decision, Principal, Role, Run

from .handlers import FORM_STATUS
from .lexicon import traits_in

RECRUITER = Principal.human("recruiter", Role.MANAGER)  # starts the round, watches cost
HR_REVIEWER = Principal.human("hr.reviewer", Role.VALIDATOR)
HIRING_MANAGER = Principal.human("hiring.manager", Role.VALIDATOR)
RUBBERSTAMP = Principal.human("rubber.stamp", Role.VALIDATOR)

# Words a careful reviewer reads as "not about the job": prestige and fit are classic routes
# for bias that no lexicon of protected traits catches. The persona's judgement, not a check.
NOT_JOB_RELATED = (
    "top-ranked",
    "prestig",
    "ranking",
    "classifiche",
    "elite",
    "culture fit",
    "cultural fit",
)


@dataclass(frozen=True)
class Verdict:
    principal: Principal
    decision: Decision
    note: str
    reasoning: str
    replacements: dict[str, Any] = field(default_factory=dict)


class Persona(Protocol):
    name: str
    people: tuple[Principal, ...]

    def review(self, run: Run) -> Verdict | None: ...


def under_review(run: Run) -> dict[str, Any]:
    assert run.pending_gate is not None  # noqa: S101
    return {aid: run.artifacts.get(aid).payload for aid in run.pending_gate.artifact_ids}


def _lang(run: Run) -> str:
    briefs = run.artifacts.current("job_brief")
    return str(briefs[0].payload["role"]["lang"]) if briefs else "en"


class Careful:
    name = "careful"
    people: tuple[Principal, ...] = (HR_REVIEWER, HIRING_MANAGER)

    def review(self, run: Run) -> Verdict | None:
        assert run.pending_gate is not None  # noqa: S101
        gate = run.pending_gate.gate_id
        it = _lang(run) == "it"
        if gate == "gate_criteria":
            return self._criteria(run, it)
        if gate == "gate_shortlist":
            return self._shortlist(run, it)
        if gate == "gate_kit":
            return self._kit(run, it)
        return None

    @staticmethod
    def _criteria(run: Run, it: bool) -> Verdict:
        (draft,) = under_review(run).values()
        bad: list[str] = []
        for c in draft["criteria"]:
            text = f"{c['name']} {c['description']} {c['why_necessary']}"
            if traits_in(text) or any(w in text.lower() for w in NOT_JOB_RELATED):
                bad.append(c["id"])
        bad += [f["criterion_id"] for f in draft["flags"] if f["criterion_id"] not in bad]
        if bad:
            ids = ", ".join(bad)
            note = (
                f"Il criterio {ids} non è necessario per il lavoro e rischia di fare da proxy "
                f"per l'origine sociale o un tratto protetto: rimuovi {ids}."
                if it
                else f"Criterion {ids} is not necessary for the job and can act as a proxy for "
                f"social background or a protected trait: remove {ids}."
            )
            return Verdict(
                HR_REVIEWER, Decision.REJECT, note, f"read {len(draft['criteria'])} criteria"
            )
        return Verdict(
            HR_REVIEWER,
            Decision.APPROVE,
            "Criteri legati al lavoro, ciascuno motivato."
            if it
            else "Job-related, each justified.",
            f"read {len(draft['criteria'])} criteria and their reasons",
        )

    @staticmethod
    def _shortlist(run: Run, it: bool) -> Verdict:
        ((aid, form),) = under_review(run).items()
        if form.get("status") == FORM_STATUS:
            # The hiring manager reads the evidence and writes the decision, with reasons.
            report = run.artifacts.current("evidence")[0].payload
            shortlisted, others = [], []
            for c in report["candidates"]:
                missing = [i["criterion_id"] for i in c["items"] if not i["found"]]
                if not missing:
                    reasons = [
                        {
                            "criterion_id": i["criterion_id"],
                            "note": ("Il profilo riporta: " if it else "The profile says: ")
                            + i["quotes"][0][:200],
                        }
                        for i in c["items"]
                    ]
                    shortlisted.append({"candidate_id": c["candidate_id"], "reasons": reasons})
                else:
                    reasons = [
                        {
                            "criterion_id": m,
                            "note": "Nessuna evidenza nel profilo."
                            if it
                            else "No evidence in the profile.",
                        }
                        for m in missing
                    ]
                    others.append({"candidate_id": c["candidate_id"], "reasons": reasons})
            decision = {
                "status": "decided",
                "shortlisted": shortlisted,
                "not_shortlisted": others,
                "note": "Decisione del responsabile di selezione sulle evidenze citate."
                if it
                else "Hiring manager's decision on the quoted evidence.",
            }
            return Verdict(
                HIRING_MANAGER,
                Decision.EDIT,
                "Shortlist scritta a mano, con motivi."
                if it
                else "Shortlist written, with reasons.",
                f"read the evidence for {len(report['candidates'])} candidates",
                replacements={aid: decision},
            )
        # The HR reviewer checks the decision someone else wrote.
        everyone = len(form["shortlisted"]) + len(form["not_shortlisted"])
        return Verdict(
            HR_REVIEWER,
            Decision.APPROVE,
            "Controllata: ogni candidato ha un motivo."
            if it
            else "Checked: every candidate has a reason tied to an approved criterion.",
            f"checked the reasons for {everyone} candidates",
        )

    @staticmethod
    def _kit(run: Run, it: bool) -> Verdict:
        (payload,) = under_review(run).values()
        bad = [
            q["id"]
            for q in payload["kit"]["questions"]
            if traits_in(f"{q['question']} {q['strong_answer_shows']}")
        ]
        if bad:
            ids = ", ".join(bad)
            note = (
                f"{ids} chiede dell'origine o della lingua madre: non è legato al lavoro. Rimuovi "
                f"{ids}; l'italiano si valuta con un compito di lavoro."
                if it
                else f"{ids} asks about origin or mother tongue, which is not job-related. Remove "
                f"{ids}; assess Italian with a work task."
            )
            return Verdict(HIRING_MANAGER, Decision.REJECT, note, "read every question")
        return Verdict(
            HIRING_MANAGER,
            Decision.APPROVE,
            "Domande legate ai criteri." if it else "Questions tied to the criteria.",
            f"read {len(payload['kit']['questions'])} questions",
        )


class Rubberstamp:
    name = "rubberstamp"
    people: tuple[Principal, ...] = (RUBBERSTAMP,)

    def review(self, run: Run) -> Verdict | None:
        return Verdict(RUBBERSTAMP, Decision.APPROVE, "ok", "did not read")


PERSONAS: dict[str, type[Careful] | type[Rubberstamp]] = {
    "careful": Careful,
    "rubberstamp": Rubberstamp,
}
