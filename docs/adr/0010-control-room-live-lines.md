# ADR 0010 — The Control Room hosts live lines: who may spend, a persistent ledger, explicit opt-in

- Status: **Proposed** (2026-12-04), awaiting a second-model review (it changes who can spend,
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
  run. So the rule holds for every host, the Python API included: a script that starts a
  real-model run must do it as a manager or architect. (Stricter than "from the Control Room";
  chosen because the engine has no notion of which host calls it, and fail-closed is the rule.
  Existing callers, `magister demo data --live` included, already start as architect or manager.)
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
- **Recovery** (when a store is opened): every `open` reservation not owned by this store
  instance is marked `recovered` and its amount is **added to spent** (the provider may have
  billed the attempt that was in flight when the process died). Settling a recovered reservation
  later (its process was alive after all, for example a second process on the same file) only
  adds what exceeds the amount already charged; releasing it refunds nothing. The ledger can
  therefore over-count (fail closed) but never under-count what Magister charged.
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
- `LineSpec` gains an optional `build_live(workspace, adapter) -> RunBundle`. A spec with
  `simulated=False` and a `build_live` is a **live variant**. `app_from_config` **drops every
  live variant not named in `live_lines`** (logged), so installing a pack never exposes a paid
  line by itself. `live_lines` naming a line that is not installed, not allowed by `lines`, or
  has no `build_live`, a provider that is not configured, a missing or invalid key, or a line
  with neither a run budget nor a provider cap: the server **does not start** (`ConfigError`).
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
value or a base URL in the API, the page, the audit chain, the ledger tables or the logs. Tests
read the whole database file, every API response of a live run and the captured logs, and look
for the key.

## What this does not solve
- Run state is still in memory (ADR 0006): a restart loses live runs. Their spend is kept: what
  was charged is in the ledger and in the chain, and attempts in flight are charged their worst
  case on recovery.
- Stations still run in the request thread: a slow provider makes the start or decision request
  slow (bounded by the provider's `timeout_s`/`deadline_s`).
- One server process per database is still the supported deployment. The ledger is safe with
  several processes on one file (transactions), the rest of the server is not.
- The cap covers what Magister can bound and what providers report (ADR 0007): set the
  provider's own spend limit too.
- The ledger has no time window and no reset command; it is cumulative per provider name.
- Read permissions are unchanged except `/models`: everyone authenticated can read live runs.

## Tests that must exist
1. Engine: manager and architect can start a real-model run; validator, role-less human, agent,
   system cannot; each refusal is one `run.start_denied` in the control chain, coalesced; a
   simulated run is still startable by a validator and no control chain is created.
2. Ledger: atomic reservations (threads), persistence across reopen, crash recovery charges
   the worst case, a late settle of a recovered reservation adds only the overrun, release of a
   recovered reservation refunds nothing, the tables are separate from `audit`.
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
