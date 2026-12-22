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
  worst cases that are not finite numbers are no bound (ADR 0007, amended). Only managers and
  architects may start a run with a real model (engine rule, every host; refusals audited as
  `run.start_denied` in the control chain). The Control Room hosts a real model only for lines its
  config opts in (`live_lines`), builds the adapter itself and refuses a bundle that swaps it, and
  otherwise refuses real models, checking the adapter the run would really use (ADR 0010).
- Provider caps hold across restarts: the ledger is persisted in the Control Room's database (own
  tables, `BEGIN IMMEDIATE` per reservation), and reservations open at a crash are charged their
  worst case on recovery (ADR 0010).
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
   database (and the HMAC key, if any) can rebuild a consistent chain. Signed checkpoints published to an
   anchor the writer cannot rewrite detect both, up to the last checkpoint (ADR 0022, Accepted,
   `docs/audit-anchoring.md`); records after it stay unanchored. The beta file anchor is only as immutable
   as where it lives (beta only, not evidence); nothing is anchored by default; the object-storage adapter (S3 Object Lock, Azure immutable blob) and Control Room
   wiring are not there yet.
4. **Global Andon and run state are in memory by default.** A restart loses them, and the Control
   Room shows the persisted chains of lost runs as "interrupted", verified without an anchor. With
   `persist_runs` (ADR 0013, Accepted, off by default) they are saved in the database: see "Run-state persistence"
   below for what that does and does not protect.
5. **Gate timeouts, waivers and error-rate Andon triggers** (ADR 0002) are not implemented yet.
6. Magister helps operators meet AI Act duties; it does not make a deployment compliant by itself.
7. **Real models (ADR 0007)**: keys come from env vars (or an owned `chmod 600` file in a folder
   others cannot write) and are kept out of logs, records, errors, telemetry and `repr`, also when a
   hostile server echoes them truncated, case-changed, split or base64-encoded; anyone who can read
   the process environment or the config file has them, and a malicious server can put anything in
   the *answer text*, which is model output and not redacted. Spend accounting relies on the usage
   providers report and is per ledger (in memory per process, or per SQLite file with `--ledger` and
   in the Control Room): set the provider's own spend limit. Anyone who can write the database file
   can rewrite the ledger tables (they are not HMAC-protected like the audit chain); what each run
   was charged stays verifiable in its chain. Crash recovery relies on POSIX `flock` on a local
   filesystem. The configured key is removed from model answers; other secrets a malicious server
   puts in an answer are not. Model output stays
   untrusted data, parsed and validated, never executed. Subscription logins are not supported.
   Adapters were tested against a local fake server only.
8. **Control Room (v0)**: every authenticated principal, **agent tokens included**, can read every run (live
   runs included; only `/api/v1/models` is limited to managers and architects), gate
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
    unless the opt-in boundary below is proven. The check result proves that the listed inputs gave
    the expected text in a process that did not know them, nothing more; a malicious patch is
    stopped only by the person at `gate_code`.

    **Opt-in separate-user boundary (ADR 0014, Accepted), Linux only.** With
    `Workspace.isolation = SeparateUser(...)` (`magister demo sdlc --check-user magister-check`)
    the runner runs as a dedicated unprivileged user through `sudo -n -u`, with an empty
    environment, on a copy it owns, with no IP network (a per-user `iptables`/`ip6tables` reject
    rule installed once by `packs/sdlc/scripts/setup-check-user.sh`), and every process of that
    user is killed after the run. It is a minimal boundary (one OS user, not a container or a
    namespace). The engine *proves* it at the start of the run, before every check and right
    before the pull request (a probe through the same launcher must fail to read the engine's
    `/proc/<pid>/environ`, a private sentinel and the configured secret files, to create files in
    engine folders and to open sockets; the engine checks its own listeners and positive
    controls) and stores each proof as an `isolation` artifact (hash in the chain). Only then,
    and only if the proof probed at least one secret path (the models file) and found no secret
    readable by others, does the pack accept a live model. Still open with the boundary: files readable by others
    (a default repository checkout, `/etc`) and world-writable folders (`/tmp`), the process list,
    abstract Unix sockets and the shared kernel. Without the firewall rule the proof fails and live
    runs are refused, with no override. The engine's user can run anything as the check user; one engine
    per check user. Tested on GitHub's Ubuntu runners only; not usable on Kubernetes as it stands
    (no `sudo`, no `CAP_NET_ADMIN` in a typical pod: the proof fails and live runs are refused).
    Other boundaries plug in through the `Boundary` Protocol; a boundary implementation is
    trusted code, and the pack only checks that its proof passed, claims isolation and names
    the configured kind.

## Run-state persistence (ADR 0013, Accepted 2026-12-17)
New asset: the saved state of live runs (artifact payloads, statuses, cursor, pending gate,
Andon) in the `run_state` table, which an attacker could use to skip a gate (mark an artifact
approved, move the cursor) or to replay a step. Considered:
- **Editing the saved state** (an approved artifact, a moved cursor, a dropped gate): every
  document carries an HMAC with the audit key (domain-separated from record MACs); a bad MAC ends
  the run as failed, recorded. Tested.
- **Rolling back to an older, correctly signed state** (to decide a gate twice or re-run a
  step): the document records its position in the chain; records after it other than refusals
  end the run. Tested.
- **Forging state without the key** (Python API with no `audit_key`): restore is refused
  without a key (Architect, 2026-12-17). Tested.
- **A correctly signed but wrong document** (a bug, or someone holding the key): artifact ids and
  hashes, `run.started`, the run's Andon and budget must match the chain, and the saved spend may
  not be lower than the chain's charges. Tested (zero cost, released Andon, other budget).
- **Deleting or redirecting the record of the current control chain** (second-model review,
  critical): it released a pulled global Andon; now a missing record, or one naming a chain that
  is not the latest, pulls it. Tested.
- **A step re-executed after a crash** (a second publication or e-mail): a marker is saved before
  each step's first record; a step that recorded anything after it is never run again
  (`station.interrupted`, run failed). Tested with a `write` step.
- **A stop cord released by a restart**: the global Andon is rebuilt from the control chain; an
  unverifiable chain counts as pulled; runs found between steps come back stopped. Tested.
- **A different model or line after a restart**: a run whose model was simulated refuses a real
  adapter and vice versa; a line whose definition changed, or a live line no longer configured
  with the same provider and model, ends the run.
Not addressed: someone holding both database write access and the key (as for the chain, item
3); two servers on one database; files in the run's workspace changed while the server was down
(only packs that bind file hashes, like the data pack's `catalogue`, notice); a crash between a
state-changing record and the next save ends the run (fail closed, never resumed wrongly).
Second-model review done (Sonnet, 2026-12-17); findings fixed as above.

## Saving through a connector (ADR 0031, first slice, 2026-12-22)
New asset: a folder outside Magister where approved results are written. The full table of attacks
is in the [ADR](../adr/0031-connector-contract.md#attacks-on-this-design). Tested:
- **A write nobody approved**: no gate, a gate on another station, a changed text, destination or
  rendering, an artifact marked approved in the saved state. The approval is read from the verified
  chain and must bind the same `write_sha256`.
- **One person writes and approves**: the starter and every editor of the text, in any version it
  came from, are refused, also when the gate opens again with another artifact.
- **Text that escapes**: into the path (the name has no data), into Markdown or HTML (everything is
  escaped, checked with an independent CommonMark parser), or hidden from the reader.
- **The folder**: links, junctions, network and device paths, overlap with Magister's own files, a
  folder swapped while the server runs, an existing file with the same name.
- **A write that is never reported**: when the audit store fails after the intent, the saved state is
  kept and the next restore records `connector.unresolved` and closes the run. Nothing is written again.
- **Leaks**: exceptions become codes; no path reaches the chain, the logs or the API.
Not addressed: whoever controls the folder's parent or the server's account; a Python handler that
writes by itself; a network share mounted on Linux or macOS, which is not recognised.
**Reject and dictate remains possible**: a reviewer rejects with a note that dictates the text, the
agent writes it, and the same reviewer approves it. The engine treats only an `edit` as authorship.
The note is in the chain, so an auditor can see it. A line that needs more adds a second gate with
another person.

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

## Control Room live lines (ADR 0010, Proposed, 2026-12-04)
New assets: the right to spend real money and the provider ledger. Considered:
- **A validator, system or agent token starting a paid run**: refused by the engine
  (`start_live_run`: managers and architects), before a workspace is prepared, and recorded in the
  control chain (`run.start_denied`, coalesced so refusals cannot flood it).
- **A paid line appearing by installing a pack**: live variants are hidden unless the server config
  names them in `live_lines`; a misconfigured entry (unknown line, provider, missing key, no bound on
  spend) stops the server.
- **A pack choosing its own model, key or ledger**: the room builds the adapter from the server's
  models config and refuses a bundle whose adapter is not that object. (Packs remain trusted code: a
  handler that calls a provider directly is invisible, as before.)
- **A script starting a billed run by mistake**: `confirm_live: true` is required.
- **Restarts and crashes forgetting spend**: the ledger persists; open reservations are charged as
  worst case on recovery. Over-counting is possible (a second process on the same file). Under-counting
  is possible too: a recovered reservation is deleted and its late settle ignored, so an overrun of that
  attempt is not recorded, and an unreliable `flock` or a removed lock file in `<db>.owners/` can make a
  live owner look gone.
- **Key exposure through the new surfaces**: `/models` returns names, models and a boolean; tests read
  the database file, every API response of a live run (with a provider that echoes the key in an
  error) and the captured logs.
Not addressed: per-period budgets, ledger integrity against someone with write access to the database,
multi-process servers, approval of each paid start by a second person.

Second-model review of ADR 0010 (2026-12-04), fixed with regression tests
(`tests/test_review_adr_0010.py`, `tests/live/test_review_adr_0010.py`,
`tests/server/test_review_adr_0010.py`, `tests/test_spend_ledger.py`):
- **Locked database**: a billed call whose ledger settle failed disappeared from the chain, and an audit
  lock could leave a chain without its closing record. Now the adapter charges the call in a
  `ProviderError` (recorded as `llm.call_failed`), the audit store retries a locked append for 30 s, and
  `run.ended` is attempted even when the failure record could not be written.
- **Recovery against live owners**: opening the ledger (even read-only) charged a running server's
  in-flight reservations. Recovery now needs proof that the owner is gone (a per-owner `flock` the kernel
  releases at process death) and never runs on read paths.
- **Refusal flooding**: unregistered identities of any kind are refused before any record; actors and line
  names are capped; coalescing is per principal; windows are evicted with their counts written; pending
  counts are written at shutdown.
- **Leaks**: httpx/httpcore logged the provider URL and echoed response headers (with the key, at DEBUG);
  both loggers are now held at WARNING. The configured key is removed from model answers before they
  become artifacts (other secrets in answers are not: model output is untrusted data).
- **Ledger hygiene and input strictness**: settle by id and provider, at most once; full-precision
  amounts; invalid caps refused by the ledgers themselves; renamed providers warned about; strict
  `confirm_live` and `budget_usd`; duplicate JSON keys refused; `build_live` must be callable.
