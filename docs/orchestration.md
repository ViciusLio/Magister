# Orchestrated lines: a master and its workers

*Italiano: [orchestration.it.md](orchestration.it.md)*

A line can contain a **master** station that plans the work in rounds and dispatches it to
**worker** agents, which run in parallel as one **wave** per round. A **supervisor** checks every
wave, and people decide at the **plan gates** and at the **end gate**. This is the pattern
Magister itself was built with. The design is [ADR 0025](adr/0025-orchestrated-lines-master-and-workers.md)
(Accepted 2026-12-18); waves reuse the parallel steps of
[ADR 0016](adr/0016-parallel-stations-in-one-run.md).

**Implemented today: phase 2, the tool master.** The master is deterministic code (`kind: tool`).
An AI master (`kind: agent`) is phase 2b and is refused at load until then.

## The line

```yaml
  - id: master
    kind: tool
    handler: sdlc.master
    side_effect: read
    inputs: [ticket]
    orchestrates:
      max_workers: 4              # tasks in one wave (engine limit 8)
      max_rounds: 4               # plan -> wave -> collect cycles (engine limit 6)
      max_tasks: 10               # tasks over the orchestration, replies included (limit 24)
      max_plan_attempts: 2        # plans per round: rejections + 1 (limit 3)
      max_task_bytes: 8000        # instructions of one task (limit 200,000 each)
      max_attachment_bytes: 48000 # all attachments of one task together
      max_result_bytes: 16000     # one result, question or verdict
      max_input_bytes: 16000      # optional: the master's inputs and the run's initial data
      plan_gate: every_round      # every_round (default) | first_round
      results_gate: false         # a gate on each wave's results (default off)
      on_worker_failure: report_to_master   # fail_run (default) | report_to_master
      supervisor: supervisor      # optional: the kind the engine runs after every wave
      distinct_approvers: false   # true: the end gate's person approved no plan of the run
      workers:
        - {kind: coder, station_kind: agent, handler: sdlc.coder_worker, model: large,
           max_tokens: 8000, max_tasks: 4}
        - {kind: reviewer, station_kind: agent, handler: sdlc.reviewer_worker, model: review,
           max_tokens: 3000, max_tasks: 2, different_provider_from: [coder]}
        - {kind: supervisor, station_kind: inspector, handler: sdlc.supervisor, model: small,
           max_tokens: 1500}
  - id: gate_architect
    kind: gate
    reviews: [master]
    on_reject: master             # a send-back starts the orchestration again, counters reset
    max_retries: 1
```

Refused at load (`LineDefinitionError`):

- a bound missing, not a positive integer, or above its engine limit; no worker kind besides the
  supervisor; two kinds with one name;
- a master that is not a `tool` (phase 2b), that writes or calls out, or that is in a parallel
  group;
- a worker kind with a side effect other than `read`: anything that writes or calls out happens
  in stations **after** the end gate;
- a supervisor that is not a declared `inspector` kind; `different_model_from` or
  `different_provider_from` naming an undeclared kind, itself, or a tool kind;
- a master **with no gate reviewing it**, and any `write`/`external` station that reads the master
  without an earlier gate: the master counts as AI for the side-effect check whatever its kind,
  because its bundle carries what AI workers wrote.

The block counts in the line's fingerprint. Lines without it keep their fingerprints and chains.

Refused at start, before any record: a kind kept apart from another (`different_model_from`,
`different_provider_from`) that resolves to the same model or provider in this models
configuration; a handler of the master or of a kind that is not registered with
`magister.parallel_safe`; for a real model, a missing per-kind entry in the bounds table.

**What `different_*_from` proves, and only that:** the two kinds were served by different model
(or provider) **names as configured**. Two names may share a base model and a provider may route
internally; nothing here proves the reviewer is independent or good. In a rehearsal every kind
answers as `simulated`, so the line's own model references are compared instead (`review` is not
`large`).

## The master's contract

Each round the engine calls the master's handler with `ctx.orchestration`, a `MasterView`:

| Field | What it holds |
|---|---|
| `round`, `attempt`, `final` | where the orchestration is; `final`: rounds ran out, return the bundle |
| `digest` | every task so far: id, kind, round, status, the result's `summary` (capped at 1,000 characters), its artifact id and `sha256` |
| `last_wave` | the full results of the last wave only |
| `verdicts` | the supervisor's verdict per round (`None`: the supervisor failed) |
| `feedback` | notes of rejected plans and results; the end gate's note is in `ctx.feedback` |
| `open_questions` | tasks that ended with a question and have no reply yet |
| `tasks_left`, `kinds_left`, `max_workers` | what the bounds still allow |
| `readable` | the artifact ids a task may attach |

It returns a plan or its bundle:

```python
{"plan": [{"kind": "coder", "instructions": "...", "attach": ["<artifact id>"],
           "reply_to": "t3"}]}                      # reply_to: optional
{"done": {"bundle": {"patch": ref(result_id, sha256), ...}}}
```

`magister.orchestration.ref(id, sha256)` references a worker artifact from the bundle. The bundle
never copies worker text: stations after the end gate read the referenced artifacts in
`ctx.attachments`, by id, approved, with the hash the bundle names. So a sandbox runs exactly the
bytes the workers produced and the Architect approved.

**A plan beyond a bound is refused, never trimmed:** more tasks than `max_workers`, than a kind's
effective cap (`min(kind max_tasks, max_tasks)`) or `max_tasks` overall (replies included), a
plan after the rounds ran out, an unknown kind, the supervisor, instructions above
`max_task_bytes`, attachments above `max_attachment_bytes` or not readable by the master, a reply
to no open question. The engine writes `orchestration.refused` with a `code` and the run fails.
Inputs above `max_input_bytes` fail it the same way (`inputs_too_large`).

## The workers' contract

A worker's handler gets `ctx.task` (a `TaskView`: id, kind, round, instructions, attachment ids,
`reply_to`) and `ctx.attachments`. It does **not** get the run's initial data or the master's
inputs: only its task. It returns a structured result:

```python
{"status": "done" | "question", "summary": "at most 1,000 characters", ...}
```

The engine checks this envelope and `max_result_bytes`. A larger message, a longer summary or
another status is a **worker failure**, never cut. The kind's own fields are checked by its
handler, against its schema (`magister.structured`); a schema failure is a worker failure too. A
question does not block anything: it ends the task, and the master may answer with a reply task.
The supervisor gets the wave's tasks and results as attachments and returns a verdict with
`status: done`. It is advisory: it cannot approve, reject or stop anything, and its verdict always
reaches people next to the raw results.

Worker text is **untrusted data** for the master. A tool master reads structured fields only.
When phase 2b adds an AI master, worker text goes into its prompt inside the section markers of
`magister.simulation.compose_prompt`, labelled as data.

## Rounds, gates and people

1. The master plans. With `plan_gate: every_round` (the default) every plan waits at a **plan
   gate** (`<master>:plan:<round>:<attempt>`); with `first_round` only the first does, and later
   plans may not use kinds the first approved plan did not.
2. A person approves, edits or rejects. An **edited plan is checked against every bound** before
   anything changes, and a second person approves the edit. A rejection's note goes to the
   master, which plans again. After `max_plan_attempts` plans in one round the run ends
   rejected.
3. The **wave** runs: one thread per task, at most `max_workers` (and the line's `max_parallel`)
   at once, deterministic turns in a rehearsal. With a real model each task gets one budget share,
   reserved before the wave starts (all or nothing), and each of its calls is checked against that
   share. A failing task fails the run (`fail_run`), or becomes a `failed` result the master sees
   (`report_to_master`).
4. The **supervisor** checks the wave. If it fails, the results stand and the verdict is recorded
   as missing.
5. With `results_gate: true`, people review the results and the verdict
   (`<master>:results:<round>`); a rejection plans the round again, counted in
   `max_plan_attempts` and `max_tasks`.
6. When the rounds run out, the master is called once more and must return its bundle.
7. The **end gate** (the line's gate reviewing the master) gets the bundle and **every
   orchestration message in its `derived_from` closure** (plans, tasks, results, questions,
   replies, verdicts), each with its hash. The engine checks that every reference of the bundle
   is in the closure with the same hash before the gate opens. The decision binds them all:
   approved or rejected together. The closure is part of the request, so it cannot be listed as
   `unseen_context`. `decide(opened=[...])` says which artifacts the person opened; `gate.decided`
   records the others as `unopened`, so a rubber stamp is visible in the audit. With
   `distinct_approvers`, a person who approved any plan or results gate of the run cannot decide
   the end gate.
8. An end-gate send-back to the master starts the orchestration again, with the round and task
   counters reset and the Architect's note in `ctx.feedback`.

Internal gates are gates of the run, not stations of the line. The same checks apply as at any
gate: only people with the right to decide gates, never the person who started the run (with
separation of duties), never the person who edited what is under review, and the hashes they saw
must match.

**No peer channel.** Every message is an artifact of the run, under the station id
`<master>:orch`, with its producer, a sender and a receiver, and a `derived_from` the engine
builds from everything the producing call was shown. Nothing reaches a worker, or the master, that
is not in the graph, so the closure at the end gate finds every influence.

## Budget

`magister.budget` counts an orchestration in the line's worst case (ADR 0024 rules), per
orchestration, times the runs of the master (an end-gate send-back is a full orchestration):

| Who | Calls | Largest request (bytes, one token per byte) |
|---|---|---|
| master (AI, phase 2b) | (`max_rounds` x `max_plan_attempts` + 1) x asks x (1 + repairs) | system + `max_input_bytes` + `max_workers` x `max_result_bytes` + `max_tasks` x 1,000 + `max_tasks` x `max_task_bytes` |
| master (tool) | 0 | — |
| each worker kind | effective cap x asks x (1 + repairs); the sum over kinds at most `max_tasks` x the dearest kind | system + `max_task_bytes` + `max_attachment_bytes` |
| supervisor | waves x asks x (1 + repairs) | system + `max_workers` x (`max_task_bytes` + `max_result_bytes`) |

Waves are `max_rounds`, or `max_rounds` x `max_plan_attempts` with a results gate (a rejected
wave is planned again in the same round), never more than `max_tasks`. System message sizes come
from the pack (`kind_system_bytes`, keys `<master>` and `<master>.<kind>`).
`orchestration_table(line, adapter, master)` returns the bounds table and the worst case of one
orchestration; `station_bounds(...)` adds one entry per AI kind (`<master>.<kind>`), the table
`Engine.start(station_bounds=)` needs for a real model.

`max_input_bytes` is the master's **per-run input bound**: the master's inputs and the run's
initial data, as canonical JSON. A run with more fails before the master is called. The master's
largest request is then known before the run. Run inputs from uploaded documents (a later ADR)
plug in by checking against this bound, without changing the formula.

## Audit, restore, telemetry

New records are listed in [Audit](audit.md#orchestrations-adr-0025). The state is saved at every
round boundary (state format 3, migrated from format 2), and an orchestration's part is limited to
256 KiB; message contents are never in it. After a restart, a run waiting at a plan, results or
end gate is restored like any gate. A master, supervisor or worker with records after the saved
position is never run again: one `station.interrupted` per task, and the run ends. A wave whose
`orchestration.round_started` and `parallel.started` are the only later records runs again.
Metrics: `magister.orchestration.rounds` and `magister.orchestration.tasks` (by kind and outcome),
plus those of parallel steps; spans `magister.parallel <master>:r<round>`.

## The flagship line

`orchestrated_change` in the sdlc pack is a whole line built this way: the
[factory that built Magister](usecases/factory-that-built-magister.md). Try it offline with
`magister demo factory` (and `--persona rubberstamp`), or start it in the Control Room with the
simulated model: the factory floor draws each wave of workers under the master, with the
supervisor's verdict and the round and task counters; the end gate shows the closure's messages
collapsed and records those the person did not open as `unopened`.

What "opened" means: at the end gate, the Control Room shows the bundle in full and each
message collapsed; a message counts as opened when the person expands it on the page, which
records that it was shown, not that it was read. The bundle, shown in full, always counts as
opened there, so the page can record at most the 24 messages as unopened. The command-line
demo has no page: its `careful` persona declares every artifact opened and `rubberstamp`
declares none, so `rubberstamp` records 25, the bundle included.

## What it does not do (yet)

- An AI master (phase 2b, with the tighter bounds of the
  [use case](usecases/factory-that-built-magister.md)).
- A restart from the last round boundary decided by a person, instead of ending the run.
- Child runs per worker, for workers that last hours (ADR 0025, alternative 1).
