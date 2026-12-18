# Use case: the factory that built Magister (orchestrated software change)

*Italiano: [factory-that-built-magister.it.md](factory-that-built-magister.it.md)*

- Status: **design only**, for [ADR 0025](../adr/0025-orchestrated-lines-master-and-workers.md)
  (Proposed), which builds on [ADR 0016](../adr/0016-parallel-stations-in-one-run.md)
  (Accepted 2026-12-18, not implemented). Nothing here runs until the Architect accepts ADR 0025
  and the engine supports both.
- Purpose: the flagship demo. A master agent plans a software change, dispatches spec, coder,
  test and review workers that run in parallel, a supervisor checks them, and a human Architect
  decides. It is the way Magister itself was built, as a governed line.

## How Magister was built, and how the line mirrors it

| In the build of Magister (December 2026) | In the line |
|---|---|
| An orchestrator session planned the work and split it into tasks | the **master** station (an AI agent, tier `large`) returns a plan per round |
| Worker sessions (persistence, packaging, packs, views, ...) worked at the same time | **worker** tasks of declared kinds run in parallel as a **wave** |
| Workers reported back to the orchestrator | every task and result is an artifact through the master; no direct channel |
| A supervisor agent checked the workers | the **supervisor** inspector, run by the engine after every wave, advisory |
| A second model reviewed what touched gates, audit or budgets | the **reviewer** kind, which must use another model than the coder (`different_model_from`) |
| The human Architect decided | the plan gate and the **end gate**, decided by a person |
| Pull requests opened on GitHub, never merged by an agent | `open_pr` after the release gate, as in the sdlc pack |
| Sessions also shared a notes folder | **not** in the line: a peer channel would hide influence from the audit (ADR 0025, section 3) |

## The line (YAML sketch)

Proposed home: the existing **sdlc pack** (`magister-sdlc`, ADR 0011), as a second line
`orchestrated_change` next to `change_request_to_pr`. It reuses the pack's `ticket` (scope and
allowed paths from the ticket, not the model), `sandbox_test` (checks behind the separate-user
boundary of ADR 0014), `change_summary` and `open_pr`.

```yaml
name: orchestrated_change
version: 1
budget_usd: 0.25                 # simulator budget; a live run uses the worst case (ADR 0024)
separation_of_duties: true
stations:
  - id: ticket
    kind: tool
    handler: sdlc.ticket          # validated ticket, allowed paths, base hashes (ADR 0011)
    side_effect: read

  - id: master
    kind: agent
    handler: sdlc.master          # plans rounds, dispatches tasks, collects, decides
    inputs: [ticket]
    model: large
    orchestrates:
      max_workers: 4
      max_rounds: 4
      max_tasks: 10
      plan_gate: every_round
      results_gate: false
      on_worker_failure: report_to_master
      supervisor: supervisor
      workers:
        - {kind: spec_writer, station_kind: agent, handler: sdlc.spec_worker, model: large, max_tasks: 2}
        - {kind: coder, station_kind: agent, handler: sdlc.coder_worker, model: large, max_tasks: 4}
        - {kind: test_writer, station_kind: agent, handler: sdlc.test_worker, model: small, max_tasks: 2}
        - {kind: reviewer, station_kind: agent, handler: sdlc.reviewer_worker, model: review,
           max_tasks: 2, different_model_from: [coder]}
        - {kind: supervisor, station_kind: inspector, handler: sdlc.supervisor, model: small}

  - id: gate_architect             # the end gate: final change + every unapproved AI artifact
    kind: gate                     # in its derived_from closure (ADR 0025, section 5)
    reviews: [master]
    on_reject: master
    max_retries: 1

  - id: sandbox_test
    kind: tool
    handler: sdlc.sandbox_test     # runs the approved tests on the approved patch (ADR 0014)
    inputs: [ticket, master]
    side_effect: external
  - id: change_summary
    kind: tool
    handler: sdlc.change_summary
    inputs: [ticket, master, sandbox_test]
    side_effect: read
  - id: gate_release
    kind: gate
    reviews: [change_summary]
    on_reject: end
  - id: open_pr
    kind: tool
    handler: sdlc.open_pr
    inputs: [ticket, master, sandbox_test, change_summary]
    side_effect: external
```

- The tier `review` is mapped in the models config to another provider than `large`; if both
  resolve to the same model, the run is refused at start.
- Workers only read and propose. Tests are **written** by workers and **run** only by
  `sandbox_test`, after the Architect approved them: model-written code never runs before a
  person has seen it.
- `sandbox_test` and `open_pr` read `master`, which `gate_architect` reviews before them: the
  static side-effect rule holds, and the end gate's closure covers what the workers made.

## A run, round by round (the rehearsal story)

Ticket: "add CSV export to the report module", allowed paths `report/export.py`,
`report/cli.py`, `tests/test_export.py`.

| Round | Master's plan (approved at the plan gate) | Wave (parallel) | Supervisor's verdict |
|---|---|---|---|
| 1 | split the spec: export format, CLI flag | `spec_writer` x2 | specs consistent |
| 2 | code both parts, write tests for both | `coder` x2, `test_writer` x2: **four cards lit** | a test misses the empty-report case |
| 3 | review both patches (another model); a `coder` adds the empty-report test | `reviewer` x2, `coder` x1 | no open issue |
| 4 | `done`: the final change bundle | — | — |

Tasks used: 2 + 4 + 3 = 9 of 10; `coder` 3 of its 4. In round 3 the master did not ask for a
third `test_writer` task: that kind's cap (2) was used, and a plan beyond a bound is refused and
fails the run (ADR 0025, section 4; chaos story 1).

At `gate_architect` the Architect sees the final bundle and, expanded, the two specs, three
patches, two tests, two reviews and three supervisor verdicts, each with its model, cost and
hash, and the message graph (who sent what to whom). Approve: the sandbox runs the tests, the
release gate shows the summary, `open_pr` opens the pull request.

## Gates and people

- **Plan gate** every round (Validator or Architect): approve, edit or reject a plan before any
  worker runs.
- **`gate_architect`** (Architect): the whole change and everything the workers produced.
- **`gate_release`** (Validator): the test results and the summary, before the PR is opened.
- The person who opened the ticket (who starts the run) cannot approve any gate. With
  `distinct_approvers: [plan, end]` the Architect at the end gate must differ from whoever
  approved the plans (optional).
- The supervisor and the reviewers are agents: they inform, they never decide.

## Budget worst case

Illustrative per-call bounds: **large $0.10**, **review $0.10**, **small $0.005**; one ask and
one JSON repair per call (x2), as ADR 0024 counts.

| Who | Bound | Calls | Worst case |
|---|---|---|---|
| master | (4 rounds + 1 final) x 2 | 10 | $1.00 |
| `spec_writer` | 2 tasks x 2 | 4 | $0.40 |
| `coder` | 4 tasks x 2 | 8 | $0.80 |
| `test_writer` | 2 tasks x 2 | 4 | $0.02 |
| `reviewer` | 2 tasks x 2 | 4 | $0.40 |
| supervisor | 4 waves x 2 | 8 | $0.04 |
| **One orchestration** | | 38 | **$2.66** |
| **Line** (`gate_architect` may send it back once) | x 2 | 76 | **$5.32** |

- Largest wave reserved before it starts (ADR 0016): 4 tasks x 2 x $0.10 = **$0.80**.
- The sdlc pack's live limit of 1 USD per run (ADR 0024, item 5) refuses this worst case unless
  `--allow-low-budget` is set: one of the decisions for the Architect (ADR 0025, consequences).
- A normal run costs far less: the bounds count every repair and retry used.

## What the Control Room shows

A star, not a chain: the master in the centre, the round counter, the workers of the current
wave around it, every message as an arrow **through** the master.

```
 run oc-21b9  orchestrated_change   round 2/4   tasks 6/10   spent $0.21 / $5.32
 ───────────────────────────────────────────────────────────────────────────────
                       ┌────────── master (large) ──────────┐
                       │ plan r2 ✓ approved by architect    │
                       └──┬──────────┬──────────┬────────┬──┘
                    task  │    task  │    task  │   task │
            ┌─────────────▼┐ ┌───────▼──────┐ ┌─▼──────────┐ ┌▼───────────┐
            │ coder t3   ● │ │ coder t4   ● │ │ tests t5 ● │ │ tests t6 ✓ │   ← four cards
            │ large $0.04  │ │ large $0.05  │ │ small      │ │ small      │     lit at once
            └──────────────┘ └──────────────┘ └────────────┘ └────────────┘
            supervisor: waiting for the wave   ·   next: plan gate r3
```

- the master card, the round and task counters against their bounds, the budget against the
  worst case;
- one card per running worker, with kind, tier and cost; the supervisor's verdict after each
  wave;
- the message graph from the chain (`message.sent`), so the audience sees there is no side
  channel;
- the Andon turns the master and every worker red at their next check.

## Chaos stories

1. **Plan beyond bounds:** the master asks for a fifth parallel task (or a third `test_writer`
   task); the plan is refused,
   `orchestration.refused` is written, the run fails. The bound held.
2. **Worker failure, reported:** a coder's answer breaks the schema; with `report_to_master`
   the master sees a failed result and re-dispatches it in the next round (counted in
   `max_tasks`); the end gate lists the failed task.
3. **Same model:** the models config maps `review` to the same model as `large`; the run is
   refused before any record (`different_model_from`).
4. **Budget:** a cost spike in the coders' wave stops all workers and the master at their next
   check; the Manager releases with extra budget; only unfinished workers run again.

## Compared with the due diligence, and build order

| | [Due diligence](parallel-agents.md) | The factory that built Magister |
|---|---|---|
| Engine | ADR 0016 only (static group) | ADR 0016 + ADR 0025 (master, rounds, messages) |
| Agents | 3 fixed reviewers, 1 inspector | 1 master, up to 4 workers per wave, 4 kinds, a supervisor |
| Who decides the work | the line author | the master, under bounds and a plan gate |
| Worst case (illustrative) | $2.36 (live demo budget $3) | $5.32 |
| Human decisions | 2 gates | a plan gate per round, the end gate, the release gate |
| Side effects | filing a report | running tests, opening a pull request (ADR 0014 boundary) |
| Story for the audience | "three specialists at once" | "how this product was built, under governance" |

**Recommended build order:**

1. **ADR 0016 and the due diligence.** The smaller engine change carries the hard parts that
   both need: the step executor, the run-budget reservation, the deterministic scheduler,
   cancellation and the audit records. The demo is ready early and is easy to follow.
2. **ADR 0025 on top, and this flagship line** in the sdlc pack, first with a **deterministic
   tool master** (a fixed plan in code: specs, then code and tests, then reviews), which tests
   rounds, messages, bounds and the end-gate closure without an AI planner.
3. **Then the AI master** (`kind: agent`), with the plan gate on every round.

## What is not decided here

The engine semantics are in ADR 0025 and ADR 0016 and their questions to the Architect. The pack
code (prompts, schemas, scripts, Control Room views) is built only after both are accepted.
