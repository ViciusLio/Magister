# ADR 0010 — The Control Room hosts live lines: who may spend, a persistent ledger, explicit opt-in

- Status: **Proposed** (2026-12-04). Second-model review done 2026-12-04 (see "Review"; R1-R7 and
  I8 fixed with regression tests); awaiting the Architect's approval (it changes who can spend,
  cost accounting and audit records: AGENTS.md). It implements decisions the Architect took on
  2026-12-04, recorded as an amendment to [ADR 0007](0007-live-llm-adapters.md).
- Date: 2026-12-04
- Depends on: ADR 0006 (Control Room), ADR 0007 (live adapters, budgets), ADR 0008 (provenance),
  ADR 0009 (what gates bind)
- Answers: ADR 0006 open question 1 (who may start a run), ADR 0007 open questions 1-3
- Amends: ADR 0006 amendment 2 and ADR 0008 section 6 ("hosts stay simulated-only"),
  ADR 0007 sections 4 (ledger in memory) and 8 (Control Room)

## Context
The Control Room refuses any run whose model is not simulated (ADR 0008 section 6), because
nobody had decided who may spend real money from a phone, and because the per-provider ledger
lived in memory, so a restart forgot what had been spent. The Architect decided on 2026-12-04:

1. Only principals with role **architect** or **manager** may start a run that uses a real
   (non-simulated) model from the Control Room; validators and others cannot; **agents and
   system tokens never can**. The check lives in the engine/room layer and a refused start is
   audited, coalesced like the existing refusals.
2. The per-provider spend ledger becomes **persistent across restarts**, in the same SQLite
   database the Control Room uses, in a new table that is never part of the audit chain tables.
   The reservation/settle semantics of ADR 0007 are kept. Crash-safe: a reservation still
   outstanding at a crash is charged as its worst case on recovery. The CLI and the demo keep
   working, with an explicit `--ledger` path or the in-memory default.
3. Unknown-price calls stay charged at the cap derived from the provider's `max_call_cost_usd`
   and `max_tokens`, as already scaled (ADR 0007 section 4).

This ADR says how. Defaults do not change: without the new configuration the Control Room hosts
simulated models only, exactly as before.

## Decision

### 1. Permission to start a run with a real model (engine)
- New permission `start_live_run`, held by **managers** and **architects** (architects hold
  every permission). Validators, humans without a role, agents and system principals never hold
  it: `Principal.has` already refuses every permission to non-humans.
- `Engine.check_can_start(principal, *, real_model=False)` refuses with `PermissionDenied` when
  `real_model` is true and the principal lacks `start_live_run`. `Engine.start` derives
  `real_model` from the adapter the run would use (not simulated, as for `model_simulated`) and
  makes the same check **before** the spend-bound check and before anything is recorded for the
  run. So the rule holds for every host that configures a directory of principals. Without a
  directory the role is whatever the caller declares (threat model, item 2). System principals
  can therefore never start a real-model run: a scheduler needs a manager's identity. That is
  wider than the Architect's decision and needs confirming (see "Open decisions"). (Stricter
  than "from the Control Room"; chosen because the engine has no notion of which host calls it,
  and fail-closed is the rule. Existing callers, `magister demo data --live` included, already
  start as architect or manager.)
- The permission covers starting. Once a run exists, a validator's approval, or a rejection
  that sends the work back to an earlier station, runs the next AI stations and spends within
  the run budget, and a manager can raise that budget on an Andon release by any positive finite
  amount (`Engine.release_andon`; the HTTP API accepts up to 1,000,000 USD per release); only
  the provider cap limits that.
- A refused real-model start has no run chain yet, so it is written to the engine's **control
  chain** (`control-...`, ADR 0006 engine change 2) as `run.start_denied` with `reason`, `line`
  and `real_model: true`, through the same coalescing as `andon.denied` (one record per
  principal, line and reason per window; the next one carries `repeats_not_recorded`). Agents
  were already refused at start ("agents cannot start runs"); with a real model that refusal is
  now audited too. Unregistered identities are refused before any record, as for every other
  action. Refused starts of **simulated** runs stay unaudited, as before.
- The Control Room asks `check_can_start(principal, real_model=True)` for an opted-in live line
  before it prepares a workspace (ADR 0006), then `Engine.start` checks again with the adapter.

### 2. Persistent spend ledger
- `magister.live.ledger` (no httpx needed) holds the in-memory `SpendLedger` (unchanged
  behaviour) and a new `SqliteLedgerStore(path)` that gives one `SqliteSpendLedger` per provider.
  Both implement the attempt-level interface the adapters now use:
  `reserve_attempt(usd) -> Reservation`, `settle_attempt(reservation, actual_usd)`,
  `release_attempt(reservation)`, `remaining()`, `spent_usd`, `cap_usd`. The in-memory ledger
  keeps its float API (`reserve`, `settle`, `release`, `charge`) for existing callers.
- Tables, created if missing in the given SQLite file, never touched by the audit store and with
  no link to the audit chain:
  - `spend_ledger(provider TEXT PRIMARY KEY, spent_usd REAL NOT NULL)`: cumulative spend;
  - `spend_reservations(id TEXT PRIMARY KEY, provider TEXT, amount_usd REAL, owner TEXT,
    state TEXT CHECK (state IN ('open','recovered')), created_at TEXT)`: attempts in flight.
- Every operation is one `BEGIN IMMEDIATE` transaction, so reservations are atomic across
  threads **and processes** sharing the file. `reserve_attempt` refuses when
  `spent + open reservations of the provider + worst case > cap` (as in memory).
- **Recovery** (when a store is opened for writing): every `open` reservation whose owner is
  **proven gone** is added to spent (the provider may have billed the attempt that was in flight
  when its process died) and then deleted. *Amended after the review (R2):* each writing store
  holds an exclusive advisory lock (`flock`) on `<db>.owners/<owner>.lock` while it is open; the
  kernel drops it when the process dies, so "gone" means the lock can be taken or the file is
  missing. Reservations of live owners are never touched, and a **read-only** store
  (`magister models list --ledger`) recovers nothing and cannot reserve. Without `flock`
  (not POSIX) nothing is recovered automatically: open reservations keep counting against the
  cap. Recovered reservations are charged and deleted; a settle that arrives later is ignored,
  so an overrun of such an attempt is not recorded. The `recovered` state remains only for rows
  written by an earlier version (purged after two days).
- *Amended after the review (R7):* a settle matches the reservation by id **and** provider; one
  that is not there (settled already, or another provider's) charges nothing, so settling twice
  never charges twice. Amounts are kept at full float precision (no rounding to 1e-8), and both
  ledgers refuse caps and amounts that are not finite, non-negative numbers (NaN, infinity,
  strings, booleans). Spend is recorded per provider **name**: a provider renamed in the models
  config starts from zero under its new name; the registry logs a warning for every name with
  recorded spend that is no longer configured.
- Spend is cumulative and has no period: raising `budget_usd` in the models config is how a
  manager allows more. The provider's own spend limit stays the only cap that also covers
  other software and machines.
- The Control Room uses its audit database (`--db`) as the ledger file. `magister demo data
  --live --ledger PATH` and `magister models check --ledger PATH` use the given file; without
  `--ledger` they keep the in-memory ledger of ADR 0007.
- Recovery and ledger state are not audit records (the chain records what each run was charged,
  `llm.call.cost_usd` / `llm.call_failed.charged_usd`). A recovery is logged as a warning with
  provider and amount.

### 3. Unknown price (unchanged, now documented as decided)
A model with no `prices` entry and no `assume_price` is charged, per call,
`max_call_cost_usd × ceil(max_tokens / 1024)` (default 0.05 USD per started 1024 tokens of
`max_tokens`), recorded as `cost_basis: cap`, `cost_known: false`. That figure is also the call's
worst case for the budget check. Nothing changes in code.

### 4. Explicit opt-in in the server config
```yaml
models_config: magister.models.yaml   # relative to the server config; default $MAGISTER_MODELS
                                      # or ./magister.models.yaml, read only if live_lines is set
live_lines:
  retail_sales_live:                  # an installed line that has a live variant
    provider: groq                    # a provider name from the models config
    model: llama-3.3-70b-versatile    # optional: the provider's model by default
    budget_usd: 0.50                  # optional: replaces the line's own run budget
```
*Historical example (2026-12-17): Groq has since shut down `llama-3.3-70b-versatile`, and
[ADR 0024](0024-live-run-budget-from-the-lines-worst-case.md) supersedes the budget part: without
`budget_usd` the run budget is the line's worst case, and 0.50 is below the data line's
($0.60 with no prices), so it now needs `allow_low_budget: true`. The decision below is
unchanged.*
- `LineSpec` gains an optional `build_live(workspace, adapter) -> RunBundle`. A spec with
  `simulated=False` and a `build_live` is a **live variant**. `app_from_config` **drops every
  live variant not named in `live_lines`** (logged), so installing a pack never exposes a paid
  line by itself. `live_lines` naming a line that is not installed, not allowed by `lines`, or
  has no `build_live`, a provider that is not configured, a missing or invalid key, or a line
  with neither a run budget nor a provider cap: the server **does not start** (`ConfigError`).
  A run budget alone bounds one run, not the total: without `budget_usd` on the provider, runs
  can be started one after another and the ledger only records. Set a provider cap for every
  hosted live line. (Whether the server should refuse a hosted live line without a provider cap
  is an open decision: see "Open decisions".)
- The room builds a **fresh adapter per run** from the registry (sharing the provider's
  persistent ledger) and calls `build_live(workspace, adapter)`; the bundle's adapter must be
  **that same object** and must not declare `simulated`, otherwise the start is refused. A
  `budget_usd` override replaces the line's budget for that run (the recorded `line_sha256` is
  the line actually run). The engine then applies ADR 0007's rules (BudgetAware, a bound at
  start, pre-call checks, provider cap with reservations) and ADR 0008's provenance
  (`model_simulated: false`, `people_simulated: false`, so the record flag `simulated: false`).
- Lines that are not opted in behave exactly as before, with the same refusals and messages.

### 5. API and page
- `POST /api/v1/runs` for a live line needs `"confirm_live": true` (like `confirm` on Andon
  actions): a script cannot start a billed run by naming the wrong line. The permission check
  comes first, so a refused principal is audited whatever the body says.
- `LineOut` and `RunSummary` gain `model_provider` and `model_name` (null for simulated models);
  `LineOut.budget_usd` is the budget a run will really get.
- `GET /api/v1/models`: for principals holding `start_live_run` only (403 for others), the
  providers of the loaded models config: `provider`, `model`, `key_present` (a boolean). No base
  URL, key env var name, key source, prices or key. An empty list when no live line is enabled.
- The page labels live lines and runs "live model: real spend" plus provider and model, shows
  the run's cost against its budget, and for a live line shows the budget and a confirmation
  step before starting. People without `start_live_run` see why the button is disabled (the
  server refuses anyway).

### 6. Data pack
`magister-data` registers `retail_sales_live` through the existing `magister.lines` entry
point: the retail line with the adapter the host gives it, JSON repairs on (as `--live`) and
the line's budget unless the server overrides it. It is invisible unless `live_lines` names it.

### 7. Secrets
Keys stay inside the adapter (`Secret`, ADR 0007). Nothing added here puts a key, a key env var
value or a base URL in the API, the page, the audit chain or the ledger tables. Tests read the
whole database file, every API response of a live run and the captured logs, and look for the
key.

*Corrected after the review (R5, R6):* the first version also claimed "or the logs", which was
not true: httpx logs every request URL at INFO and httpcore every response header at DEBUG, so a
provider echoing the key in a header put it in a DEBUG log. Building an adapter now sets the
`httpx` and `httpcore` loggers to WARNING, and the adapter writes its own INFO line per attempt
(provider, attempt number, HTTP status or problem: no URL, header or body). Model **answers**
are untrusted output and are stored as artifacts: the configured key of the provider that
answered is now replaced by `***` in the answer text (exact, case-insensitive, split by blanks or
invisible characters, base64-encoded) and in the model version. Not redacted in answers: other
providers' keys, other environment values, and key-shaped strings that are not the configured
key (to keep legitimate output intact).

### 8. Robustness of accounting and audit (review R1, R3, R4, I8)
- **A billed call never vanishes.** If the ledger cannot be written after an attempt was sent
  (for example the database is locked longer than its 30 s timeout), the adapter raises a
  `ProviderError` charging what the provider may have billed (`charged + worst case`), so the
  engine writes `llm.call_failed` and the run's cost includes it; the reservation stays open and
  counts against the cap until a recovery. A reservation that cannot be made sends nothing and
  charges nothing. If the audit record of a successful call (`llm.call`) cannot be written, the
  station fails with `charged_usd` in `station.failed`.
- **The closing record is always attempted.** `SqliteAuditStore` retries a locked or busy
  append for up to 30 s; a failure record that still cannot be written does not prevent the
  attempt to write `run.ended`; if even that fails, the run ends FAILED in memory with a reason
  saying the chain has no closing record (verification then reports it unsealed).
- **Refusals cannot flood.** A real-model start by an identity not in the directory is refused
  **before** anything is recorded, whatever its kind; actors are capped at 64 characters and the
  line name is recorded only if it is a plain name (else `?`); refusals are coalesced per
  principal and reason (not per line name); expired windows are evicted, their pending counts
  written first; the server writes all pending counts at shutdown (`Engine.flush_denials`). The
  "start refused" log line is coalesced per principal, line and kind per minute.
- **Opt-in mistakes.** `LineSpec.live_variant` requires a callable `build_live` (otherwise the
  server refuses to start); a pack that fails to build a run is answered `500 line_error`, not as
  a malformed request. `confirm_live` must be the JSON value `true` (not `1` or `"true"`),
  `budget_usd` in `live_lines` a number (not a string or boolean), and request bodies with a
  repeated JSON key are refused (`400`).
- History: an interrupted or failed live run also shows its provider from `llm.call_failed`.

## What this does not solve
- Run state is still in memory (ADR 0006): a restart loses live runs. Their spend is kept: what
  was charged is in the ledger and in the chain, and attempts in flight are charged their worst
  case on recovery.
- Stations still run in the request thread: a slow provider makes the start or decision request
  slow. The provider's `timeout_s` bounds each attempt and `deadline_s` each model call, not the
  request: a request that runs several AI stations can take several deadlines.
- One server process per database is still the supported deployment. The ledger is safe with
  several processes on one file (transactions), the rest of the server is not.
- The cap covers what Magister can bound and what providers report (ADR 0007): set the
  provider's own spend limit too.
- The ledger has no time window and no reset command; it is cumulative per provider name
  (renames are warned about, not migrated).
- The ledger tables are not HMAC-protected: someone who can write the database can rewrite
  spend (deleting a row resets a provider's spend). What each run was charged stays verifiable
  in its chain.
- Recovery needs POSIX `flock` on a local filesystem. Without `flock` (other platforms), open
  reservations of dead processes keep counting until removed by hand. Where `flock` is
  unreliable (some network filesystems), or if someone removes a lock file in `<db>.owners/`,
  a live owner can be taken for gone and its reservations charged early; its later settles are
  then ignored, so an overrun of those attempts is not recorded (under-counting is possible).
- Read permissions are unchanged except `/models`: everyone authenticated can read live runs.
- Prompts go to the provider, including what a pack puts in them from the run: the data pack
  sends a validator's rejection notes to the model on rework. Nothing here filters them.
- The AI Act mapping (`docs/ai-act.md`) and the telemetry (`docs/observability.md`) are not
  updated for live lines: no new span or metric for refused starts, ledger state or recoveries.
  Both are pending.
- Recovery charges are logged as warnings, not audited: no chain records them.
- The global Andon is still in memory (threat model, item 4): it does not survive a restart,
  while the live lines it stopped can be started again.
- The ledger lives in the audit database: restoring a backup of that file rolls recorded spend
  back to the backup's state (the chains of later runs are lost with it).
- The audit database now also holds mutable tables (`spend_ledger`, `spend_reservations`), and a
  folder `<db>.owners/` with lock files sits next to it: backups, permissions and retention
  policies for the audit file must account for both.

## Alternatives considered
- **Permission in the room layer only**: rejected; the engine is the one place every host goes
  through (ADR 0006: the engine authorises), and a script would bypass a room-only check.
- **A grantable permission, so a `system` scheduler can start live runs**: deferred; non-humans
  hold no permissions today, and granting one would change `Principal.has` for every action.
  Open decision 2.
- **A separate ledger file instead of the audit database**: not chosen; the Architect's
  decision (Context, item 2) puts it in the Control Room's database, one file to back up and
  one path to configure. The cost is that the audit file now holds mutable tables (see
  "What this does not solve").
- **Per-period caps (daily, monthly)**: deferred; the provider's own console limit covers it,
  and a period needs a clock and reset rules nobody has decided.
- **A second person approving each paid start**: deferred; not part of the Architect's decision,
  which names who may start; listed as not addressed in the threat model.

This ADR departs slightly from ADR 0006 ("the ADR does not invent a second policy in the web
layer"): `GET /api/v1/models` is refused to principals without `start_live_run`, and the room
requires `confirm_live` for a live line (`server/room.py`, `Room.models` and `Room.start_run`).
Both reuse the engine's permission or add a confirmation, not a new role rule.

## Open decisions (for the Architect)
1. **Refuse hosted live lines without a provider cap.** Today `live_lines` accepts a line with a
   run budget and no provider `budget_usd` (the `ConfigError` in `_bind_live_lines`,
   `server/app.py`, needs only one of the two). Unchanged by this ADR until decided.
2. **System principals and real models.** The engine refuses every system principal a
   real-model start, so a scheduler must run under a manager's identity. Confirm, or decide a
   way to grant it (see "Alternatives considered").

## Tests that must exist
1. Engine: manager and architect can start a real-model run; validator, role-less human, agent,
   system cannot; each refusal is one `run.start_denied` in the control chain, coalesced; a
   simulated run is still startable by a validator and no control chain is created.
2. Ledger: atomic reservations (threads), persistence across reopen, crash recovery charges
   the worst case, release of a recovered reservation refunds nothing, the tables are separate
   from `audit`.
3. Server: a live variant is hidden without opt-in and refused with the old message when given
   directly; config errors fail closed; a manager starts a live run against a local fake
   provider (records `model_simulated: false`, `people_simulated: false`, `simulated: false`);
   a validator gets 403 and the refusal is audited; `confirm_live` is required; Andon stops a
   live run and a provider budget stop is recorded; `/models` for managers only, booleans only;
   the key appears in no response, no log line and nowhere in the database file; spend survives
   a restart.
4. Browser: a validator cannot start a live line (disabled, and the API answers 403); a manager
   confirms and starts one.
5. Data pack: `retail_sales_live` runs through the Control Room against a fake provider.
6. Golden demo chains unchanged (ADR 0008 test 1).

## Review (2026-12-04)
A second model (probes `/tmp/probes4`, not committed) confirmed that the permission held over
HTTP and in the engine, the provider cap held under concurrency (40 concurrent starts, 8
processes), the opt-in failed closed, `/models` and the database held no secrets and the
provenance labels were right. It found, and the branch fixes with a regression test each
(`tests/test_review_adr_0010.py`, `tests/live/test_review_adr_0010.py`,
`tests/server/test_review_adr_0010.py`, the `r2`/`r7` tests in `tests/test_spend_ledger.py`):
- **R1 (M)** a billed call vanished from the chain when the ledger settle failed on a locked
  database, and an audit lock could leave a chain with no closing record: section 8.
- **R2 (M/L)** opening the ledger (even for `models list`) recovered and charged the open
  reservations of a live server: recovery only of owners proven gone, never on read paths
  (section 2).
- **R3 (L/M)** unregistered agent and system identities were recorded, actor and line name were
  unbounded, coalescing was keyed on a caller-chosen line name, windows were never evicted and
  pending counts were lost at shutdown: section 8.
- **R4 (L)** a non-callable `build_live` passed startup and was answered as "not JSON".
- **R5 (L)** httpx/httpcore logs held the base URL and echoed headers; the ADR's claim was wrong
  (section 7, corrected).
- **R6 (L)** a provider echoing the key put it in an artifact (section 7).
- **R7 (L)** ledger hygiene: settle by id only, double settle, unpurged recovered rows, sub-1e-8
  charges rounded away, NaN/infinite caps, silent reset on provider rename (section 2).
- **I8** lax `confirm_live` (`1`, `1.0`), lax `budget_usd` (`"1"`, `true`), duplicate JSON keys,
  one log line per refused start, no provider for failed history runs.
