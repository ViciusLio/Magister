"""The traceability matrix: requirement -> criteria -> tasks -> files -> check cases (ADR 0015).

Deterministic: computed from approved artifacts and check results only, never by a model. The
same function decides whether a release may be published (`blockers`), so the matrix the person
reads at `gate_release` and the rule `publish` enforces cannot disagree.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .models import Requirements, Tasks, ears_pattern, expand

# Versioned format ids of the JSON this pack writes into approved artifacts. They are part of the
# hashed content: a change of shape gets a new id, so an approved hash never silently means
# something else. Bump the number on any change of keys or meaning.
TRACEABILITY_FORMAT = "magister.sdd.traceability/1"
SELF_REPORT_FORMAT = "magister.sdd.self-report/1"
RELEASE_FORMAT = "magister.sdd.release/1"
PR_FORMAT = "magister.sdd.pr/1"


def build_matrix(
    reqs: Requirements,
    tasks: Tasks,
    patch_files: Sequence[str],
    check_results: Sequence[Mapping[str, Any]],
    claims: Sequence[Mapping[str, Any]] | None = None,
    claims_malformed: int = 0,
) -> dict[str, Any]:
    """`check_results`: one entry per check file, `{"path", "passed", "problem", "cases":
    [{"input", "expected", "ok", "verifies"}]}`. `claims`: the implement agent's validated
    claims (`task_id`, `claimed_status`, `claimed_checks_passing`, `note`), compared with the
    evidence in `self_report`; they never change a status or a blocker."""
    known = set(reqs.criterion_ids())
    tasks_for: dict[str, list[str]] = {ac: [] for ac in known}
    files_for: dict[str, set[str]] = {ac: set() for ac in known}
    tasks_without_requirement: list[str] = []
    for task in tasks.tasks:
        served = expand(list(task.serves), reqs)
        if not served:
            tasks_without_requirement.append(task.id)
        for ref_id in sorted(served):
            tasks_for[ref_id].append(task.id)
            files_for[ref_id].update(f for f in task.files if f in patch_files)

    cases_for: dict[str, list[dict[str, Any]]] = {ac: [] for ac in known}
    cases_without_criterion: list[dict[str, Any]] = []
    for check in check_results:
        for n, case in enumerate(check["cases"]):
            ref = {"check": check["path"], "case": n, "input": case["input"], "ok": case["ok"]}
            targets = [ac for ac in case["verifies"] if ac in known]
            unknown = [ac for ac in case["verifies"] if ac not in known]
            if not targets or unknown:
                cases_without_criterion.append({**ref, "verifies": list(case["verifies"])})
            for ac in targets:
                cases_for[ac].append(ref)

    rows: list[dict[str, Any]] = []
    without_check: list[str] = []
    failing: list[str] = []
    requirements_without_task: list[str] = []
    for req in reqs.requirements:
        criteria = []
        for ac in req.criteria:
            cases = cases_for[ac.id]
            if not cases:
                status = "no_check"
                without_check.append(ac.id)
            elif all(c["ok"] for c in cases):
                status = "verified"
            else:
                status = "failing"
                failing.append(ac.id)
            criteria.append(
                {
                    "id": ac.id,
                    "ears": ears_pattern(ac.text),
                    "text": ac.text,
                    "tasks": tasks_for[ac.id],
                    "files": sorted(files_for[ac.id]),
                    "checks": cases,
                    "status": status,
                }
            )
        if not any(c["tasks"] for c in criteria):
            requirements_without_task.append(req.id)
        rows.append({"id": req.id, "title": req.title, "criteria": criteria})

    total = len(known)
    with_check = total - len(without_check)
    verified = with_check - len(failing)
    checks_failed = [c["path"] for c in check_results if c["passed"] is not True]
    blockers: list[str] = []
    if without_check:
        blockers.append(f"criteria with no check: {', '.join(without_check)}")
    if failing:
        blockers.append(f"criteria whose checks fail: {', '.join(failing)}")
    if checks_failed:
        blockers.append(f"check files that did not pass: {', '.join(checks_failed)}")
    if cases_without_criterion:
        blockers.append(
            f"{len(cases_without_criterion)} check case(s) verify no criterion of the approved "
            "requirements"
        )
    if tasks_without_requirement:
        blockers.append(f"tasks with no requirement: {', '.join(tasks_without_requirement)}")
    if requirements_without_task:
        blockers.append(f"requirements with no task: {', '.join(requirements_without_task)}")
    status_of = {c["id"]: c["status"] for row in rows for c in row["criteria"]}
    self_report = compare_claims(reqs, tasks, status_of, claims or [], claims_malformed)
    return {
        "format": TRACEABILITY_FORMAT,
        "rows": rows,
        "coverage": {
            "criteria": total,
            "with_check": with_check,
            "verified": verified,
            "checked_percent": _percent(with_check, total),
            "verified_percent": _percent(verified, total),
        },
        "criteria_without_check": without_check,
        "criteria_failing": failing,
        "tasks_without_requirement": tasks_without_requirement,
        "requirements_without_task": requirements_without_task,
        "cases_without_criterion": cases_without_criterion,
        "check_files_failed": checks_failed,
        "blockers": blockers,
        "release_ready": not blockers,
        "self_report": self_report,
    }


def compare_claims(
    reqs: Requirements,
    tasks: Tasks,
    status_of: Mapping[str, str],
    claims: Sequence[Mapping[str, Any]],
    malformed: int = 0,
) -> dict[str, Any]:
    """The agent's own claim per task against the evidence: what the checks of the criteria the
    task serves actually showed. A claim is data, never trusted: it changes no status and no
    blocker. A claim is confirmed when both its status and its checks statement match the
    evidence; a task without a (valid) claim is marked "no claim" and is not counted.

    Disagreements named: `claimed done, linked check failed`; `claimed checks passing, some
    failed`; `claimed done, criteria without a check`; and two understatements, `claimed not
    done, evidence verified` and `claimed checks failing, all passed`."""
    by_task = {str(c["task_id"]): c for c in claims}
    out: list[dict[str, Any]] = []
    made = confirmed = 0
    for task in tasks.tasks:
        linked = sorted(expand(list(task.serves), reqs))
        failing = [ac for ac in linked if status_of.get(ac) == "failing"]
        uncovered = [ac for ac in linked if status_of.get(ac) == "no_check"]
        verified = bool(linked) and not failing and not uncovered
        evidence = {"criteria": linked, "failing": failing, "without_check": uncovered}
        claim = by_task.get(task.id)
        if claim is None:
            out.append({"task": task.id, "verdict": "no claim", "evidence": evidence})
            continue
        made += 1
        done = claim["claimed_status"] == "done"
        disagreements: list[str] = []
        if done and failing:
            disagreements.append(f"claimed done, linked check failed ({', '.join(failing)})")
        if claim["claimed_checks_passing"] and failing:
            disagreements.append(f"claimed checks passing, some failed ({', '.join(failing)})")
        if done and uncovered:
            disagreements.append(f"claimed done, criteria without a check ({', '.join(uncovered)})")
        if not done and verified:
            disagreements.append("claimed not done, evidence verified")
        if not claim["claimed_checks_passing"] and linked and not failing and not uncovered:
            disagreements.append("claimed checks failing, all passed")
        if not disagreements:
            confirmed += 1
        out.append(
            {
                "task": task.id,
                "verdict": "disagrees" if disagreements else "confirmed",
                "claim": {
                    "status": claim["claimed_status"],
                    "checks_passing": claim["claimed_checks_passing"],
                    "note": claim.get("note", ""),
                },
                "evidence": evidence,
                "disagreements": disagreements,
            }
        )
    return {
        "format": SELF_REPORT_FORMAT,
        "tasks": out,
        "claims_made": made,
        "claims_confirmed": confirmed,
        "accuracy": round(confirmed / made, 3) if made else None,
        "no_claim": [t["task"] for t in out if t["verdict"] == "no claim"],
        "claims_malformed": malformed,
    }


def _percent(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def render_matrix(matrix: Mapping[str, Any]) -> str:
    """The matrix as a plain-text table for the terminal and the gate page."""
    cov = matrix["coverage"]
    out = [
        f"Acceptance criteria: {cov['criteria']}, with a check: {cov['with_check']} "
        f"({cov['checked_percent']}%), verified: {cov['verified']} ({cov['verified_percent']}%)",
        f"{'criterion':<12} {'ears':<10} {'tasks':<10} {'files':<16} {'checks':<8} status",
    ]
    for row in matrix["rows"]:
        for c in row["criteria"]:
            passed = sum(1 for k in c["checks"] if k["ok"])
            out.append(
                f"{c['id']:<12} {c['ears']:<10} {','.join(c['tasks']) or '-':<10} "
                f"{','.join(c['files']) or '-':<16} {passed}/{len(c['checks']):<6} {c['status']}"
            )
    for k in matrix["cases_without_criterion"]:
        out.append(
            f"check case {k['check']}#{k['case'] + 1} (input {k['input']!r}, "
            f"{'passed' if k['ok'] else 'FAILED'}) verifies {', '.join(k['verifies']) or 'nothing'}"
            ", not a criterion of the approved requirements"
        )
    sr = matrix["self_report"]
    accuracy = "n/a" if sr["accuracy"] is None else f"{round(100 * sr['accuracy'], 1)}%"
    out.append(
        f"Agent self-report vs evidence: {sr['claims_confirmed']}/{sr['claims_made']} claims "
        f"confirmed (accuracy {accuracy}); no claim: {', '.join(sr['no_claim']) or 'none'}"
        + (
            f"; malformed claims ignored: {sr['claims_malformed']}"
            if sr["claims_malformed"]
            else ""
        )
    )
    for t in sr["tasks"]:
        for d in t.get("disagreements", []):
            out.append(f"SELF-REPORT DISAGREES: {t['task']} {d}")
    for b in matrix["blockers"]:
        out.append(f"BLOCKER: {b}")
    if matrix["release_ready"]:
        out.append("Release ready: every criterion has a passing check.")
    return "\n".join(out)
