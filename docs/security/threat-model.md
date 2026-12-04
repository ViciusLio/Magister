# Threat model and trust boundaries

Status: living document. Findings come from the independent review of 2026-12-03 (a second model
tried to break gates, audit and Andon; every item was reproduced and is covered by `tests/test_security.py`).

## What Magister enforces today
- Gates are data-flow rules: stations only read approved or released artifacts; output of a station a
  gate reviews stays unreadable until approved; no `write`/`external` station may depend on AI output no
  earlier gate reviewed (unreviewed AI output can still feed read-only stations, where it is advisory);
  AI stations cannot have side effects; the line is frozen, re-validated at start and fingerprinted
  while a run is live.
- Artifacts live as canonical JSON and are hash-checked when a gate opens, when it is decided and when read.
  A decision can be bound to the exact hashes the human saw (`seen_sha256`), and in the Control Room also
  to what the `write`/`external` steps after the gate will read (`seen_context_sha256`, ADR 0009).
- Provenance (ADR 0008): the record flag `simulated` is true only for a full rehearsal; runs with a real
  model or real people say so in `run.started`. The model fact follows the adapter.
- Spend: a run with a real model is refused at start when nothing bounds what it can spend, and caps or
  worst cases that are not finite numbers are no bound (ADR 0007, amended); the Control Room refuses
  real models altogether for now, checking the adapter the run would really use.
- Second-model review of ADRs 0008/0009 (2026-12-04): edit deadlock at the gate page, undeclared history
  shown as rehearsal, forged rows crashing `audit verify`, `simulated` provider name, pass-through stations
  around the binding, over-limit content, invalid caps, loose provenance arguments and adapter swaps:
  fixed with regression tests (`tests/test_review_adr_0008_0009.py`, `tests/server/test_review_adr_0008_0009.py`).
- Humans decide: agents and system principals are refused; the starter cannot approve; the editor cannot
  approve their own edit (it returns to the gate for a second person). Identities are case-normalised.
- Audit: SHA-256 chain per run, sealed by a closing record, append-only SQLite triggers (including a sequence
  check that blocks `INSERT OR REPLACE`), optional HMAC per record, `--expect-head` and `--require-sealed`.
- Andon: pulled without waiting for a running station; per-run lock prevents overlapping executions;
  budget is checked before each model call; a budget stop can only be released with extra budget;
  outputs of a station that was stopped mid-way are discarded.

## What it does NOT enforce (read this before production)
1. **Handlers are trusted code.** They run in the engine's process and Python cannot sandbox them.
   Anything untrusted (user-supplied tools, third-party plugins) must run out of process. Planned.
2. **Identity is supplied by the caller.** Pass a `directory` of registered principals to refuse unknown
   ones. The Control Room (ADR 0006, `docs/control-room.md`) authenticates with tokens stored as
   SHA-256 digests and passes its principals as the directory; OIDC/SSO is not there yet. Anyone who can
   edit the server config or the Python environment can mint identities.
3. **Truncation and wholesale rewrite need an external anchor.** Anyone with full write access to the audit
   database and no key can rebuild a consistent chain. Use `audit_key` and store run heads outside the
   database (a separate system, WORM storage). External anchoring is planned.
4. **Global Andon and run state are in memory.** A restart loses them; persistence is planned. The
   Control Room shows the persisted chains of lost runs as "interrupted", verified without an anchor.
5. **Gate timeouts, waivers and error-rate Andon triggers** (ADR 0002) are not implemented yet.
6. Magister helps operators meet AI Act duties; it does not make a deployment compliant by itself.
7. **Real models (ADR 0007)**: keys come from env vars (or an owned `chmod 600` file in a folder
   others cannot write) and are kept out of logs, records, errors, telemetry and `repr`, also when a
   hostile server echoes them truncated, case-changed, split or base64-encoded; anyone who can read
   the process environment or the config file has them, and a malicious server can put anything in
   the *answer text*, which is model output and not redacted. Spend accounting relies on the usage
   providers report and is per process: set the provider's own spend limit. Model output stays
   untrusted data, parsed and validated, never executed. Subscription logins are not supported.
   Adapters were tested against a local fake server only.
8. **Control Room (v0)**: every authenticated principal, **agent tokens included**, can read every run, gate
   content and audit timeline; the server must sit behind a
   TLS proxy to leave the machine, which must overwrite `X-Forwarded-For` and time out slow request
   bodies; sessions and rate-limit counters are in memory. See ADR 0006.

9. **`side_effect` is self-declared.** The line author declares whether a tool is `read`, `write` or
   `external`, and handlers are trusted code. A tool declared `read` that fetches a URL taken from
   unreviewed AI output is an exfiltration channel the side-effect rule does not see (it lets read-only
   stations consume released AI output). Review what every `read` tool really does (ADR 0004).

10. **Provenance is declared by trusted code** (ADR 0008): the host declares whether the people are
    simulated, the adapter whether the model is. A host or adapter that lies is not detected. Chains
    written before ADR 0008 by the Control Room or `--live` are flagged `simulated: true`; read them with
    `run_provenance` and treat old Control Room runs as decided by real people.
11. **What a publication gate binds** (ADR 0009): the engine does not force a write step to read exactly
    what was shown at the gate (artifacts are immutable and hash-checked, and the audit lets anyone
    compare `seen_context_sha256` with the step's `consumed`); inputs produced after the approval are
    listed as pending and nobody has seen them; content over 64 KiB is not shown or bound (it is recorded
    as `unseen_context`); a malicious server could still omit artifacts from the page (the server is
    trusted); the Python
    API and the demo personas do not send context hashes.

12. **SDLC pack (ADR 0011, Proposed): checks run approved, model-written code as the engine's user.**
    `sandbox_test` is declared `external`. The runner is a separate process with closed stdin, its
    own process group (killed on exit and timeout, plus a best-effort kill of processes carrying the
    run's environment marker), rlimits (CPU, address space, file size, open files, processes), a
    capped output file and a stripped environment, on a copy without `.git`, bytecode or the check
    file. It is not an isolation boundary: the code can still read the engine's environment through
    `/proc/<ppid>/environ`, read and write the user's files (the original repository, the outbox),
    and use the network; as root the process limit does not apply. The pack refuses live models
    until checks run in a container or VM. The check result proves that the listed inputs gave the
    expected text in a process that did not know them, nothing more; a malicious patch is stopped
    only by the person at `gate_code`.

## SDLC pack review (2026-12-04)
A second model attacked the SDLC pack (line v1) with reproducing probes: checks passed without
running (`sys.exit(0)`, `__eq__` always true, stale `.pyc`), path traversal through
`allowed_paths`, `check_command` and the ticket key, approvals not bound to the repository state,
symlinks followed and FIFOs blocking the copy, daemons outliving the run, unbounded output and
model fields, a quadratic parser regex, human edits bypassing the scope check, duplicate paths,
a PR text different from what the release gate showed, and PR files overwritten. Fixed in line
v2, each with a regression test (`packs/sdlc/tests/test_review_fixes.py`); limits in item 12.

## Live adapters review (2026-12-04)
A second model probed the live adapters (key leaks, budgets under concurrency, hostile usage
figures and bodies, slow responses, config tricks). Fixed, each with a regression test
(`tests/live/test_review_fixes.py`): atomic per-attempt reservations against provider caps; a true
input-token bound; charging of sent attempts that did not end clean; redaction before truncation;
records for every billed call; whole-attempt and whole-call time limits; boundary errors, printable
error texts, no echo of misplaced keys, stricter config ownership and placeholder rules; the engine
refuses adapters that cannot bound their cost under a budget. See ADR 0007, "Review".

## Control Room review (2026-12-04)
A second model probed the Control Room (audit floods, lockout, remote mode, sessions, forged history,
state/audit ordering, races). Fixed, each with a regression test: refusals are coalesced per window and
global refusals go once to the engine's control chain; verification reads records and head together;
the timeline is paged; a correct token is never locked out; non-loopback origins force HTTPS, HSTS and
proxy headers; cookie sessions are for humans only, five per principal; starts are checked before a
workspace is prepared and capped; persisted history is verified before it is shown; the engine writes
the audit record before it changes a decision or a release; a late halt after a release does nothing.
