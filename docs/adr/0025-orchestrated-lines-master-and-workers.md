# ADR 0025 — Orchestrated lines: a master agent dispatching to worker agents

- Status: **Accepted** (2026-12-18) by the Architect ("ok"), all 15 recommendations, with the
  second-model review's fixes applied; see "Architect decisions". Proposed 2026-12-18. Phase 2
  (the tool master) implemented in a pull request in review; see "Implementation notes". The
  AI master (phase 2b) is not implemented.
- Date: 2026-12-18
- Depends on: **ADR 0016** (Accepted 2026-12-18: parallel steps, per-member budget shares,
  all-or-nothing reservation, one total order in the audit, fail fast, deterministic scheduler,
  parallel-safe handlers, parallel-aware restore), ADR 0002, ADR 0004, ADR 0005 and the
  evaluation's S6 and S8, ADR 0007, ADR 0009, ADR 0013, ADR 0019, ADR 0023, ADR 0024
- Replaces: ADR 0016's "later" for dynamic fan-out (its alternative 5 and question 7).
- Review: second-model review of 2026-12-18 (head `d7796a6`): accept with changes, 2 blocking,
  8 should-fix, 5 nits, all applied in this version; see "Review".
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

## Decision

### 1. Roles

- **Master** (the orchestrator): one station of the line, an AI `agent` **or** a deterministic
  `tool` (a planner in code). In each **round** it reads the case and what the engine shows it of
  the results so far (section 3), and returns a **plan**: a list of tasks, each naming a worker
  kind, instructions, and the artifact ids it attaches. Or it returns `done` with its final
  output (a **bundle**, section 5).
- **Workers**: invocations of **declared worker kinds**. A kind is like a station without a
  position: a handler, a station kind (`agent`, `inspector` or a read-only `tool`), and for AI
  kinds a model tier and `max_tokens` (ADR 0023). Workers of one round run in parallel as one
  **wave**, with the semantics of an ADR 0016 parallel step. Worker handlers (and a tool
  master's) must be registered `parallel_safe=True` (ADR 0016, rule 6). A wave larger than the
  line's `max_parallel` (ADR 0016, rule 7) runs in batches inside the same wave reservation.
- **Supervisor** (optional): an inspector kind the **engine** runs after every wave. The master
  **cannot dispatch it** (a plan naming the supervisor kind is refused) and cannot skip it. It
  reads the wave's tasks and results and writes a verdict. The verdict reaches the humans
  **together with the raw results**, never instead of them, and it is never an approval: it
  cannot approve, reject or stop anything (as the inspector of every pack, ADR 0004).
- **Humans**: the Validator or Architect at the gates (section 5), the Manager with the Andon.

### 2. Line syntax (sketch)

The orchestration is one station with an `orchestrates:` block. To the rest of the line it is
one station: it reads its `inputs`, produces its final bundle, and a normal gate reviews it.

```yaml
  - id: master
    kind: tool                    # phase 1: a deterministic planner; later: agent
    handler: sdlc.master
    inputs: [ticket]
    orchestrates:
      max_workers: 4              # tasks in one wave (engine limit 8)
      max_rounds: 4               # plan -> wave -> collect cycles (engine limit 6)
      max_tasks: 10               # tasks over the orchestration, replies included (limit 24)
      max_plan_attempts: 2        # plans the master may submit per round (rejections + 1)
      max_task_bytes: 8000        # instructions of one task
      max_attachment_bytes: 48000 # all attachments of one task together
      max_result_bytes: 16000     # one result, question or reply
      plan_gate: every_round      # every_round (default) | first_round
      results_gate: false         # a gate on each wave's results (default off)
      on_worker_failure: fail_run # fail_run (default, ADR 0016) | report_to_master
      supervisor: supervisor      # optional: the kind the engine runs after every wave
      distinct_approvers: false   # true: the end gate's person approved no plan of the run
      workers:
        - {kind: spec_writer, station_kind: agent, handler: sdlc.spec_worker, model: large,
           max_tokens: 4000, max_tasks: 2}
        - {kind: coder, station_kind: agent, handler: sdlc.coder_worker, model: large,
           max_tokens: 8000, max_tasks: 4}
        - {kind: reviewer, station_kind: agent, handler: sdlc.reviewer_worker, model: review,
           max_tokens: 3000, max_tasks: 2, different_provider_from: [coder]}
        - {kind: supervisor, station_kind: inspector, handler: sdlc.supervisor, model: small,
           max_tokens: 1500}
```

Load-time rules (`LineDefinitionError` otherwise):

1. **Bounds are required and limited.** `max_workers`, `max_rounds`, `max_tasks`,
   `max_plan_attempts`, `max_task_bytes`, `max_attachment_bytes`, `max_result_bytes` and at
   least one worker kind are required, positive integers. Engine limits: `max_workers` at most
   **8**, `max_rounds` at most **6**, `max_tasks` at most **24**, `max_plan_attempts` at most 3,
   byte bounds at most 200,000 each (ADR 0023's `max_tokens` bound). There is no unbounded
   orchestration.
2. **An orchestrating station counts as AI for the side-effect check, whatever its kind.**
   `LineDef._check_side_effects` (`line.py`) treats a station with `orchestrates` as an AI
   ancestor even when the master is a `tool`, because its bundle carries what AI workers wrote.
   So a `write`/`external` station reading it needs an **earlier gate reviewing it**; a line with
   no such gate is refused at load. A load test pins it: a tool master whose bundle reaches an
   `external` station with no end gate is refused.
3. **The end gate is enforced, not described.** Every `write`/`external` station that has the
   orchestrating station among its ancestors must come after a gate that reviews it (rule 2 makes
   this so), and at run time that gate's request contains the closure (section 5).
4. Worker kinds are side-effect `read` (AI kinds already are; a tool kind must declare `read`).
   Anything that writes or calls out (running tests, opening a PR) happens in normal stations
   **after** the end gate.
5. Kind names are unique and match the station id pattern. A kind's **effective cap** is
   `min(kind max_tasks, total max_tasks)`. The supervisor kind is an `inspector`.
6. **`first_round` is allowed only with a tool master or with `results_gate: true`**: an AI
   master that has read worker output must not plan unseen.
7. The block counts in the fingerprint; it is left out when absent, so existing lines keep their
   fingerprints (as ADR 0023 and ADR 0016 do).

Start-time rules (refused before any record):

8. **Model separation.** `different_model_from: [kind]` refuses the run if both kinds resolve
   (ADR 0023 routing, which becomes **kind-aware**: each worker kind is routed like a station) to
   the same provider and model. `different_provider_from: [kind]` refuses it if they resolve to
   the same provider. What they prove, and only that: the two kinds were **served by different
   model names** (or provider names) **as configured** in the models file. They do not prove the
   models are independent (two names may share a base model, a provider may route internally),
   nor that the reviewer was any good. They write AGENTS.md's rule "the model that wrote a change
   should not be the only one to review it" into the line, as far as configuration can.
9. The per-station worst-case table (ADR 0016, question 9) has an entry for the master and for
   every kind; a live run without it is refused.

### 3. Communication only through the master

There is **no direct channel between workers**, and no shared scratch space. Every message is
an **artifact** of the run, with its content hash, its producer, a sender and a receiver, and its
`derived_from`:

| Message | From | To | Derived from |
|---|---|---|---|
| `plan` | master | engine (and the plan gate) | everything shown to the master call that wrote it |
| `task` | master | one worker | the plan, plus the artifacts it attaches |
| `result` | worker | master | its task and the attachments it was given |
| `question` | worker | master | its task |
| `reply` | master | worker (as a new task, counted in `max_tasks`) | the question and the plan |
| `verdict` | supervisor | master, humans | the wave's tasks and results |
| `bundle` | master | end gate | everything shown to the master call that wrote it |

- **`derived_from` is built by the engine**, never declared by the master: it lists every
  artifact shown to the call that produced the message (for the master: its inputs, the earlier
  plans, every result, question and verdict in its prompt). Nothing the master saw can be left
  out of the graph.
- A worker sees **only** its task and the artifacts the task attaches, **by id**. The engine
  builds the worker's inputs from those ids and refuses an attachment the master could not
  itself read (not current, proposed under review, altered) or one above `max_attachment_bytes`.
  *Amended by [ADR 0027](0027-automatic-evaluator-before-the-gate.md) (2026-12-18):* an
  evaluator, and only an evaluator, is shown the proposed attempt of the station it evaluates.
  That is not an attachment: the engine passes it, the evaluator cannot choose it. An `evaluate` block
  on a station with `orchestrates` is refused at load (ADR 0027 decision 8). Attachments still exclude proposed artifacts.
- A **question** does not block: it ends the worker's task with status `question`. The master
  sees it in the next round and may answer with a new task that carries the `reply`. No thread
  ever waits for another agent, and the exchange is in the chain in order.
- New audit record `message.sent` (actor: the sender): `message` (artifact id), `kind`, `from`,
  `to`, `round`, `task`, `content_sha256`, `derived_from`. Workers have distinct principals
  (`agent:master/coder/t3`: the station, the kind, the task).

**Injection contract.** Worker output is untrusted data for the master, as model output is for
every handler today (AGENTS.md, principle 8):

- results, questions and verdicts are **structured** and validated against the kind's schema
  before the master sees them; a result that fails its schema is a worker failure (section 7);
- free-text fields have fixed caps (a result's `summary` at most 1,000 characters; the whole
  result at most `max_result_bytes`); a larger message is a worker failure, never cut;
- the master's prompt shows worker text inside the section markers of `simulation.py`
  (`compose_prompt`, whose neutralisation removes any marker a worker wrote), labelled as data;
- attachments always go by id, never as text the master copies into a task;
- what the master sees of earlier rounds is the engine's **digest** (task id, kind, status,
  capped summary, artifact ids); full results of the **last** wave only. This keeps the
  master's prompt bounded (section 4) and its provenance exact.

**Why this keeps the ancestor and fan-out checks meaningful.** The static check
(`LineDef._check_side_effects`) cannot see edges created at run time. Here every edge is a
`derived_from` the engine wrote, so the run's provenance graph is complete: nothing reaches a
worker, or the master, that is not in it. At the end gate the engine walks the **whole
`derived_from` closure** of the bundle (section 5). This is the runtime twin of today's strict
rule, per artifact and per path: the S6 fan-out bypass (one output reaching a side effect by a
path that skips review) is impossible because the walk follows every path. A peer channel would
break exactly this: a message outside the graph would be an influence no closure can find.

### 4. Bounds, budget and the Andon

- **Worst case of the orchestration** (core `magister.budget` gains an orchestration
  `worst_case`; ADR 0024's line worst case adds it):
  - master: `max_rounds x max_plan_attempts + 1` calls (plans, then the final bundle) x asks x
    (1 + repairs) x the master's per-call bound (0 for a tool master);
  - workers: for each kind, its effective cap x asks x (1 + repairs) x its routed per-call bound,
    the total over kinds capped at `max_tasks` x the dearest kind's bound;
  - supervisor: `max_rounds` x asks x (1 + repairs) x its bound;
  - with `results_gate`, nothing more for workers (a rejected wave is re-planned within
    `max_tasks`), more master calls are already counted by `max_plan_attempts`;
  - all of it times the runs of the orchestrating station, as `budget.runs_per_station` counts
    a station sent back by a later gate: an end-gate send-back **resets the round and task
    counters** (the orchestration starts again with the Architect's note), so each retry is a
    full orchestration in the worst case.
- **Per-call bounds use the real largest prompt** of each caller (ADR 0024: one token per byte):
  a worker's is its system message + `max_task_bytes` + `max_attachment_bytes`; the supervisor's
  is its system message + `max_workers` x (`max_task_bytes` + `max_result_bytes`); the master's
  is its system message + its inputs' limit + the last wave's results (`max_workers` x
  `max_result_bytes`) + the digest (`max_tasks` x 1,000 bytes) + the plan history (at most `max_tasks` x
  `max_task_bytes`, since every planned task counts). The pack's `budget.py` states each.
- **A plan beyond the bounds is refused, never trimmed.** More tasks than `max_workers` in a wave,
  than an effective cap or `max_tasks` overall (replies included), a round after `max_rounds`, an
  unknown kind, the supervisor kind, a task above `max_task_bytes` or attachments above
  `max_attachment_bytes`: record `orchestration.refused` with the reason, and the master's station
  fails (the run fails). A silently shortened plan would run work nobody planned.
- **Bounds come from the host's table** (ADR 0016, question 9), with one entry per kind, recorded
  in `run.started`.
- **Per wave**, ADR 0016's per-member shares apply with **one share per task**: before a wave
  starts, the engine reserves each planned task's worst case in `run.reserved_usd`, all or
  nothing; each call of a task is checked only against that task's remaining share and passes it
  as `max_cost_usd`; the share is settled in a `finally` on every exit, and the unused rest is
  released when the task ends. The master's and the supervisor's calls, between waves, are
  checked as a sequential station's. The provider ledger still reserves atomically per call. The
  guarantee is ADR 0016's: no call starts whose worst case does not fit; the overrun bound for a
  provider that exceeds its estimate is unchanged.
- **Andon:** one flag stops the master and every worker at their next check (ADR 0016,
  section 3), set idempotently under the commit lock. A released Andon resumes the round where
  it stopped: workers that finished keep their results, the others (including tasks queued
  behind `max_parallel` that never started) run again.

### 5. Gates and separation of duties

**Internal gates** (plan, results) are gates of the run, not stations of the line:

- their ids are `<station>:plan:<round>:<attempt>` and `<station>:results:<round>`; they are
  **never looked up with `run.line.station()`** (today `decide` does so for a rejection, to read
  `on_reject` and `max_retries`): the engine keeps their own state, so they do not move the
  cursor;
- each has its own `attempts` and `feedback`, in the orchestration's state; restore's
  `pending_gate` accepts gate ids that are not stations of the line;
- `decide` applies **the same checks** as for any gate: only humans, the `DECIDE_GATE`
  permission, the starter cannot approve, an editor cannot approve their own edit, the seen
  hashes must match.

The gates:

- **Plan gate** (default every round): before a wave starts, a gate on the master's `plan`. The
  reviewer approves, edits (a second person approves the edit, as today) or rejects with a note.
  A rejection sends the note to the master, which submits a new plan; at most
  `max_plan_attempts` plans per round, then the run ends rejected. **An edited plan is
  re-validated against every bound** (section 4) before its wave starts: a person's edit cannot
  exceed what the line allows either. `first_round` gates only the first plan; later rounds then
  may not add worker kinds the first approved plan did not use (rule 6 limits who may use it).
- **Results gate** (opt-in): after each wave, before the master reads the results, with the
  supervisor's verdict next to the raw results. A rejection re-plans the round (counted in
  `max_plan_attempts` and `max_tasks`).
- **End gate** (required, rule 2): a normal gate station after the orchestrating station.

**The closure at the end gate.** When the end gate opens, the engine walks the `derived_from`
closure of the bundle and puts into the request every AI artifact in it (worker results, plans,
replies, verdicts) with its hash. The decision is bound to all of them (`seen_sha256` covers the
closure). These artifacts were `released` (consumed inside the orchestration); on the decision
they become **`approved`** (approve, edit) or **`rejected`** (reject), with `decided_by` and the
gate, and `gate.decided` lists them. They are part of the request, so they **may not be listed
in `unseen_context`** (`_check_unseen`): a person cannot approve them as "listed but not shown".

**The bundle references the workers' artifacts by id.** The final bundle names the worker
artifacts it consists of (the spec, the patches, the tests) by id and hash, never by copying
their text. The engine checks that every id is in the closure and every hash matches before the
gate opens, and the steps after the gate (`sandbox_test`, `open_pr`) read those artifacts by id.
So the sandbox runs **exactly the bytes the workers produced and the Architect approved**, not a
master's retelling of them.

**Against rubber-stamping (S8 of the evaluation).** The end-gate page is a **structured
per-artifact view**, not one approve button under a long text: one row per closure artifact
(producer, kind, model, round, cost, supervisor remarks, diff or content), each to open; a
decision with any artifact never opened is allowed but recorded (`unopened: [...]` in
`gate.decided`), so a rubber stamp is visible in the audit. The page shows what
`different_model_from` and `check` results do **not** prove next to them.

**Separation of duties**, unchanged in kind and applied to internal gates too: the person who
started the run cannot approve any of its gates; who edited an artifact cannot approve the edit;
agents, the master and the supervisor included, can never decide a gate. With
`distinct_approvers: true`, the person who decides the end gate must not have approved **any**
plan or results gate of the run, in any round (four eyes over the whole change).

This is how Magister was built: the orchestrator planned, workers produced, a supervisor checked,
a second model reviewed, the Architect decided. One honest difference: the sessions also shared
a notes folder (a peer channel). An orchestrated line deliberately does not.

### 6. Audit, determinism, restore

- **One chain, one total order** (ADR 0016, section 4). New record types:
  `orchestration.round_started` (`round`, `tasks`), `orchestration.round_ended` (`round`,
  `outcome`, `finished`, `failed`, `questions`), `message.sent`, `orchestration.refused`. Worker
  work uses the existing `station.started`/`llm.call`/`station.finished`, with
  `worker: {kind, task, round}` added for workers only. Additive (ADR 0019).
- **Deterministic simulated schedule.** The simulator keys its script by `<master>.<kind>` for
  workers (and by the master's id for plans), consumed in task order. With the round-robin
  scheduler of ADR 0016, applied to the tasks of a wave in plan order, the chain of a rehearsal
  is a pure function of the line, the script and the scripted gate decisions: golden chains stay
  reproducible.
- **State saved at every round boundary** (after the plan gate, after the wave's join, after the
  supervisor, after a results gate), in ADR 0016's state format, under the commit lock. The
  orchestration's part (round, attempts, plans, task statuses, shares, digest, open questions,
  internal gate state) is limited to **256 KiB**; message contents are never in it (they are
  artifacts, referenced by id and hash). A state above the limit fails the run at the save,
  before the next wave.
- **Restore (ADR 0013).** Waiting at a plan, results or end gate: restored like any gate. The
  master, the supervisor or any worker with records after the saved position: never re-run; one
  `station.interrupted` per task (with `worker: {kind, task, round}`), then the run ends failed.
  A wave whose `orchestration.round_started` is the only record after the saved position is safe
  to run again, as ADR 0016's `interrupted_before_start`. The new record types are explained by
  restore, not added to `NEUTRAL_TYPES`. A **restart from the last round boundary decided by a
  person** (instead of ending the run) is a later option, with its own decision.

### 7. Failure

- **A worker fails** (error, refusal, schema violation, a message above its byte bound): by
  default the wave fails fast and the run fails (ADR 0016, section 8). With
  `on_worker_failure: report_to_master`, the failure becomes a `result` with status `failed`
  (error type, no model text), the wave's other workers finish, and the master decides in the
  next round, within the same bounds (a retry is a new task and counts in `max_tasks`). The end
  gate lists every failed task.
- **The master fails** (error, invalid plan, plan beyond bounds, `max_plan_attempts` used): the
  run fails (or ends rejected for the last); running workers are cancelled at their next check.
- **The supervisor fails:** the wave's results stand, the verdict is recorded as missing, and
  the next gate shows it; it never blocks or approves anything.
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

- **Builds on ADR 0016.** Waves reuse its executor, shares, scheduler, cancellation and audit
  ordering; this ADR adds planning, messages, bounds, internal gates and the closure at the end
  gate. It cannot be built before ADR 0016.
- **Worst cases grow with the bounds.** The flagship line's worst case with the prices recorded
  in `docs/models.md` is about $5.62 with a tool master (the use case has the table). It is a
  bound, not an expected cost; ADR 0024's rules apply.
- **Per-line live limit (owner decision, 2026-12-18, under ADR 0024 item 5).** The sdlc pack's
  live limit of 1 USD per run stays for `change_request_to_pr`; **`orchestrated_change` gets its
  own limit of $7 per run**. The demo's provider caps must each be at least that provider's share
  of the worst case, or the run is refused at start.
- **More human decisions** with `plan_gate: every_round`: the cost of oversight over a plan an AI
  wrote; `first_round` reduces it with a structural limit (rule 6).
- **Store contracts (ADR 0019):** the same new cases as ADR 0016; the orchestration state is
  bounded (256 KiB) and gets a migration test with ADR 0016's format bump.
- **Effort (estimate):** after ADR 0016, roughly three weeks of agent work: schema and validator,
  plan validation and bounds, messages and the injection contract, internal gates, the closure
  and the per-artifact end-gate view, restore, kind-aware routing, the core `worst_case`, the
  simulator keys, docs and the Control Room's view of rounds; plus the pack.
- **AI Act** (to be confirmed by legal review, like every mapping in `docs/ai-act.md`): human
  oversight (Art. 14) gets a gate on an AI-written plan before it is executed, not only on the
  output; record-keeping (Art. 12) covers every message between agents.

## Architect decisions

Decided on 2026-12-18: "ok" to all 15 recommendations, with the review's fixes. Questions 1 to
11 are the original ones; 12 to 15 came from the second-model review. Each decision is recorded
under its question.

1. **One station with an `orchestrates:` block, run in rounds by the engine,** rather than child
   runs or an external orchestrator? Recommendation: yes; child runs to revisit for long-lived
   workers. **Decision: accepted.**
2. **The master may be an AI agent or a deterministic tool, under the same bounds?**
   Recommendation: yes; a tool master is the cheapest and most predictable way to start.
   **Decision: accepted.** The flagship is built with a tool master first.
3. **Communication only through the master, questions as non-blocking results, no peer
   channel?** Recommendation: yes; it keeps the provenance closure and S6 meaningful.
   **Decision: accepted**, with the injection contract of section 3.
4. **Bounds mandatory; a plan beyond them is refused and fails the run, never trimmed?**
   Recommendation: yes. **Decision: accepted**, with the engine limits 8 / 6 / 24.
5. **Plan gate by default on every round, `first_round` as an opt-in that forbids new worker
   kinds later?** Recommendation: yes. **Decision: accepted**, with `first_round` allowed only
   with a tool master or `results_gate` (rule 6).
6. **Results gate per wave opt-in, end gate required and covering the whole `derived_from`
   closure?** Recommendation: yes. **Decision: accepted**, with the end gate enforced at load
   (rules 2 and 3) and the closure artifacts approved or rejected by the decision.
7. **Worker failure: fail the run by default (ADR 0016); `report_to_master` opt-in?**
   Recommendation: yes; the flagship uses `report_to_master`, as the orchestrator of the
   Magister build re-dispatched failed work. **Decision: accepted.**
8. **Supervisor run by the engine after every wave, advisory only?** Recommendation: yes.
   **Decision: accepted**; the master cannot dispatch it, and its verdict always comes with the
   raw results.
9. **`different_model_from` for reviewer kinds, refused at start when the models match, and
   optional `distinct_approvers`?** Recommendation: yes to both, opt-in per line.
   **Decision: accepted**, with `different_provider_from` added and `distinct_approvers` defined
   across all rounds (see "Further points" below).
10. **Restore: gates restorable, interrupted master or worker ends the run?**
    Recommendation: yes, as ADR 0013 and ADR 0016. **Decision: accepted**, with the state saved
    at every round boundary and a person-decided restart left for later.
11. **Build order: ADR 0016 with the due diligence first, then this ADR with the flagship line?**
    Recommendation: yes. **Decision: accepted**: tool master first; an AI master as phase 2b
    (see the use case).
12. **Byte bounds for tasks, attachments and results** (`max_task_bytes`,
    `max_attachment_bytes`, `max_result_bytes`), with a plan over them refused? (review S1)
    Recommendation: yes. **Decision: accepted.**
13. **The injection contract:** structured, schema-validated results; worker text framed to the
    master as untrusted data with the section-marker neutralisation; attachments by id; capped
    free text; `first_round` allowed only with a tool master or with `results_gate`? (review S2)
    Recommendation: yes. **Decision: accepted.**
14. **An end-gate send-back resets the round and task counters, and the worst case counts the
    retries?** (review N1) Recommendation: yes. **Decision: accepted.**
15. **Numeric engine limits: `max_workers` 8, `max_rounds` 6, `max_tasks` 24?** (review N4)
    Recommendation: yes. **Decision: accepted.**

Further points decided on 2026-12-18, not as separate questions:

- **Plan attempts and internal gates** (`max_plan_attempts` per round, counted in the worst case;
  internal gates with their own attempts and feedback, never looked up as line stations; an
  edited plan re-validated against the bounds): the review's B2 and S5 fixes, accepted with them.
- **`different_provider_from` and `distinct_approvers` across all rounds**, with what they prove
  documented (rule 8, section 5): part of question 9, as decided.
- **The $7 per-line live limit** for `orchestrated_change` (with `change_request_to_pr` at $1 and
  provider caps at least their share of the worst case): the owner's budget decision, under
  ADR 0024 item 5 (see Consequences).

## Implementation notes

Phase 2, the tool master (engine `src/magister/orchestrator.py` and `orchestration.py`, line
`line.py`, budget `budget.py`, restore `restore.py`; reference: [Orchestrated lines](../orchestration.md)).
What the code settled that the text above left open. The decisions are unchanged.

- **An AI master is refused at load** until phase 2b: `orchestrates` requires `kind: tool`.
- **The end gate is required at load** for every master (section 5), not only when a
  `write`/`external` station follows; rule 2 is also enforced (the side-effect check runs first).
- **Messages** are artifacts under the station id `<master>:orch` (names `r1.plan`, `t3.task`,
  `t3.result`, `t3.question`, `r1.verdict`), so readers of the master see only its bundle. A
  bundle references a worker artifact as `{"artifact": id, "sha256": hex}`
  (`magister.orchestration.ref`); stations after the end gate get the referenced artifacts in
  `ctx.attachments`, approved and hash-checked, and their ids in `consumed`.
- **The master's input limit** is `max_input_bytes`, optional for a tool master, checked on the
  master's inputs plus the run's initial data (canonical JSON) before the first plan; the worst
  case uses it for the master's request. Run inputs from uploaded documents plug in here.
- **Worker results**: the engine checks the envelope (`status` done or question, `summary` up to
  1,000 characters, the whole up to `max_result_bytes`); the kind's own schema is checked by its
  handler. A worker gets no initial data and no inputs, only its task and its attachments.
- **Model separation in a rehearsal**: every simulated kind answers as provider `simulated`, so
  the line's model references are compared instead of the resolved names.
- **The bounds table** keys AI worker kinds as `<master>.<kind>`, the same key the simulator's
  script uses; a tool master needs no entry.
- **`unopened`**: `decide(opened=[...])`; when a page does not say, every artifact of the request
  is recorded as unopened.
- **Closure statuses**: on the end gate's decision, closure artifacts that are `released` become
  `approved` (approve, edit) and those `released` or `approved` become `rejected` (reject); what
  an internal gate rejected or an edit replaced keeps its status. Edits at the end gate apply to
  the bundle only; results under review at a results gate are not edited.
- **Waves** record `parallel.started`/`parallel.joined` with group `<master>:r<round>` next to
  `orchestration.round_started`/`round_ended`. The supervisor's principal is
  `agent:<master>/<kind>/r<round>`.
- **A question for the Architect (not decided here): the supervisor's calls with a results
  gate.** Section 4 counts the supervisor `max_rounds` times. With `results_gate: true`, a
  rejected wave is planned again in the same round, and the supervisor runs after that wave too,
  so one round can have up to `max_plan_attempts` waves. The code counts
  `max_rounds` x `max_plan_attempts` waves in that case (never more than `max_tasks`), so the
  worst case stays a bound. It changes nothing without a results gate, and the flagship has none.
- **After the implementation's second-model review** (PR #67, 2026-12-18; accept with changes,
  no blocking findings). Fixed, each with a test:
  - N1: a worker or a group member that the saved state lists as executing and that has a
    record in the saved chain since its wave (or step) started is interrupted on restore, never
    re-run: a state saved mid-wave, after a sibling finished, held its start. The same holds for
    ADR 0016 groups (section 6; ADR 0016, section 7).
  - N2: with `report_to_master`, every failed task of a wave gets its engine-written result,
    also when an Andon stopped the wave.
  - N3: a bundle that references an artifact that is not approved or released is refused
    (`orchestration.refused`, code `bundle_not_consumable`) before the end gate.
  - N4: after a results-gate rejection the master sees the rejected tasks as status `rejected`
    only, with no summary, id, hash or payload, and cannot attach them.
  - N5: on restore, `distinct_approvers` comes from the chain's approvals at the plan and results
    gates, not from the saved state, and every artifact id the saved orchestration names must
    exist in the run.
  - Also: `orchestration.verdict_missing` records why a verdict is missing (`budget` or
    `error`); a plan edited at its gate has its `message.sent`.
- **Left as they are, noted here:**
  - A worker's result is checked against the envelope only; the kind's own schema is its
    handler's job. An AI master (phase 2b) should get a per-kind result schema checked by the
    engine.
  - The supervisor receives the wave's raw task and result payloads; how they are framed for its
    model is the pack's choice.
  - The state size limit (`_check_state_size`) is checked before each wave, not after every
    message; a round's messages are bounded by `max_result_bytes` and `max_tasks`.

## Review

- **Second-model review, 2026-12-18** (head `d7796a6`): accept with changes; 2 blocking,
  8 should-fix, 5 nits. All applied:
  - B1: an orchestrating station counts as AI for the side-effect check, whatever its kind; the
    end gate is enforced at load, with a test (rules 2 and 3).
  - B2: `max_plan_attempts` per round (and for the results gate), counted in the worst case;
    internal gates not looked up as line stations; an edited plan re-validated (sections 4, 5).
  - S1: message byte bounds and real prompt sizes in every per-call bound (sections 2, 4).
    S2: the injection contract, and `first_round` only with a tool master or a results gate
    (section 3, rule 6). S3: `derived_from` built by the engine from everything shown, the
    released-to-approved/rejected transition, no closure artifact in `unseen_context`, the
    per-artifact end-gate view (sections 3, 5). S4: the bundle references worker artifacts by id
    and hash (section 5). S5: internal gates with their own attempts and feedback, no cursor
    move, restore accepting non-station gate ids, the same SoD checks (section 5). S6: state saved
    at every round boundary, 256 KiB limit, person-decided restart later (section 6). S7: the
    supervisor not dispatchable, its verdict always with the raw results (section 1). S8: what
    `different_model_from` proves, `different_provider_from`, `distinct_approvers` across rounds
    (rule 8, section 5).
  - Nits: N1 an end-gate send-back resets the counters and the worst case counts the retries;
    N2 effective cap = min(kind cap, total cap); N3 replies count in `max_tasks`; N4 engine limits
    8 / 6 / 24; N5 kind-aware routing and a core orchestration `worst_case`.
- **Author's self-review**, 2026-12-18, by the authoring model (Opus 5.5), against ADR 0016 and
  the code it cites (`line.py` validation and fingerprint, `budget.runs_per_station`, the gate
  and `decide` checks in `engine.py`, `restore.py`, `simulation.compose_prompt`).
