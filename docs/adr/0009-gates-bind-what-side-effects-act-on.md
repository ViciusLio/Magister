# ADR 0009 — Gates show, and can bind, what the next side-effect steps act on

- Status: **Proposed** (2026-12-04), awaiting Architect approval and a second-model review
  (it changes gate decisions and audit records: AGENTS.md).
- Date: 2026-12-04
- Depends on: ADR 0002 (gates, `seen_sha256`), ADR 0004, ADR 0006 (Control Room)
- Origin: [evaluation of 2026-12-04](EVALUATION-2026-12-04.md), ADR 0006 (b) "What the
  publication gate binds" and (d) 5

## Context
At the data pack's `gate_publish` the reviewed artifact is the inspector verdict. The dataset
that `catalogue` then publishes is a tool output: the Control Room lists it as context, shows no
content for it and does not bind it. The person "approves publication" while the decision binds
only a verdict. In the data pack no wrong data gets out (`catalogue` re-checks the staged file
hash, `reconcile` compares with the sources), but in general a gate that releases a side effect
should show what that side effect will act on, and the decision should say what the person had
on screen.

Changing the retail line itself (a tool-made summary station reviewed at `gate_publish`) is the
strongest answer, but it changes the line fingerprint and so every existing demo chain, which
ADR 0008 requires to stay byte-identical. This ADR is the smallest safe step that changes no
gate rule and no existing chain.

## Decision

### 1. Engine: optional `seen_context_sha256` on a decision
`Engine.decide(..., seen_context_sha256=None)`: artifact id to SHA-256 of other artifacts of
the run the person had on screen besides those under review. When given (non-empty), every
entry must be an artifact of this run that is current (not superseded), approved or released,
not under review, intact, and whose content hash equals the value; otherwise the decision is
refused before anything changes. The map is written in `gate.decided` as
`seen_context_sha256`, **only when non-empty**: decisions without it, and therefore every
existing chain, are unchanged. It never replaces `seen_sha256` and never makes a decision
easier: it can only add a refusal and a record.

### 2. Control Room: what the approval leads to
`GET /runs/{id}/gate` gains `side_effects`: the `write`/`external` stations after this gate,
up to the next gate, each with the artifacts it will read **as they exist now** and the input
stations that have not produced anything yet (they run after the approval, so nobody can have
seen their output). The artifacts they will read, other than those under review, are returned
in `acts_on`, with full content up to 64 KiB (larger ones are listed without content and are
not bound). The page shows them **expanded**, before the decision form, under "After approval,
these steps act on the world". It hashes every artifact it displays in full, `acts_on` and
context alike, refuses to enable the buttons if a hash differs, and sends the context hashes as
`seen_context_sha256`. The HTTP field is optional, so existing API clients keep working.
*Amended after the review (2026-12-04):* only what is **expanded** on screen is bound: the
`acts_on` artifacts marked `bindable` (current, approved or released) and the run's initial
data (key `@initial`, which every station can read). The collapsed context, which may hold a
superseded parent after an edit, is checked and shown "for context only", never bound. Pending
stations are followed transitively: what they read is in `acts_on` too. Artifacts listed
without content are sent as `unseen_context` and recorded. The limit counts UTF-8 bytes.

For `retail_sales` at `gate_publish`, `catalogue` (write) reads `ingest`, `propose_rules`,
`transform` and `reconcile`: the dataset (rows, row count, net revenue, staged file hash) and
the reconciliation result are shown and bound.

### 3. Pack requirement (docs/packs.md)
A gate that releases a side effect should review a **deterministic, tool-made summary** of what
the side effect will do (what, where, a content hash, counts), and the write tool should refuse
unless what it writes matches the approved hash. The retail line v1 meets this only partly
(binding of `acts_on` in the Control Room, `catalogue`'s staged-hash check and `reconcile`); a
line v2 with a reviewed summary station is follow-up work and will change the line fingerprint.

## What this does not do
- The engine does not force a write station to read exactly what was seen. Artifacts are
  immutable and hash-checked on every read, and between a gate and the next write step only the
  stations listed as pending can produce new artifacts; the audit lets anyone compare
  `gate.decided.seen_context_sha256` with the write station's `station.started.consumed`.
- The Python API and the demo personas do not send `seen_context_sha256`; it stays optional,
  like `seen_sha256` in the Python API.
- Content over 64 KiB cannot be shown on the phone page and is not bound.

## Review (2026-12-04)
A second model (probes in `/tmp/probes3`, not committed) confirmed that refusals leave state
and audit untouched, that tampered pages disable the buttons and that demo chains keep their
bytes. It found, and the branch fixes with regression tests
(`tests/test_review_adr_0008_0009.py`, `tests/server/test_review_adr_0008_0009.py`):
- **H** after a human edit the page bound the superseded parent shown as context, and the engine
  refused every decision: nobody could approve or reject. Now only bindable, expanded artifacts
  are bound (real-browser test: one person edits, another approves; on another run, rejects).
- **M** a read-only station placed between the gate and the side effect could carry data the
  page never showed: inputs are now followed transitively, and the initial data is shown and
  bound.
- **M/L** over-limit content: a visible alert, a byte limit, buttons disabled when an unshown
  artifact is reported altered, unshown ids recorded as `unseen_context`.
- **I** malformed `seen_context_sha256` raises `MagisterError`; no stray "null" text in cards.

## Tests that must exist
1. A decision with correct context hashes is recorded with them; wrong hash, unknown id,
   superseded, proposed or under-review artifact: refused and nothing changes.
2. A decision without context hashes writes exactly the record it wrote before.
3. Server: `gate_publish` of `retail_sales` lists `catalogue` with the dataset in `acts_on` and
   full content; a decision through the API with `seen_context_sha256` is recorded; a wrong one
   is refused.
4. Frontend: the page sends `seen_context_sha256` and uses no unsafe DOM APIs.
5. Golden demo chains unchanged (ADR 0008 test 1).
