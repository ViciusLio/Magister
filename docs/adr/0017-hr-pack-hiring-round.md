# ADR 0017 — HR pack: a propose-only hiring round

- Status: **Accepted** (2026-12-17) by the Architect, after a second-model review (Sonnet) of
  PR #25. Proposed 2026-12-17. Decisions recorded below.
- Date: 2026-12-17
- Depends on: ADR 0002 (gates, audit), ADR 0003 (simulator, personas), ADR 0004 (advisory AI
  outputs), ADR 0007 (live adapters, budget), ADR 0008 (provenance), ADR 0009 (gates bind what
  side effects act on), ADR 0010 (Control Room live lines)
- Legal statements here and in `packs/hr/README.md` are **flagged for human legal review**.

## Context
ROADMAP Phase 2 lists an HR pack: job brief, screening, shortlist, interview kit, propose-only,
human decides. AI for recruitment and selection is high-risk under the EU AI Act (Art. 6(2),
Annex III point 4(a)), and GDPR Art. 22 limits decisions based solely on automated processing.
Most "AI screening" tools score and rank candidates and let a person confirm. Under Art. 14(4)(b)
(automation bias) and the CJEU's broad reading of "decision" in SCHUFA (C-634/21), a ranking a
person merely confirms is a weak form of oversight. The pack should show a stronger pattern.

## Decision
Add `packs/hr` (`magister-hr` 0.1.0b1) with one line, `hiring_round` v1:

```
job_brief ─ job_description ─ [gate_criteria] ─ criteria_lock ─ candidates ─ evidence ─ fairness_check ─ shortlist_form ─ [gate_shortlist] ─ shortlist ─ interview_kit ─ [gate_kit] ─ publish
  tool        agent             person           tool           tool       agent       tool             tool              person edits,       tool        agent           person      tool (write)
                                                                           (advisory)                                     2nd approves
```

1. **No field for a judgement.** Evidence is per candidate and per approved criterion: verbatim
   quotes, or `found: false`. No score, rank, rating, recommendation or free text exists in the
   schema (`extra="forbid"`). The kit has no per-candidate field. The model's candidate order is
   discarded. No per-candidate count of found items is computed anywhere (it would be a score).
2. **The decision is a human edit.** `shortlist_form` is a deterministic empty form reviewed at
   `gate_shortlist`. A person edits it into the decision (every candidate in or out, reasons
   citing approved criteria). The engine already refuses an approval by the editor, so a second
   person approves (four eyes, no engine change). Approving the empty form decides nothing:
   `shortlist` refuses it and the run fails with nobody shortlisted, ranked or rejected.
3. **Criteria are frozen.** `criteria_lock` re-validates what was approved (people's edits are
   untrusted input too), refuses protected-trait terms and criteria the agent still flags, and
   records the criteria hash. Later steps accept those ids and no other.
4. **Evidence is advisory and checked.** `evidence` is not gate-reviewed, so it is released and
   must not reach a write step: it is not an ancestor of `publish` (a test checks this). The
   interview kit is therefore the same for every shortlisted candidate (the structured-interview
   practice) and does not read the evidence. `fairness_check` (deterministic) stops the line on a
   criterion not approved, a quote not found verbatim in the profile, a protected-trait word, or
   a candidate missed or repeated.
5. **Lexicon backstop.** English and Italian terms for protected traits and known proxies
   (`lexicon.py`), applied to the role request, criteria, profiles, quotes, reasons and
   questions. Best effort; documented false positives and negatives.
6. **Synthetic data only.** The pool must be marked `synthetic: true`; profiles cannot carry
   identity or protected fields. A generator writes the same six archetypes in English or
   Italian, ids and wording varying with the seed.
7. **Personas and story.** `careful` (HR reviewer and hiring manager) rejects a criterion that is
   not job-related (C5, a top-ranked university), writes and cross-approves the shortlist, and
   rejects an interview question about origin. `rubberstamp` approves everything: C5 passes (the
   honest limit), and the run fails at `shortlist`. The simulated model also tries to add a
   ranking to the evidence: the schema refuses it and one repair call follows.
8. **Live.** `magister demo hr --live` (default budget: the line's `budget_usd`, 0.75 USD, the
   worst case of one real run, docs/models.md "Line budgets") and a `hiring_round_live`
   hosted line, registered through `magister.lines` and exposed only via `live_lines`.
9. **ADR 0009.** `gate_kit` reviews the AI kit; `publish` reads only approved artifacts that the
   gate page shows and binds (`seen_context_sha256`), rebuilds the record deterministically and
   re-checks it. A separate tool-made summary station and a fourth gate were judged
   disproportionate for v1; revisit if the outbox becomes a real ATS.

## Architect decisions (2026-12-17)
1. **Demo only in 0.1.0b1.** The pack ships as a demonstration. `hiring_round_live` stays
   hidden unless a Control Room configuration opts it in through `live_lines` (ADR 0010); the
   README says so plainly. Not for real candidates.
2. **Legal review first.** A lawyer reviews the pack before it is mentioned in the root
   README. Until then it is not listed there, and every legal statement keeps its
   "needs legal review" flag.
3. **Dates only where verified.** The README cites AI Act articles (Regulation (EU) 2024/1689).
   The application date of the Annex III obligations after Regulation (EU) 2026/1744 could not
   be read from the operative text here: it is marked "to be confirmed by legal review".
4. **"Synthetic only" is a declaration.** The pool's `synthetic: true` is self-declared, not
   detected; the README says so. A cheap heuristic was added: profiles with an e-mail address,
   a phone number or a web link are refused (real CVs usually carry them). Real data without
   them would still pass.
5. Published files carry versioned format ids (`magister-hr/decision-record/v1`,
   `magister-hr/interview-kit/v1`) and the pack pins `magister>=0.1.0b1,<0.2` (review of
   ADR 0019).

## Alternatives considered
- *Score and rank, a person confirms*: rejected (automation bias, Art. 22 risk).
- *A gate on the evidence*: it would make the evidence an approved input and invite people to
  "approve" a de facto assessment; kept advisory instead, with a deterministic check.
- *Fairness check as a soft report*: a report the shortlist step reads would make the evidence
  an ancestor of `publish`. A hard stop is simpler and stricter.
- *Dropping criteria that fail the lexicon after approval*: silently changing what a person
  approved is worse than stopping the run.

## Consequences
- The pack demonstrates oversight properties, not compliance. README and demo say so.
- Lexicon false positives stop a run; the fix is an edit at a gate, never a switch.
- Proposed follow-ups: a per-pack AI Act page under `docs/ai-act/` (and a link from
  `docs/ai-act.md`); a redaction step for real CVs; bias-testing guidance; the ROADMAP entry (owned
  by another session). The root README mentions the pack only after the legal review
  (decision 2).

## Tests that must exist (packs/hr/tests)
1. careful (en, it): completed; only C1-C4 in the record; the kit has no origin question; the
   decisions are reject/approve, edit by the hiring manager, approve by the HR reviewer; a
   `json_repair` call at `evidence`.
2. rubberstamp: failed at `shortlist`, nothing published, no artifact with a score/rank key.
3. The editor cannot approve their own shortlist edit.
4. `evidence` and `fairness_check` are not ancestors of `publish`; AI ancestors are gated.
5. Refusals: protected-trait criteria even when approved; flagged criteria; evidence citing the
   rejected C5; invented quotes; a protected question at `publish`; overwrite of the outbox.
6. Schemas refuse score/rank/rating/recommendation fields and identity fields in profiles.
7. Live demo against a local fake provider: no key in output or audit, `model_simulated: false`,
   budget Andon before any call.
