# Audit trail

Every run writes an append-only record of what happened: who started it, each station, each model
call (with tokens and cost; for real models also `cost_basis`/`cost_known` when the price was
not known, `usage_reported`/`estimate_exceeded` when the usage was missing or above the worst
case, `purpose: json_repair` on a repair call, and `llm.call_failed` with `charged_usd` for a
failed call the provider may have billed, see [Real models](models.md)), each gate request and decision, every Andon event and refusal, and
how the run ended.

A `gate.decided` record carries `seen_context_sha256` when the person also had other artifacts on
screen, for example what the writing or sending steps after the gate will read, and `@initial`
for the run's initial data, and `unseen_context` for artifacts listed without their content
(too large) ([ADR 0009](adr/0009-gates-bind-what-side-effects-act-on.md), Accepted). The engine
checks those hashes against the current artifacts and the initial data before it accepts the
decision.

## How it is built

- Records are chained: each one carries the SHA-256 of the previous one, per run. Changing or
  removing a record breaks every record after it.
- A run is **sealed** by a closing record. A run that is not sealed is either live or was cut off.
- The SQLite store refuses `UPDATE`, `DELETE` and out-of-sequence inserts with database triggers.
- Optional **HMAC** per record (`audit_key`): without the key nobody can forge a consistent chain.
- Artifacts are stored as canonical JSON and referenced by content hash, so a record proves
  which exact content a person decided on.
- Refused actions are recorded too (a denied approval, a denied Andon), coalesced per time window
  with a repeat count so they cannot be used to flood the log.
- Global Andon events go to an engine-wide "control" chain. So do refused starts of a run with a
  real model (`run.start_denied`, with `reason`, `line` and `real_model: true`): only managers and
  architects may start one ([ADR 0010](adr/0010-control-room-live-lines.md), Proposed). The run
  has no chain yet, so the refusal cannot go in its own.
- What each run was charged is in its chain (`llm.call.cost_usd`, `llm.call_failed.charged_usd`).
  The per-provider spend ledger that enforces provider caps across runs and restarts is kept in
  two tables of its own (`spend_ledger`, `spend_reservations`), never in the audit table.

## Parallel steps (ADR 0016)

A line can run several stations of one run at the same time (a `parallel` group,
[ADR 0016](adr/0016-parallel-stations-in-one-run.md), Accepted). The chain stays **one total
order**, signed and verified as always; records of different branches interleave in the order
the engine wrote them, and each `llm.call` names its `station`, so attribution never depends on
position. Records written only for parallel groups (other chains keep their bytes):

| Record | Actor | Fields |
|---|---|---|
| `run.started` | person | `station_bounds` (per AI station: `per_call_usd`, `calls`), only for a line with a parallel group when the host passed the table |
| `parallel.started` | `magister` | `group`, `stations` (in line order), `max_parallel`, `shares_usd` (per member, when the run has a bounds table: the share of the run budget reserved before any branch starts), `already_finished` (a step resumed after an Andon) |
| `parallel.joined` | `magister` | `group`, `outcome` (`completed`, `failed`, `stopped`, `interrupted_before_start`), `finished`, `cancelled`, `not_started`, `failed` (the branch that failed or was refused, when one did) |
| `station.cancelled` | `agent:<id>` or `tool:<id>` | `station`, `reason` (`sibling_failed:<id>` or `andon`), `attempt`, `parallel` |
| `station.started`, `station.finished`, `station.failed`, `gate.violation`, `station.interrupted` | as usual | gain `parallel: <group>` for group members |
| `andon.pulled` (automatic) | `magister` | `step_max_usd` when the members' shares did not fit the run budget; `step_first_calls_usd` when the provider cap could not cover their first calls; `share_left_usd` and `station` when a branch's call did not fit its member's share. Sequential lines get no new field |
| `andon.pulled` (any line) | person or `magister` | The Andon is idempotent: an automatic pull on a run already stopped writes nothing (two branches hitting a limit at once give one record). A manual or global pull is always recorded, one record per pull, also during an overrun the engine already stopped; the run keeps the first reason, and restore reads the first `andon.pulled` since the last `andon.released` |

A view reads the stations between `parallel.started` and `parallel.joined` as lanes: each from its
`station.started` to its `station.finished` (or `station.cancelled`), with `llm.call` ticks by
station. Overlapping intervals show the work was parallel (`magister demo dd` prints them).

## Run inputs (ADR 0026)

A run of a line with a `run_inputs:` block can carry files supplied by the person who starts it
([ADR 0026](adr/0026-run-inputs-and-document-triage.md), Accepted;
[how it works](run-inputs.md)). The files themselves are never in the chain. Written only when
the run has inputs, so every other chain keeps its bytes:

| Record | Actor | Fields |
|---|---|---|
| `run.started` | person | `inputs`: one entry per file with `name` (cleaned), `size` (raw bytes), `media_type`, `format`, `raw_sha256` (over the uploaded bytes), `text_sha256` (over the extracted text), `extractor`, `extractor_version` (with the parser library's version for xlsx, docx and pdf), `supplied_by`; and, each only when present, `pages` (pdf), `sheets` and `cells` (xlsx), `flags` (for example `hidden_sheets`, `hidden_text`, `invisible_characters`, `formulas_without_cached_value`) |

The extracted text reaches the run through its initial data, under `run_inputs` (bound by
`initial_sha256`), and the line's intake station releases it as an artifact. The raw bytes are
kept in the run's workspace (`inputs/<raw_sha256>`). A gate that shows the document records it in
`seen_context_sha256` when the page showed it in full, or in `unseen_context` when it did not;
the Control Room refuses a decision that says neither. Restore checks the saved inputs against
`run.started.inputs` and never extracts again.

## Orchestrations (ADR 0025)

A master station plans rounds and dispatches tasks to worker agents
([Orchestrated lines](orchestration.md)). Every message between them is an artifact of the run
(station id `<master>:orch`) and has a `message.sent` record. Records written only for
orchestrated lines (other chains keep their bytes):

| Record | Actor | Fields |
|---|---|---|
| `run.started` | person | `station_bounds` gains one entry per AI worker kind, `<master>.<kind>`; `model_routing` the kinds that name a model |
| `message.sent` | the sender (`tool:<master>`, `agent:<master>/<kind>/<task>`, or `magister` for a failure reported on a worker's behalf) | `message` (artifact id), `kind` (`plan`, `task`, `reply`, `result`, `question`, `verdict`, `bundle`; a plan edited at its gate is a `plan` from the person who edited it), `from`, `to`, `round`, `task`, `content_sha256`, `derived_from` (built by the engine: everything the sending call was shown) |
| `orchestration.round_started` | `magister` | `station`, `round`, `tasks` |
| `orchestration.round_ended` | `magister` | `station`, `round`, `outcome`, `finished`, `failed`, `questions`, `verdict_missing` (the supervisor failed) |
| `orchestration.verdict_missing` | `magister` | `station`, `round`, `reason` (`budget`: a model budget cap refused the supervisor's call; `error`: it failed otherwise), `error_type`. The wave's results go on without a verdict |
| `orchestration.refused` | `magister` | `station`, `round`, `code` (`bundle_not_consumable` when the bundle references an artifact that is not approved or released, `too_many_workers`, `too_many_tasks`, `kind_cap`, `unknown_kind`, `supervisor_dispatched`, `task_too_large`, `attachments_too_large`, `unreadable_attachment`, `invalid_reply`, `new_kind_after_first_round`, `rounds_exhausted`, `inputs_too_large`, `invalid_plan`, `invalid_task`), `reason`. The run then ends, failed |
| `parallel.started`, `parallel.joined` | `magister` | for a wave: `group` `<master>:r<round>`, `tasks` instead of `stations`; `failed_reported` (tasks whose failure went to the master) |
| `station.started`, `station.finished`, `station.failed`, `station.cancelled`, `station.interrupted`, `llm.call`, `llm.call_failed` | the worker's principal | `station` is the master; `worker: {kind, task, round}` names the worker (the supervisor's task is `r<round>`) |
| `gate.requested` | `magister` | a plan gate (`<master>:plan:<round>:<attempt>`) or results gate (`<master>:results:<round>`) adds `round`; an end gate adds `closure`, the orchestration messages in the bundle's `derived_from` closure (also in `artifacts` and `content_sha256`) |
| `gate.decided` | person | at an end gate with a closure: `unopened`, the artifacts the person did not open (all of them when the page did not say) |

The closure's artifacts go from `released` (or `approved` at a plan gate) to `approved` or
`rejected` with the end gate's decision. A view of the run reads `message.sent` as the message
graph: every arrow goes through the master.

## Automatic evaluation before a gate (ADR 0027)

A station with an `evaluate:` block is checked by a deterministic handler before its gate, and
run again with the check's notes when it fails
([ADR 0027](adr/0027-automatic-evaluator-before-the-gate.md), Accepted; phase 1). Records written
only for evaluated stations (other chains keep their bytes); the three new ones gain
`parallel: <group>` for a group member:

| Record | Actor | Fields |
|---|---|---|
| `evaluation.recorded` | `system:<station>:check` | `station`, `auto_attempt`, `evaluator` (`check`), `outcome` (`pass`, `fail`, `error`), `evaluated` (the attempt's artifact ids), `artifact` (the `verdict`, station `<station>:eval`), `content_sha256`, `failing` (problem codes), `error_type` on an error, `items` when the block names them |
| `artifact.returned` | `magister` | `station`, `auto_attempt`, `artifacts` (now `returned`), `evaluation`, `next_attempt` |
| `evaluation.ended` | `magister` | `station`, `attempts`, `reason` (`passed`, `exhausted`, `no_improvement`, `evaluator_error`, `too_large_to_retry`), `artifacts` (the attempt that goes to the gate), `items_removed` when the block names items and the last attempt has fewer than the first |
| `station.started`, `station.finished` | as usual | gain `auto_attempt` on an automatic retry |
| `gate.requested` | `magister` | gains `evaluation` (per evaluated station: every attempt, its verdict and outcome, how the loop ended, `items_removed`; also after an edit, where the attempt the edit replaced is shown and bound like a returned one) and `evaluation_sha256` (the hashes of the verdicts and of the returned attempts) |
| `gate.decided` | person | gains `seen_evaluation_sha256` (the hashes the person's screen showed; the engine refuses a decision whose hashes differ) and `unopened` (returned attempts and verdicts listed but not opened; all of them when the page did not say; absent when everything was opened, or empty at an end gate with a closure; at an end gate that is also evaluated, one list with the closure's) |

An artifact with status `returned` was sent back by the evaluator: it stays in the chain and on
the gate page, and no station can read it. The verdict is advisory and never consumable.

## Records of a line that saves a result

([ADR 0031](adr/0031-connector-contract.md)). Written only for a line with a `builtin.save`
station; other chains keep their bytes. No path is recorded.

| Record | Actor | Fields |
|---|---|---|
| `run.started` | person | gains `connectors`: `name`, `kind`, `target_mac` (an HMAC of the destination with the audit key: it shows that the destination did not change) |
| `gate.requested` | `magister` | gains `writes`: per file `station`, `connector`, `target_mac`, `name`, `format`, `renderer`, `content_sha256`, `bytes` and `write_sha256` (the hash of all of these); or `station`, `connector` and the `code` that says why it cannot be prepared |
| `gate.decided` | person | on an approval, gains `seen_writes_sha256` (station to `write_sha256`) |
| `connector.intent` | `tool:<station>` | written before the adapter is called: `station`, `connector`, `attempt`, `name`, `content_sha256`, `bytes`, `write_sha256`, `key`, `gate_request`, `identity` |
| `connector.called` | `tool:<station>` | `station`, `connector`, `attempt`, `key`, `outcome` (`created`, `already_present`, `not_written`, `unknown`), `code`, `elapsed_ms`. Without a `connector.intent` of the same attempt, and with `key` null, the engine itself refused the write and called no adapter |
| `connector.unresolved` | `magister` | the run ended and nobody knows whether the file was written: `station`, `connector`, `key`, `name`, `content_sha256` |

To check a saved file: compute its SHA-256, find it in the `content_sha256` of a
`connector.intent`, and verify that chain.

## Provenance: simulated model and people

Each record carries a flag `simulated`. Since [ADR 0008](adr/0008-run-provenance-model-and-people.md)
(Accepted) it means a **full rehearsal**: the model *and* the people were simulated, so no real
money was spent and no real person decided. Whenever it is false, `run.started` also says which
was simulated:

| Run | `simulated` | `run.started` adds |
|---|---|---|
| `magister demo data` (any persona, `--chaos`) | `true` | nothing (byte-identical to older chains) |
| `magister demo data --live` | `false` | `model_simulated: false, people_simulated: true` |
| Control Room | `false` | `model_simulated: true, people_simulated: false` |
| Control Room, opted-in live line (ADR 0010) | `false` | `model_simulated: false, people_simulated: false` |
| Python API with a real model and real people | `false` | `model_simulated: false, people_simulated: false` |

The model fact follows the adapter (`simulated = True` on the simulator); the people fact is
declared by whoever starts the run (`Engine(..., people_simulated=...)`; the older keyword
`simulated=` still works and means the same). `magister audit verify` prints the provenance of
each run, and `magister.audit.run_provenance(records)` reads it in Python.

**Older chains** need no migration and verify as before: nothing in the record format, hashing
or signing changed. Chains written before ADR 0008 have no provenance fields, and the Control Room
and `--live` flagged them `simulated: true`. `run_provenance` then reports the model as live if
any `llm.call` names a provider other than `simulated`, and marks the result `(flag only)`
(also printed for full rehearsals, which by design add no fields). A chain that contradicts
itself (flags that differ between records or are not booleans, fields that disagree with the
flag, a "simulated" model with calls to a real provider) is reported as `inconsistent
provenance, treat as real` and is never a rehearsal; a row that cannot be read at all makes
`magister audit verify` print `FAIL` for that run and go on with the others. It
cannot tell real people from personas in those chains: treat Control Room runs from before ADR
0008 as decided by real people. Real spend is always in `llm.call.cost_usd` and
`llm.call_failed.charged_usd`, whatever the flag says.

## Verify it

```bash
magister audit verify --db audit.db                       # every run
magister audit verify --db audit.db --run <id>            # one run
magister audit verify --db audit.db --key-file key.txt    # also check HMAC signatures
magister audit verify --db audit.db --run <id> --expect-head <hash> --require-sealed
magister audit verify --db audit.db --anchors anchors --public-key audit-signing.pub  # ADR 0022
```

Each `OK` line ends with the run's provenance, for example `rehearsal (simulated model and
people) (flag only)` for a demo run or `model simulated, people real` for a Control Room run.

`audit verify`, `audit anchor`, `magister costs` and `magister vitals` open the database **read-only**: they never create
or change it. A path that is not an audit database gives one line on stderr and exit status 1,
which says nothing about the chains; 2 means that a chain does not verify.

### A database that cannot be read

Three states stop a read-only command. It changes nothing and says which one it is:

| Message | Meaning | What to do |
|---|---|---|
| `is locked` | another process was writing for more than 5 seconds | run the command again |
| `was left by an interrupted write` | a process died while writing; SQLite must first undo the unfinished write, from the `-journal` file next to the database | repair a copy, as below. Starting Magister on the database does the same to the original |
| `is in WAL mode` | another tool changed the journal mode (Magister never does); reading would create or change the `-wal` and `-shm` files | convert a copy, as below, with those files if they are there |

Stop whatever writes the database, copy it **with every file whose name starts with its name**
(`audit.db-journal`, `audit.db-wal`, `audit.db-shm`) to an empty folder, keeping the names, and open
the copy once:

```bash
python -c "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); print(c.execute('PRAGMA journal_mode=DELETE').fetchone(), c.execute('SELECT count(*) FROM audit').fetchone())" copy/audit.db
magister audit verify --db copy/audit.db
```

Without its `-journal` the copy can be damaged, or lack records with its `-wal` missing. Records whose
write had finished are kept; the original stays as evidence.

From Python: `magister.verify_records(records, key, expect_head, require_sealed)`.
The Control Room runs the same check server-side and shows the result on each run.

## Fields `magister vitals` reads

[`magister vitals`](vitals.md) (ADR 0032) verifies each chain first, then reads only these, besides
each record's type, time and `simulated` flag:

| Record | Fields |
|---|---|
| `run.started` | `line`, `line_version`, `line_sha256`, `model_simulated`, `people_simulated`, `demo`, `control` |
| `run.completed`, `run.ended` | `status` |
| `station.*`, `gate.violation`, `orchestration.refused` | `station` |
| `gate.requested` | `gate`, `request`, `writes` |
| `gate.decided` | `gate`, `request`, `decision`, `simulated_person`; the `actor` only to count how many people decide, never printed |
| `andon.pulled`, `andon.released` | `scope`, `automatic`, and `reason` only when it is an engine code |
| `llm.call`, `llm.call_failed` | `provider`, to tell a live model from a simulated one |
| `connector.*` | `outcome` and the facts of the last write, of which only the state is printed |
| `line.tampered`, `run.halted` | none |

## What it cannot prove alone

Someone with full write access to the database and no key can rebuild a consistent chain, and
truncating the end of a chain is invisible unless you stored the head somewhere else. For
evidence that must stand up later, publish signed checkpoints of the run heads to storage the
writer cannot rewrite: see [Signed checkpoints and external anchors](audit-anchoring.md)
([ADR 0022](adr/0022-signed-checkpoints-and-external-anchors.md), Accepted; nothing is anchored by default in the beta). Records after the
last checkpoint stay unanchored.

Next: [Observability](observability.md) · [Threat model](security/threat-model.md)
