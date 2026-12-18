"""Simulated humans (ADR 0003). They read what a real reviewer would read and decide through
`Engine.decide`, as registered principals different from the one who started the run."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from magister import Decision, Principal, Role, Run
from magister.audit import sha256_hex

ARCHITECT = Principal.human("anna.architect", Role.ARCHITECT)  # designs the line, starts runs
MANAGER = Principal.human("marco.manager", Role.MANAGER)  # watches cost, releases the Andon


@dataclass(frozen=True)
class Verdict:
    decision: Decision
    note: str
    reasoning: str  # what the persona looked at, shown in the timeline and the report
    seen_sha256: dict[str, str]  # hashes of the payloads the persona read, computed by them


def seen(run: Run) -> dict[str, str]:
    """Hash what is actually shown for review, as a review UI would, independently of the
    hashes the gate request recorded. The engine refuses the decision if they differ."""
    return {aid: sha256_hex(payload) for aid, payload in _under_review(run).items()}


class Persona(Protocol):
    name: str
    principal: Principal

    def review(self, run: Run) -> Verdict | None:
        """Decide on the pending gate request, or return None to leave it waiting."""


def _under_review(run: Run) -> dict[str, Any]:
    assert run.pending_gate is not None  # noqa: S101
    return {aid: run.artifacts.get(aid).payload for aid in run.pending_gate.artifact_ids}


def _profile_negatives(run: Run) -> int:
    reports = run.artifacts.current("profile")
    return int(reports[0].payload["stats"]["totals"]["negative_values"]) if reports else 0


def _rules(run: Run) -> list[dict[str, Any]]:
    for payload in _under_review(run).values():
        if "ruleset" in payload:
            return list(payload["ruleset"]["rules"])
    return []


def _verdict(run: Run) -> dict[str, Any]:
    for payload in _under_review(run).values():
        if "verdict" in payload:
            return dict(payload)
    return {}


def _failed_checks(verdict: dict[str, Any]) -> list[str]:
    return [f"{c['id']} {c['detail']}" for c in verdict.get("checks", []) if not c["passed"]]


def _reconcile_mismatches(run: Run) -> list[str]:
    results = run.artifacts.current("reconcile")
    return list(results[0].payload["mismatches"]) if results else []


def _gate(run: Run) -> str:
    assert run.pending_gate is not None  # noqa: S101
    return run.pending_gate.gate_id


class Careful:
    """Reads every rule against the profile and every inspector check before deciding."""

    name = "careful"
    principal = Principal.human("vera.careful", Role.VALIDATOR)

    def review(self, run: Run) -> Verdict | None:
        if _gate(run) == "gate_profile":
            issues = [
                i["code"] for p in _under_review(run).values() for i in p["findings"]["issues"]
            ]
            return Verdict(
                Decision.APPROVE,
                "Profile matches the exports; every listed issue is real.",
                f"read the profile: {len(issues)} issues ({', '.join(issues)})",
                seen(run),
            )
        if _gate(run) == "gate_rules":
            rules = _rules(run)
            drops = [r for r in rules if r["op"] == "drop_negative_amounts"]
            looked = f"read {len(rules)} rules; profile: {_profile_negatives(run)} negative values"
            if drops:
                return Verdict(
                    Decision.REJECT,
                    f"Rule {drops[0]['id']} drops every row with a negative amount. Those rows "
                    "are refunds: they are legitimate and must stay, otherwise net revenue is "
                    "overstated. Keep them and flag them as refunds.",
                    looked + f"; {drops[0]['id']} would delete refunds",
                    seen(run),
                )
            return Verdict(
                Decision.APPROVE,
                "Schema and rules checked: all three header styles mapped, both date formats "
                "parsed, duplicates removed, refunds kept and flagged.",
                looked + "; nothing drops legitimate rows",
                seen(run),
            )
        verdict = _verdict(run)
        failed = _failed_checks(verdict) + _reconcile_mismatches(run)
        if failed or verdict.get("verdict") != "pass":
            return Verdict(
                Decision.REJECT,
                "Not publishing: checks failed: " + "; ".join(failed),
                f"read the inspector report: {len(failed)} failed checks",
                seen(run),
            )
        return Verdict(
            Decision.APPROVE,
            "Inspector checks all pass and net revenue reconciles with the sources. Publish.",
            f"read the inspector report: {len(verdict.get('checks', []))} checks passed",
            seen(run),
        )


class Hasty:
    """Approves without reading, but cannot ignore a red inspector verdict."""

    name = "hasty"
    principal = Principal.human("hugo.hasty", Role.VALIDATOR)

    def review(self, run: Run) -> Verdict | None:
        if _gate(run) in ("gate_profile", "gate_rules"):
            return Verdict(
                Decision.APPROVE, "Looks fine to me, approved.", "skimmed the titles", seen(run)
            )
        verdict = _verdict(run)
        if verdict.get("verdict") != "pass":
            clean, expected = verdict["clean"], verdict["expected"]
            return Verdict(
                Decision.REJECT,
                f"The inspector flags a revenue mismatch: clean dataset {clean['net_revenue']} "
                f"vs {expected['net_revenue']} recomputed from the sources "
                f"({clean['rows']} vs {expected['rows']} rows). Not publishing this.",
                "saw the inspector's red verdict",
                seen(run),
            )
        return Verdict(Decision.APPROVE, "OK, publish.", "saw a green verdict", seen(run))


class RubberStamp:
    """Approves everything at every gate without reading. The line must still be safe."""

    name = "rubberstamp"
    principal = Principal.human("rita.rubberstamp", Role.VALIDATOR)

    def review(self, run: Run) -> Verdict | None:
        return Verdict(Decision.APPROVE, "Approved.", "approved without reading", seen(run))


class Absent:
    """Never shows up: the run waits at the gate (it never auto-approves)."""

    name = "absent"
    principal = Principal.human("ada.absent", Role.VALIDATOR)

    def review(self, run: Run) -> Verdict | None:
        return None


PERSONAS: dict[str, type[Careful] | type[Hasty] | type[RubberStamp] | type[Absent]] = {
    "careful": Careful,
    "hasty": Hasty,
    "rubberstamp": RubberStamp,
    "absent": Absent,
}


def make_persona(name: str) -> Persona:
    try:
        return PERSONAS[name]()
    except KeyError:
        raise ValueError(f"unknown persona '{name}'") from None
