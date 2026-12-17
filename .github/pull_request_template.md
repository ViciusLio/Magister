## What changes

<!-- What this pull request does and why. Link the issue or ADR it implements. -->

## How it was verified

<!-- Tests added or run, CI jobs that cover it, what you checked by hand. Say what was NOT
verified (for example: no real provider, Windows only, no Postgres locally). -->

## Production gap

<!-- Mandatory (ADR 0019, rule 6). A pull request without this section is not reviewed.
See docs/production-readiness.md for the areas. -->

- **Areas touched** (docs/production-readiness.md):
- **What this leaves missing for production**:
- **ADR 0019 rules**: does it follow rules 1 to 5 and 7? For each rule it does not follow, say
  why. Rule 1: versioned stores and formats. Rule 2: versioned pack and line contracts. Rule 3:
  public surface and deprecation. Rule 4: pluggable identity, secrets and isolation. Rule 5:
  image and chart in CI. Rule 7: contract suites for pluggable interfaces.
- **Checklist updated**: yes / not needed (why)

## Checklist (AGENTS.md, definition of done)

- [ ] Typed and linted; tests green
- [ ] Gates and audit records covered by tests (if touched; changes to gates, audit or the AI
      Act mapping get a second-model review)
- [ ] Telemetry emitted and documented (if relevant)
- [ ] Docs updated (and the AI Act mapping, flagged for legal review, if relevant)
- [ ] ADR added or updated for any architectural decision
- [ ] No secrets committed
