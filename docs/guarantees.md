# Guarantees

What the engine enforces, as code and tests rather than prompts. The other half of this page,
what it does **not** do, matters as much: read both before production.

## Enforced today

| Guarantee | How |
|---|---|
| No unreviewed AI output reaches a station that writes or sends | The line is refused at load time if any write or external station depends, directly or transitively, on AI output that no earlier gate reviewed. A gate also stops the line by position |
| Gated output stays unreadable until approved | An artifact from a station that a gate reviews stays `proposed`; nothing can read it before a human approves it |
| AI stations cannot act on the world | Agents and inspectors are read only; tools must declare their side effect |
| The line cannot change under a run | Frozen definition, re-validated at start, fingerprint checked while live |
| A human saw what they approved | Decisions bound to `seen_sha256`; artifacts hash-checked on open, decide and read |
| Separation of duties | Agents and system accounts cannot decide; the starter cannot approve; an editor cannot approve their own edit |
| A tamper-evident record | SHA-256 chain per run, sealed on close, append-only SQLite triggers, optional HMAC per record |
| Spend cannot silently overrun | Budget checked before each model call, against past spend plus the worst case of the next attempt (real models must bound it, or the engine refuses them under a budget; [ADR 0007](adr/0007-live-llm-adapters.md)); per-provider caps with atomic reservations; failed attempts the provider may have billed are charged; unknown prices charged conservatively; a budget stop is released only with a finite extra budget. Accounting relies on the usage providers report: an overrun is recorded, not prevented |
| People can stop the line | Andon for one run or all runs, without waiting for a running station |

Each guarantee has regression tests, many written from a second model's attempts to break the
engine (`tests/test_security.py`, `tests/server/`).

## What this does not mean

AI output from a station that no gate reviews is `released` and **can feed read-only stations** (for example an AI inspector). Such output is *advisory*: it can inform people at a gate but never drives a write or a send. A validator approving a downstream artifact has not necessarily seen every AI step behind it, and at a gate they approve what is shown to them. Packs should show, and bind the approval to, what will actually be published.

## Not enforced today

1. **Handlers are trusted code** that run in the engine's process. Untrusted tools must run out of process (planned).
2. **Identity is supplied by the caller** unless you configure a directory of principals. The Control Room authenticates with tokens; OIDC/SSO is not there yet.
3. **Truncation or rewrite of the audit database** needs an external anchor (store run heads elsewhere). Planned.
4. **Run state and the global Andon are in memory**: a restart loses live runs (their audit chains stay).
5. **Waivers, gate timeouts and error-rate Andon** are designed but not implemented.
6. **Magister helps you meet AI Act duties; it does not make a deployment compliant by itself.** See [AI Act](ai-act.md).

The complete list, with reproduced attacks and fixes, is in the [threat model](security/threat-model.md).

## A human can still be careless

A validator can approve without reading. The design answer is defence in depth: bind the
decision to what was shown, keep deterministic checks that do not depend on the person (the data
pack's `reconcile` blocks wrong data even when every gate is approved), and record everything.
`magister demo data --persona rubberstamp` shows this live.
