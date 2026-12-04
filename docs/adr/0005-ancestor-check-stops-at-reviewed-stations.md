# ADR 0005 — Stop the side-effect ancestor check at human-approved stations

- Status: **Deferred** (2026-12-04) by the Architect, following the
  [evaluation of 2026-12-04](EVALUATION-2026-12-04.md) (section "ADR 0005"). Not implemented;
  the current strict, transitive rule stays. Proposed 2026-12-03.
- Date: 2026-12-03
- Depends on: ADR 0002, ADR 0004

## Context
`LineDef._check_side_effects` walks **all** ancestors of a `write`/`external` station and
requires every AI ancestor to be reviewed by an earlier gate. An AI station that only feeds
another AI station which a gate then reviews (for example `generate_tests -> inspect ->
gate_publish -> catalogue`) is therefore refused, even though a human approved the output that
the write station consumes. Packs work around it with extra gates or by keeping such outputs
advisory (ADR 0004).

## Option that was considered
Stop the ancestor walk at stations reviewed by a gate placed before the write station: a
human-approved artifact would "launder" its own AI ancestry, and only unreviewed AI outputs on
the path after the last approval would need a gate.

## What the code guarantees today (corrected 2026-12-04)
The first draft said that "the validator approves an artifact and every AI artifact it was
derived from has been seen by some human". **That is not what the code does.** In the data pack
the validator at `gate_publish` approves `inspect.verdict`, which is derived from
`generate_tests.suite`, an AI artifact no gate reviews (the Control Room shows it only as
collapsed context, not bound to the decision). The correct statement is narrower: **every AI
artifact in the ancestry of a `write`/`external` station has been approved at a gate**.

## Security implications
- **What the human approves would change meaning.** A person approving the downstream artifact
  would implicitly vouch for upstream AI outputs they may never have opened.
- **Prompt-injection surface.** Unreviewed AI output can steer the reviewed agent; the human
  sees only a cleaned-up result. The evaluation lists ten scenarios (S1-S10: injection through
  an unreviewed upstream station, verdict laundering, hidden payloads in structured fields,
  exfiltration through an `external` station, honest hallucination, fan-out bypass, silent scope
  creep, rubber-stamp validators, rejection routing, high-risk packs).
- **Weaker by default.** It relaxes a structural rule; per AGENTS.md, packs may only add stricter
  policies.

## Decision
**Deferred.** Nothing is implemented. No line in the repository needs it (the retail line loads
under the strict rule, and its write stations read neither `generate_tests` nor `inspect`).

Revisit only when a real pack line shows that (1) an extra gate is unworkable for its users, and
(2) neither a deterministic step nor a veto-only input (below) solves it.

### Note: the direction to take if it is ever revisited (not a decision)
- **Never a boolean.** The earlier idea of an opt-in `covers_ancestors: true` on a gate is
  withdrawn: it is transitive and silent about the future (a new upstream AI station would be
  covered without anyone deciding it), not per path, and not bound to any content.
- **First study veto-only inputs**, a tightening rather than a relaxation: a write station
  declares `vetoed_by: [inspect]`; the engine itself reads a fixed field (`verdict: pass|fail`)
  and refuses to run the station on `fail`, and the handler never receives the AI content. AI
  output can then only make a line stricter. This would be its own ADR.
- **Only if that is not enough**, an explicit per-gate list (`attests: [station_id, ...]`,
  omitted when empty so existing fingerprints do not change), checked **per path** (every path
  from the attested station to the write station must pass through the reviewed station), with
  the attested artifacts shown expanded at the gate and their hashes bound to the decision
  (`seen_sha256` mandatory, also in the Python API), listed in `gate.requested`/`gate.decided`,
  and a pack switch to forbid it in high-risk packs. The evaluation's section 0005.8 specifies
  this design and the thirteen tests it would need before merge.
