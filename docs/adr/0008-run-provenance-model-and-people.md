# ADR 0008 — Run provenance: simulated model and simulated people, recorded separately

- Status: **Accepted** (2026-12-04) by the Architect, who approved it on 2026-12-04 after
  the second-model review below (Proposed 2026-12-04).
- Date: 2026-12-04
- Depends on: ADR 0002 (audit), ADR 0003 (simulator), ADR 0006 (Control Room), ADR 0007 (live
  adapters)
- Amends: ADR 0003 decision 1 (meaning of `simulated`), ADR 0006 engine change 1, ADR 0007
  section 7
- Origin: [evaluation of 2026-12-04](EVALUATION-2026-12-04.md), cross-cutting item 1 and
  ADR 0007 (d) 1

## Context
Every audit record carries one boolean, `simulated`. ADR 0003 introduced it "so simulated and
real runs are never confused". It is now set in three situations that mean different things:

| Run | Model | People at the gates | Record flag before this ADR |
|---|---|---|---|
| `magister demo data` | simulated | simulated (personas) | `true` |
| `magister demo data --live` | **real, billed** | simulated (personas) | `true` |
| Control Room `retail_sales` | simulated | **real people** | `true` |
| Python API default | whatever the caller passes | whatever the caller passes | `false` |

A reader who filters out `simulated` runs therefore hides runs that spent real money and runs
where real people made real decisions. That is the opposite of what the flag promised.

## Decision

### 1. Two facts per run, fixed when the run starts
- **`model_simulated`**: true when the run's model adapter declares `simulated = True` (the
  simulator and its chaos wrappers), or when the run has no adapter at all (then no model call
  can be made). The engine **derives** it from the adapter; the caller cannot set it. Live
  adapters never declare it.
- **`people_simulated`**: true when the people who decide at gates and act on the Andon are
  scripted personas. The engine cannot tell a person from a script that calls the same API,
  so the **caller declares** it: `Engine(..., people_simulated=...)` or
  `Engine.start(..., people_simulated=...)`. The old keyword `simulated=` is kept as an alias
  for `people_simulated` (that is what its existing callers meant). The Control Room always
  passes `people_simulated=False`.

### 2. The record flag keeps its place and narrows its meaning
`AuditRecord.simulated` is unchanged as a field. From this ADR on it is
`model_simulated and people_simulated`: **true only for a full rehearsal**, where neither real
spend nor a real human decision can occur. A filter that drops `simulated` records can no
longer drop real spend or real decisions. Consequences:
- `demo data`: `true` (unchanged).
- `demo data --live`: `false` (was `true`).
- Control Room runs: `false` (were `true`).
- The engine's control chain (global Andon) has no model: its flag is `people_simulated`.

### 3. Backward-compatible record format
- When the flag is `false`, `run.started` carries both facts as data fields:
  `"model_simulated": <bool>, "people_simulated": <bool>`. They are written **only** then.
- When the flag is `true` (full rehearsal) nothing is added, so the chains of
  `magister demo data` (every persona, with and without `--chaos`) stay **byte-identical** to
  those written before this ADR. A golden test pins their heads.
- No schema change, no new record type, no change to `AuditRecord`, hashing, HMAC or sealing:
  the new fields live inside `data`, which the hash already covers. `magister audit verify`
  needs no change and verifies old databases as before.

### 4. Reading provenance, old and new chains
`magister.audit.run_provenance(records)` returns `model_simulated`, `people_simulated` and
`declared`:
- with the two fields in `run.started`: those values, `declared = true`;
- without them (a full rehearsal, or any chain written before this ADR): both equal the record
  flag, `declared = false`; **except** that the model is reported as real when any `llm.call`
  names a provider other than `simulated` (this catches `demo data --live` chains written
  before this ADR). The rule only ever moves a run towards "real", never towards "simulated".
- Not recoverable: a chain written before this ADR by the Control Room says `simulated: true`
  although real people decided. Nothing in it distinguishes those people from personas other
  than the principal ids. Anyone who used the Control Room before this ADR must treat its runs
  as decided by real people (see "Migration").

### 5. Truthful labels everywhere the flag is shown
- API (`RunSummary`, `RunDetail`, `GateQueueItem`, `LineOut`): new `model_simulated` and
  `people_simulated`; `simulated` keeps its name with the narrowed meaning (both). History runs
  are read with `run_provenance`, live runs from the engine.
- Control Room page: chips "simulated model" / "live model" and "simulated people"; the plain
  "simulated" chip only for full rehearsals.
- HTML report of the data pack: states model and people separately (a `--live` report no
  longer says "no real model").
- `magister audit verify`: each line ends with the run's provenance (`rehearsal`, or
  `model ... people ...`), marked `(flag only)` when not declared and prefixed with
  `inconsistent provenance, treat as real` when the chain contradicts itself.

### 6. Hosts stay simulated-only
*Amended 2026-12-04:* superseded for lines the server config explicitly opts in, by
[ADR 0010](0010-control-room-live-lines.md) (who may start a paid run was answered by the
Architect). Lines not opted in are still refused as described here.

The Control Room refuses to start a run whose adapter does not declare `simulated = True`
(ADR 0007 section 8 said so; now the code enforces it) until ADR 0006 open question 1 (who may
start a paid run) is answered. `LineSpec.simulated` only describes the line's model for the lines
page (`LineOut.model_simulated`); the run's own provenance always comes from its adapter.

## Migration
- Databases: nothing to do. Old chains verify unchanged and keep their bytes.
- Readers and reports: use `run_provenance`, or `run.started.data.model_simulated` /
  `people_simulated` when present. Never treat `simulated: true` alone as "no real spend":
  spend is always in `llm.call.cost_usd` / `llm.call_failed.charged_usd`, whatever the flag.
- Chains from the Control Room written before this ADR: assume real people.
- Python callers: `simulated=` still works and means `people_simulated=`. Prefer the new name.
  Code that passed `simulated=True` with a live adapter now gets `simulated: false` records with
  `model_simulated: false`, which is the truth.

## What this does not solve
- `people_simulated` is declared by the caller and `simulated = True` by the adapter; both are
  trusted code, like handlers. A host that lies is not detected.
- A handler that calls a model directly (not through the engine's client) is invisible to the
  engine, as today.

## Review (2026-12-04)
A second model probed this ADR. It confirmed that no tested path records a real run as a
rehearsal, that pre-ADR chains verify and that the demo chains keep their bytes. It found, and
the branch fixes with regression tests (`tests/test_review_adr_0008_0009.py`,
`tests/server/test_review_adr_0008_0009.py`):
- **M** the Control Room showed a pre-ADR chain as a plain rehearsal: undeclared history is now
  never shown as one (chip "flag only: written before ADR 0008, people may be real"; people
  assumed real in the API).
- **M** the provider heuristic ignored `llm.call_failed`, and a real adapter could call itself
  `simulated`: failed calls count, the name is reserved in the models config and refused at
  start, and an answer whose provider contradicts the adapter's declaration is charged,
  recorded as a failed call and refused (both directions).
- **M** `magister audit verify` crashed on a forged row, and `run_provenance` trusted the first
  record only: it now never raises on odd data, requires the flag of every record to be the same
  boolean and to agree with the fields, and reports anything else as "inconsistent, treat as
  real" (never a rehearsal); the CLI prints `FAIL` for an unreadable run and goes on.
- **L** `people_simulated`/`simulated` must be booleans and may not disagree (`TypeError`,
  `ValueError`).
- **L** a run started with a simulated model refuses a real adapter swapped in later (or an
  adapter that stops declaring `simulated`); the Control Room checks the adapter the run would
  really use and explains a `LineSpec.simulated` mismatch (warning at registration, refusal at
  start).
- Residual: a chain written **before** this ADR by an adapter that named itself `simulated` still
  reads as a rehearsal; nothing in it says otherwise.

## Tests that must exist
1. Golden heads of the five demo combinations (`careful`, `hasty`, `absent`, `careful --chaos`,
   `hasty --chaos`) equal the heads written before this ADR.
2. Each combination of model and people yields the documented flag and fields.
3. The model fact follows the adapter, not the keyword (a live adapter with `simulated=True`
   gives `model_simulated: false`).
4. Old chains (built without the fields, including a pre-ADR `--live`-style and Control Room
   style chain) verify, and `run_provenance` reads them as described.
5. Server: live runs and history expose both fields; the Control Room refuses a live adapter.
6. Data pack: `--live` chains (fake server) record `model_simulated: false`,
   `people_simulated: true`; the report says so.
