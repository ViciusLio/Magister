# ADR 0025 — Orchestrated lines: a master agent dispatching to worker agents

- Status: **Proposed** (2026-12-18). Not implemented. No engine code until the Architect decides.
- Date: 2026-12-18
- Depends on: **ADR 0016** (Accepted 2026-12-18, with its second-model review applied: parallel
  steps, per-member budget shares, all-or-nothing reservation, one total order in the
  audit, fail fast, deterministic scheduler), ADR 0002, ADR 0005 and the evaluation's S6, ADR 0007,
  ADR 0009, ADR 0013, ADR 0019, ADR 0023, ADR 0024
- Replaces: ADR 0016's "later" for dynamic fan-out (its alternative 5 and question 7).
- Needs: a second-model review before it is accepted (gates, audit, budgets; AGENTS.md). The
  author's own review is lean (see "Review").
- Use case: [The factory that built Magister](../usecases/factory-that-built-magister.md)

## Context

Magister itself was built by several agents working at the same time: an **orchestrator**
session planned the work and dispatched it to **worker** sessions (persistence, packaging, packs,
visual views, ...), a **supervisor** agent checked them, a **second model** reviewed what touched
gates, audit or budgets, and a human **Architect** decided. The Architect wants the library to
support the same pattern for its users.

ADR 0016 gives a line static parallel groups: the line author fixes, before the run, which
stations run together. That is enough when the work is known in advance (three reviewers of a
dossier). It is not enough when the work is known only after someone has looked at the case: how
many files a change touches, so how many coders; whether a spec needs splitting; whether a
second round is needed after a review. In the build of Magister, the orchestrator decided that
each time.

What has to stay true is what makes Magister worth using: every model call bounded and recorded,
every AI output that reaches a side effect approved by a person, one tamper-evident chain per
run, and an Andon that stops everything.

## Decision (proposed)

### 1. Roles

- **Master** (the orchestrator): one station of the line, an AI `agent` **or** a deterministic
  `tool` (a planner in code). In each **round** it reads the case and the results so far, and
  returns a **plan**: a list of tasks, each naming a worker kind, instructions, and the artifacts
  it attaches. Or it returns `done` with its final output.
- **Workers**: invocations of **declared worker kinds**. A kind is like a station without a
  position: a handler, a station kind (`agent`, `inspector` or a read-only `tool`), and for AI
  kinds a model tier and `max_tokens` (ADR 0023). Workers of one round run in parallel as one
  **wave**, with the semantics of an ADR 0016 parallel step. Worker handlers (and a tool
  master's) must be registered `parallel_safe=True` (ADR 0016, rule 6). A wave larger than the
  line's `max_parallel` (ADR 0016, rule 7) runs in batches inside the same wave reservation.
- **Supervisor** (optional): an inspector kind the **engine** runs after every wave, not the
  master, so a master cannot skip it. It reads the wave's tasks and results and writes a verdict
  that the master and the humans see. It is **advisory**: it cannot approve, reject or stop
  anything (as the inspector of every pack today, ADR 0004).
- **Humans**: the Validator or Architect at the gates (section 5), the Manager with the Andon.

### 2. Line syntax (sketch)

The orchestration is one station with an `orchestrates:` block. To the rest of the line it is
one station: it reads its `inputs`, produces its final output, and a normal gate can review it.

```yaml
  - id: master
    kind: agent                   # or: tool (a deterministic planner)
    handler: sdlc.master
    inputs: [ticket]
    model: large
    orchestrates:
      max_workers: 4              # tasks in one wave (run in parallel)
      max_rounds: 4               # plan -> wave -> collect cycles
      max_tasks: 10               # tasks over the whole orchestration
      plan_gate: every_round      # every_round (default) | first_round
      results_gate: false         # a gate on each wave's results (default off)
      on_worker_failure: fail_run # fail_run (default, ADR 0016) | report_to_master
      supervisor: supervisor      # optional: the worker kind run after every wave
      workers:
        - kind: spec_writer
          station_kind: agent
          handler: sdlc.spec_worker
          model: large
          max_tasks: 2            # optional per-kind cap (tightens the worst case)
        - kind: coder
          station_kind: agent
          handler: sdlc.coder_worker
          model: large
          max_tasks: 4
        - kind: reviewer
          station_kind: agent
          handler: sdlc.reviewer_worker
          model: review           # a tier mapped to another provider
          different_model_from: [coder]
        - kind: supervisor
          station_kind: inspector
          handler: sdlc.supervisor
          model: small
```

Load-time rules (`LineDefinitionError` otherwise):

1. `max_workers`, `max_rounds`, `max_tasks` and at least one worker kind are **required**, each a
   positive integer with a fixed upper limit in the engine. There is no unbounded orchestration.
2. Worker kinds are side-effect `read` (AI kinds already are; a tool kind must declare `read`).
   Anything that writes or calls out (running tests, opening a PR) happens in normal stations
   **after** a gate, as today.
3. Kind names are unique and match the station id pattern; a per-kind `max_tasks` is at most
   the total `max_tasks`. The supervisor kind, if named, is an `inspector`.
4. `different_model_from` is checked at start against the routing table (ADR 0023): if the two
   kinds resolve to the same provider and model, the run is refused before any record. This
   writes AGENTS.md's rule "the model that wrote a change should not be the only one to review
   it" into the line.
5. The block counts in the fingerprint; it is left out when absent, so existing lines keep their
   fingerprints (as ADR 0023 and ADR 0016 do).

### 3. Communication only through the master

There is **no direct channel between workers**, and no shared scratch space. Every message is
an **artifact** of the run, with its content hash, its producer and its `derived_from`:

| Message | From | To | Derived from |
|---|---|---|---|
| `plan` | master | engine (and the plan gate) | the master's inputs and earlier results |
| `task` | master | one worker | the plan, plus the artifacts it attaches |
| `result` | worker | master | its task (and the attachments it was given) |
| `question` | worker | master | its task |
| `reply` | master | worker (as a new task) | the question and the plan |
| `verdict` | supervisor | master, humans | the wave's tasks and results |

- A worker sees **only** its task and the artifacts the task attaches. The engine builds the
  worker's inputs from those ids, and refuses an attachment the master could not itself read
  (not current, proposed under review, altered).
- A **question** does not block: it ends the worker's task with status `question`. The master
  sees it in the next round and may answer with a new task that carries the `reply`. No thread
  ever waits for another agent, and the exchange is in the chain in order.
- New audit record `message.sent` (actor: the sender): `message` (artifact id), `kind`, `from`,
  `to`, `round`, `task`, `content_sha256`, `derived_from`. Workers have distinct principals
  (`agent:master/coder/t3`: the station, the kind, the task).

**Why this keeps the ancestor and fan-out checks meaningful.** The static check
(`LineDef._check_side_effects`) cannot see edges created at run time. Here every edge is a
`derived_from` of an artifact the engine created, so the run's provenance graph is complete:
nothing reaches a worker that is not in it. At the gate that reviews the orchestration's output
(section 5), the engine walks the **whole `derived_from` closure** of that output and puts every
AI artifact in it that no gate has approved into the review (hashes bound to the decision). This
is the runtime twin of today's strict rule, per artifact and per path: the S6 fan-out bypass
(one output reaching a side effect by a path that skips review) is impossible because the walk
follows every path. A peer channel would break exactly this: a message outside the graph would
be an influence no closure can find.

### 4. Bounds, budget and the Andon

- **Worst case of the orchestration** (for ADR 0024's line worst case): master calls
  `(max_rounds + 1)` (one plan per round, one final) x asks x (1 + repairs) x the master's
  per-call bound; plus workers: for each kind, its `max_tasks` (or the total if not capped) x
  asks x (1 + repairs) x its routed per-call bound, with the total over kinds capped at
  `max_tasks` x the dearest kind's bound; plus the supervisor `max_rounds` times. All of it
  times the retries of any gate that sends a rejection back to the master (as
  `budget.runs_per_station` counts stations today). The bounds are in the line, so the worst case
  is known before the run.
- **Bounds come from the host's table** (ADR 0016, question 9): the per-station worst-case
  table given to `Engine.start` has one entry for the master and one per worker kind (per-call
  bound, calls per task), recorded in `run.started`. A live run without it is refused.
- **Per wave**, ADR 0016's per-member shares apply with **one share per task**: before a wave
  starts, the engine reserves each planned task's worst case (its kind's entry in the table) in
  `run.reserved_usd`, all or nothing; each call of a task is checked only against that task's
  remaining share and passes it as `max_cost_usd`; the share is settled in a `finally` on every
  exit, and the unused rest is released when the task ends. The master's own calls, between
  waves, are checked as a sequential station's. The provider ledger still reserves atomically
  per call. The guarantee is ADR 0016's: no call starts whose worst case does not fit; the
  overrun bound for a provider that exceeds its estimate is unchanged.
- **A plan beyond the bounds is refused, never trimmed.** More tasks than `max_workers` in a wave,
  than `max_tasks` overall or per kind, a round after `max_rounds`, or an unknown kind: record
  `orchestration.refused` with the reason, and the master's station fails (the run fails). A
  silently shortened plan would run work nobody planned.
- **Andon:** one flag stops the master and every worker at their next check (ADR 0016,
  section 3), set idempotently under the commit lock. A released Andon resumes the round where
  it stopped: workers that finished keep their results, the others (including tasks queued
  behind `max_parallel` that never started) run again.

### 5. Gates and separation of duties

- **Plan gate** (default every round): before a wave starts, the engine opens a gate on the
  master's `plan` (the tasks, their kinds, instructions and attachments). The reviewer approves,
  edits (a second person approves the edit, as today) or rejects with a note that goes back to
  the master. `first_round` gates only the first plan; later rounds then may not add worker kinds
  that the first approved plan did not use (checked by the engine).
- **Results gate** (opt-in, `results_gate: true`): after each wave, before the master reads the
  results.
- **End gate** (required): a normal gate station after the orchestrated station, reviewing it.
  Its request contains the master's final output **and** every unapproved AI artifact in its
  `derived_from` closure (section 3). The load-time rule stays: a `write`/`external` station
  reading the orchestrated station needs an earlier gate reviewing it.
- Internal gates (plan, results) are gates like any other: `gate.requested`/`gate.decided`, ids
  `master:plan:<round>`, `decide` with the same checks. Gates stay sequential barriers: nothing
  of the next wave starts while a gate is open.
- **Separation of duties**, unchanged in kind: the person who started the run cannot approve any
  of its gates; who edited an artifact cannot approve the edit; agents, the master and the
  supervisor included, can never decide a gate; the supervisor is advisory. Optional per line:
  `distinct_approvers: [plan, end]`, so the end gate needs another person than the one who
  approved the plan (four eyes over the whole change).
- This is how Magister was built: the orchestrator planned, workers produced, a supervisor
  checked, a second model reviewed, the Architect decided. One honest difference: the sessions
  also shared a notes folder (a peer channel). An orchestrated line deliberately does not.

### 6. Audit, determinism, restore

- **One chain, one total order** (ADR 0016, section 4). New record types: `orchestration.round_started`
  (`round`, `tasks`), `orchestration.round_ended` (`round`, `outcome`, `finished`, `failed`,
  `questions`), `message.sent`, `orchestration.refused`. Worker work uses the existing
  `station.started`/`llm.call`/`station.finished`, with `worker: {kind, task, round}` added for
  workers only. Additive (ADR 0019).
- **Deterministic simulated schedule.** The simulator keys its script by
  `<master>.<kind>` for workers (and by the master's id for plans), consumed in task order. With
  the round-robin scheduler of ADR 0016, applied to the tasks of a wave in plan order, the
  chain of a rehearsal is a pure function of the line, the script and the scripted gate
  decisions: golden chains stay reproducible.
- **Restore (ADR 0013).** Waiting at a plan, results or end gate: restored like any gate (the
  saved state, in ADR 0016's new state format, gains the orchestration's round, plan, finished
  tasks, shares and open questions; snapshots are taken under the commit lock). The master or any
  worker with records after the saved position: never re-run; one `station.interrupted` per
  task (with `worker: {kind, task, round}`), then the run ends failed. A wave whose
  `orchestration.round_started` is the only record after the saved position is safe to run
  again, as ADR 0016's `interrupted_before_start` (ADR 0016, section 7). The new record types
  are explained by restore, not added to `NEUTRAL_TYPES`.

### 7. Failure

- **A worker fails** (error, refusal, schema violation): by default the wave fails fast and the
  run fails (ADR 0016, section 8). With `on_worker_failure: report_to_master`, the failure
  becomes a `result` with status `failed` (error type, no model text), the wave's other workers
  finish, and the master decides in the next round, within the same bounds (a retry is a new task
  and counts in `max_tasks`). The end gate lists every failed task.
- **The master fails** (error, invalid plan, plan beyond bounds): the run fails; running workers
  are cancelled at their next check.
- **Rounds run out** (`max_rounds` reached without `done`): the master is called once more and
  must return `done` with what it has; if it does not, the run fails. The end gate shows that the
  bound was reached.

## Alternatives considered

1. **Child runs per worker** (each worker its own run and chain; the master's chain records the
   child heads). Strong isolation and reuse of the tested cross-run concurrency, and the right
   shape for workers that last hours, as the sessions that built Magister did. Rejected for the
   first version: the evidence of one change is spread over many chains, budgets and provenance
   must be split and summed, and gates and separation of duties would need a cross-run
   definition. To revisit for long-lived workers.
2. **A message bus** (workers publish and subscribe to topics, talk to each other). Flexible and
   familiar from agent frameworks, but every peer message is an edge outside the master's view:
   the provenance closure, the S6 protection and the deterministic order are lost, and bounds
   are hard to state. Rejected.
3. **Static groups only** (ADR 0016). Enough when the work is known before the run (the due
   diligence). Not enough for the pattern Magister was built with. Kept as the foundation, and
   built first.
4. **Let the master be any program outside the engine** (an external orchestrator calling
   `start` for each task). Possible today, but each task is then a separate run and the engine
   cannot enforce bounds, communication through the master or the closure at the end gate.
   Rejected as the supported pattern.

## Consequences

- **Builds on ADR 0016.** Waves reuse its executor, reservations, scheduler, cancellation and
  audit ordering; this ADR adds planning, messages, bounds, internal gates and the closure at the
  end gate. It cannot be built before ADR 0016.
- **Worst cases grow with the bounds.** A software-change orchestration has a worst case of
  several dollars with illustrative prices (the use case has the table). It is a bound, not an
  expected cost; ADR 0024's rules apply (a live run uses it by default, a lower budget needs the
  explicit flag). The sdlc pack's 1 USD live limit (ADR 0024, item 5) would refuse it without
  `--allow-low-budget`; that limit is the Architect's to revisit for this line.
- **More human decisions** with `plan_gate: every_round`. That is the cost of oversight over a
  plan an AI wrote; `first_round` reduces it with a structural limit.
- **Store contracts (ADR 0019):** the same new cases as ADR 0016; the state document grows
  (plan, tasks, questions) and needs a size limit and a migration test.
- **Effort (estimate):** after ADR 0016, roughly two to three more weeks of agent work: schema
  and validator, plan validation and bounds, messages, internal gates, the closure at the end
  gate, restore, the simulator keys, docs and the Control Room's view of rounds; plus the pack.
- **AI Act** (to be confirmed by legal review, like every mapping in `docs/ai-act.md`): human
  oversight (Art. 14) gets a gate on an AI-written plan before it is executed, not only on the
  output; record-keeping (Art. 12) covers every message between agents.

## Questions for the Architect

Each with the author's recommendation.

1. **One station with an `orchestrates:` block, run in rounds by the engine,** rather than child
   runs or an external orchestrator? Recommendation: yes; child runs to revisit for long-lived
   workers.
2. **The master may be an AI agent or a deterministic tool, under the same bounds?**
   Recommendation: yes. A tool master is the cheapest and most predictable way to start.
3. **Communication only through the master, questions as non-blocking results, no peer
   channel?** Recommendation: yes. It is what keeps the provenance closure and S6 meaningful.
4. **Bounds mandatory; a plan beyond them is refused and fails the run, never trimmed?**
   Recommendation: yes.
5. **Plan gate by default on every round, `first_round` as an opt-in that forbids new worker
   kinds later?** Recommendation: yes.
6. **Results gate per wave opt-in, end gate required and covering the whole `derived_from`
   closure?** Recommendation: yes.
7. **Worker failure: fail the run by default (ADR 0016); `report_to_master` opt-in?**
   Recommendation: yes; the flagship line uses `report_to_master`, as the orchestrator of the
   Magister build re-dispatched failed work.
8. **Supervisor run by the engine after every wave, advisory only?** Recommendation: yes.
9. **`different_model_from` for reviewer kinds, refused at start when the models match, and
   optional `distinct_approvers`?** Recommendation: yes to both, opt-in per line.
10. **Restore: gates restorable, interrupted master or worker ends the run?**
    Recommendation: yes, as ADR 0013 and ADR 0016.
11. **Build order: ADR 0016 with the due diligence first, then this ADR with the flagship
    line?** Recommendation: yes (see the use case).

## Review

Lean self-review by the authoring model (Opus 5.5), 2026-12-18, against ADR 0016 and the code
it cites (`line.py` validation and fingerprint, `budget.runs_per_station`, the gate and
`decide` checks in `engine.py`, `restore.py`). Aligned the same day with the fixes the
second-model review asked for in ADR 0016 (per-member shares, bounds table, parallel-safe
handlers, idempotent Andon, parallel-aware restore). **Not yet reviewed by a second model
itself**; the orchestrator will send it for review.
