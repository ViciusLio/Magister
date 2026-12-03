# ADR 0005 — Stop the side-effect ancestor check at human-approved stations (draft)

- Status: **Proposed** (2026-12-03). Not implemented; needs Architect approval and a
  second-model security review before any code change.
- Date: 2026-12-03
- Depends on: ADR 0002, ADR 0004

## Context
`LineDef._check_side_effects` walks **all** ancestors of a `write`/`external` station and
requires every AI ancestor to be reviewed by an earlier gate. An AI station that only feeds
another AI station which a gate then reviews (for example `generate_tests -> inspect ->
gate_publish -> catalogue`) is therefore refused, even though a human approved the output that
the write station consumes. Packs work around it with extra gates or by keeping such outputs
advisory (ADR 0004).

## Option
Stop the ancestor walk at stations reviewed by a gate placed before the write station: a
human-approved artifact would "launder" its own AI ancestry, and only unreviewed AI outputs on
the path after the last approval would need a gate.

## Security implications
- **What the human approves changes meaning.** Today the validator approves an artifact and
  every AI artifact it was derived from has been seen by some human. With the option, a human
  approving the downstream artifact implicitly vouches for upstream AI outputs they may never
  have opened (e.g. tests the inspector ran). Gate UIs would have to show the derivation chain,
  and the audit record of `gate.decided` should list the unreviewed AI ancestors covered.
- **Prompt-injection surface.** Unreviewed AI output can steer the reviewed agent; the human
  sees only the result. A compromised upstream output could shape a plausible-looking artifact.
- **Weaker by default.** It relaxes a structural rule. Per AGENTS.md, packs may only add
  stricter policies; if adopted, it should be opt-in per gate (e.g. `covers_ancestors: true`),
  recorded in the line fingerprint, and default to the current strict behaviour.

## Decision
None yet. Current behaviour (strict, transitive) stays.
