# ADR 0013 — Run state, pending gates and the Andon survive a restart

- Status: **Accepted** (2026-12-17) by the Architect, after a second-model review (see
  "Review and decisions of 2026-12-17", decision 10). Proposed the same day.
- Date: 2026-12-17
- Depends on: ADR 0002 (engine, gates, Andon, audit), ADR 0006 (Control Room), ADR 0008
  (provenance), ADR 0009 (what gates bind), ADR 0010 (live lines)
- Amends: ADR 0006 "What is persisted" (for servers that opt in)
- Origin: ROADMAP Phase 3 ("persist run state"), threat model item 4

## Context
The Control Room hosts every run in one engine in one process. The audit chain of every run is
persistent (`SqliteAuditStore`, HMAC per record), but the run itself is not: status, cursor,
artifacts with their payloads, the pending gate request, the per-run Andon, the budget and the
global Andon live in memory (`Engine._runs`, `Run`, `Engine._global_andon`). A restart, a crash
or a deploy therefore loses every live run. Their chains stay and are shown as "interrupted";
a validator who was about to approve has nothing left to approve, and a **pulled global Andon is
silently released** by the restart, which is the opposite of what a stop cord must do.

The audit chain alone cannot rebuild a run: by design (ADR 0002, privacy) it holds hashes and
ids, never payloads. So the payloads and the mutable state have to be stored somewhere, and a
restored run has to prove that it is the run its chain describes.

## Decision

### 1. A run-state store behind a Protocol, SQLite by default
`magister.state.RunStateStore` is a small interface: `put(run_id, blob)`, `remove(run_id)`,
`items()`, and two engine-level values `get_value(name)` / `set_value(name, value)`.
Implementations: `MemoryRunStateStore` (tests) and `SqliteRunStateStore(path)`, which uses two
tables in the same database file as the audit (`run_state`, `engine_state`), never touched by the
audit store and with no link to the audit tables. A Postgres store can follow behind the same
Protocol (ADR 0002 "storage behind an interface"); this ADR does not add one.

`Engine(..., state_store=...)` is optional. Without it nothing changes: no state is written and
no record is added, so every existing chain, the demo chains whose heads ADR 0008 pins included,
keeps its exact bytes.

### 2. What is stored and what is rebuilt from the chain
| Fact | Source after a restart |
|---|---|
| Line definition, initial data, artifacts with payloads and statuses, cursor, attempts, executions, feedback notes, gate sequence, budget and cost, per-run Andon, status, pending gate request, provenance, host data (line key, workspace) | **stored** (one JSON document per live run, replaced at each save) |
| The station that was executing, if any | **stored** as a marker written *before* the station's first record |
| Global Andon | **rebuilt from the engine's control chains** (the last global `andon.pulled`/`andon.released` by time); the store only remembers which chain is the current one |
| Cost of a run that is ended at restore | **rebuilt from the chain** (`llm.call.cost_usd` + `llm.call_failed.charged_usd`) |
| Calls already answered by a simulated model | **rebuilt from the chain** (`llm.call` per station), so a stateful simulator continues where it was |
| Handlers and model adapter | **re-bound by the host** (`LineSpec.resume(workspace, adapter)`); never stored |

A document is stored only for runs that have not ended; it is removed when the run's closing
record is written. Ended runs are history, read from their chains as before.

### 3. A restored run proves it is the same run
Each stored document carries the chain position it reflects (`seq`, `head`) and, when the engine
has an audit key (the Control Room always does), an **HMAC** over the document with that key and
a domain-separation prefix, so it cannot be swapped with an audit MAC or edited. **Restoring
needs the key** (decision 10): an engine without one refuses to restore. At restore, for
every stored run, the engine requires all of the following, or the run is **ended, failed, with
the reason recorded in its chain** (fail closed):
1. the document's MAC verifies with the key;
2. the chain verifies with the key and is not sealed (a sealed chain means the run ended: the
   document is just removed);
3. `run.started` matches the document: the line fingerprint (recomputed from the stored
   definition), `initial_sha256`, the starter and the provenance;
4. the stored head is **in** the chain at the stored position. Records after it are allowed only
   if they are refusals (`gate.decision_denied`, `andon.denied`), which change no state, or if a
   station was executing (point 4 below);
5. every stored artifact is intact and its content hash is the one the chain recorded for it
   (`artifact.proposed`/`released`/`edited`); a pending gate request is the chain's last
   `gate.requested`; the run's own Andon and budget are those the chain's last run-scope
   `andon.pulled`/`andon.released` (or `run.started`) record, and the saved cost is not lower
   than the chain's `llm.call` and `llm.call_failed` charges (decision 10);
6. the host can re-bind the line (the line is still hosted, the workspace still exists under the
   server's workspace folder, a live run's provider and model are still configured) and the
   re-bound adapter is simulated exactly when the run's model was (ADR 0008).

A run that passes gets a new record, **`run.restored`**, with the head it was restored from, so
the chain itself says where the process changed.

### 4. A station that was executing at the crash is never re-run
The marker is saved before `station.started` is written. At restore:
- **marker set and `station.started` (or anything else) written after the saved head**: the
  station ran, at least partly. Whatever its side effect, the engine writes
  **`station.interrupted`** (station, kind, side effect, attempt) and closes the run with
  `run.ended`, status `failed`, reason "station '...' was executing when the engine stopped; it
  is not re-run". The station is never executed again by the engine. Read-only stations are
  treated the same way in this version (see Alternatives): an agent's model call may have been
  billed, and a person can start a new run.
- **marker set and nothing written after the saved head**: the station never started (the crash
  came between the save and its first record); the run is restored as between stations.

### 5. What a restored run does next
- **Waiting at a gate**: it waits at the same gate request, with the same content hashes. People
  decide it as if nothing happened; `seen_sha256` and `seen_context_sha256` still bind.
- **Stopped by an Andon**: it stays stopped with the same Andon; releasing it needs a human, as
  before (a budget stop still needs extra budget).
- **Between stations** (it was running): it is **not** resumed automatically. The engine pulls an
  automatic run Andon, reason `restarted`, so a manager decides when it goes on (ADR 0002:
  "resuming requires an explicit human action"). Executing stations at boot, with nobody watching,
  would also be the wrong default for a service that is just coming up.

### 6. The Andon across restarts
A pulled Andon stays pulled. The per-run Andon is in the stored document (checked against the
run's chain). The global Andon is rebuilt from **every** control chain in the audit store: the
last global pull or release, by time, decides; the current chain (recorded in `engine_state`) is
reopened and continued. The engine starts with the **global Andon pulled** (reason
`control_chain_unverifiable`), recorded in a new control chain, when any control chain does not
verify, when the record of the current chain is **missing** while control chains exist, or when
it names a chain that is missing or not the latest: an unreadable or tampered stop cord is
treated as pulled, never as released. (A database used without `persist_runs` before has control
chains but no record: its first persistent start comes up with the Andon pulled, once.) Because the global pull and release write
their control record before they change state (ADR 0006), the chain is never behind the flag.

### 7. Opt-in in the Control Room
`persist_runs: true` in the server config. It needs an explicit `workspace_dir` (a temporary
folder is new in each process, so runs could not find their files): otherwise the server does
not start. The state lives in the audit database (`--db`). Without `persist_runs` the behaviour
is exactly as before. The default stays off for this beta because a restored run executes pack
code against files left on disk by an earlier process, and packs have to opt in to that
(`LineSpec.resume`); the data pack's `retail_sales` and `retail_sales_live` do.

Lines without `resume` cannot be restored: their live runs are ended at restart with that reason.

`persist_runs: bool` is the beta form of this switch. When a second store exists (Postgres), it
becomes an alias for a `run_state:` section (backend, path or DSN): `persist_runs: true` will
keep meaning "SQLite in the audit database". No code for that now.

### 8. Records
Two new record types, written only by an engine with a state store: `run.restored` (data:
`from_seq`, `from_head`, `status`) and `station.interrupted`. The control chain gets
`engine.restored` (counts of restored and ended runs, whether the global Andon is pulled). No
existing record changes; `verify_records`, hashing, HMAC and sealing are unchanged. Old chains,
including `tests/data/pre_adr0008_chains.jsonl`, verify as before.

### 9. Format and schema versions (amended 2026-12-17, production-readiness review)
An upgrade must not end every live run. Two versions, both checked at start:
- **Document format** (`STATE_FORMAT`, today 1, written in every document). **Every bump ships a
  migration from the previous format** (`STATE_MIGRATIONS[n-1]`, with a test that restores a
  run saved in format n-1). At restore the document's MAC is checked first, on the bytes as
  saved, then migrations are applied one version at a time; the run is then saved again in the
  current format. A format with no migration path, or newer than the running Magister (a
  downgrade), is refused and the run ended with that reason: a document is never guessed at.
- **Table schema** (`SCHEMA_VERSION`, today 1) in its own table `run_state_schema`, written when
  the tables are created. Tables of a newer schema stop the server at start (`ConfigError`,
  "upgrade Magister") instead of being read or written; an older schema is migrated in place
  when the store opens, like the documents.
Supported upgrade path: from the previous release (N-1). Skipping a release works when every
step in between is present, which this rule guarantees as long as no migration is removed.

### 10. Review and decisions of 2026-12-17
A second model (Sonnet) reviewed the branch. The Architect decided on 2026-12-17:
1. **Critical, fixed**: deleting the `control_chain` row from `engine_state` released a pulled
   global Andon. Now the missing or inconsistent record pulls it (decision 6). Tested.
2. **Restore only with an audit key.** Without a key the saved document is not authenticated
   and its cost and Andon were not compared with the chain; `Engine.restore` now refuses with a
   clear message. With a key, the cost, budget and run Andon are also cross-checked with the
   chain (decision 3, point 5), so a correctly signed but wrong document (a bug, or someone
   holding the key) cannot restore zero spend or a released Andon. Tested.
3. **`persist_runs` stays off by default** in the beta (decision 7).
4. **The crash-in-save window is accepted**: a run whose chain moved past its last save is ended
   as failed at restore, never retried automatically; a person starts it again (Risks).
5. ADR status: Accepted.

## Alternatives considered
- **Rebuild everything from the chain (event sourcing)**: replay records to recompute status and
  cursor. Rejected for now: the chain has no payloads (privacy, ADR 0002), so payloads must be
  stored anyway, and a replay must reproduce every engine rule exactly. The cross-checks in
  decision 3 give the property that matters (the state cannot claim something the chain does
  not) with much less code. The chain stays the authority.
- **Store state in the audit chain**: would put payloads in an append-only, hashed store that
  must be able to forget them (GDPR erasure) and would change record formats.
- **Re-run interrupted read-only stations**: tempting (no side effect on the world), but an
  interrupted agent call may have been billed, and a re-run makes the chain carry two attempts
  for one execution. Fail closed first; can be relaxed later by an ADR.
- **Resume running runs automatically at boot**: rejected (decision 5).
- **Save after every record, in the same transaction as the record**: would remove the window
  between a record and the save, but couples the audit store to the state store and every
  backend to SQLite transactions. Rejected; the window fails closed (risks).
- **On by default**: rejected for this beta (decision 7).

## Risks and what is not persisted
- **Window between a record and the next save**: if the process dies after a state-changing
  record and before the save (for example after `gate.requested` or `gate.decided`, or after a
  per-run Andon pull), the chain is ahead of the state and the run is ended as failed at restore.
  Nothing is lost silently; a person may have to start the run again. **Accepted by the
  Architect (2026-12-17)**: no automatic retry.
- **A crash before the first save** (between `run.started` and the first station marker) leaves
  no document: the run shows as interrupted history, as today.
- **Someone with write access to the database and the key** can forge state, as they can forge
  the chain (threat model item 3); the cross-checks still refuse a document that disagrees with
  the chain. Without a key nothing is restored (decision 10).
- **Workspace files are not covered**: files a tool wrote before the crash are what the next
  station reads after restore. A pack that binds file hashes (the data pack's `catalogue` checks
  the staged file hash) still catches a change; others do not.
- **Not persisted**: browser sessions (people log in again), rate-limit counters, refusal counts
  not yet written (coalesced `repeats_not_recorded` of the last window), the per-process history
  cache, and live runs started before this ADR or with `persist_runs` off.
- **One process per database** (as ADR 0006): two servers restoring the same state would both run
  the same runs. Not detected in this version.
- **Payloads at rest**: the stored documents contain artifact payloads and initial data of live
  runs in the database file, until the run ends. Protect the file like the audit database.

## Tests that must exist
1. A run waiting at a gate survives a restart (new engine, same database), is decided and
   completes; its chain verifies with the key and contains `run.restored`.
2. A pulled global Andon is still pulled after a restart and blocks restored runs; it is released
   by a manager afterwards; a control chain that does not verify starts pulled.
3. A run interrupted while a `write` station executed ends failed with `station.interrupted`,
   and the station is not executed again.
4. A run interrupted between stations is restored stopped by an automatic Andon and continues
   only after a release.
5. Tampered state (edited document, wrong MAC, rolled-back document, chain ahead with
   state-changing records, artifact payload changed) ends the run failed and is recorded.
6. Without a state store, chains are byte-identical to before (ADR 0008 golden heads).
7. Control Room: `persist_runs` needs `workspace_dir`; a restart of the app keeps a pending gate
   decidable through the API, and the global Andon pulled.
8. A run saved in the previous format is migrated and completes; a format without a migration,
   or a newer one, is refused; tables of a newer schema are refused.
9. Restore without a key is refused; signed documents with lower cost, another budget or no
   Andon are refused; a deleted or redirected control-chain record keeps the Andon pulled.
