# ADR 0016 — Parallel stations inside one run

- Status: **Accepted** (2026-12-18) by the Architect ("ok alle raccomandazioni"), questions 1 to 8
  and, after the second-model review, questions 9 to 13; see "Architect decisions". Proposed
  2026-12-18. Implemented in [#60](https://github.com/ViciusLio/Magister/pull/60) (in review);
  see "Implementation notes".
- Date: 2026-12-18
- Depends on: ADR 0002 (engine, gates, audit, budget Andon), ADR 0005 (ancestor check, deferred,
  and the evaluation's S6 fan-out bypass), ADR 0007 (live adapters, worst-case checks, provider
  ledger), ADR 0009 (gates bind what side effects act on), ADR 0010 (live lines, global cap),
  ADR 0013 (persistent run state), ADR 0019 (compatibility rules, store contracts), ADR 0020
  (visual views), ADR 0023 (per-station models), ADR 0024 (live budget from the worst case)
- Review: second-model review of 2026-12-18 (accept with changes: 1 blocking, 6 should-fix,
  5 nits), all applied in this version; see "Review" at the end.
- Use case: [Parallel agents: multi-reviewer due diligence](../usecases/parallel-agents.md)
- Followed by: [ADR 0025](0025-orchestrated-lines-master-and-workers.md), orchestrated lines
  (dynamic fan-out under a master), which builds on this ADR

## Context

The Architect saw the demo and said it looks like "a chain of approvals with one model": where
is the agent factory, and where are agents working in parallel?

What the code does today (checked in `src/magister/engine.py`, 2026-12-18):

- **One run executes its stations one after the other.** `Engine._advance_locked` reads
  `run.line.stations[run.cursor]`, executes it (`_execute`), then `run.cursor += 1`. The whole
  loop runs inside `Engine.advance`, which holds `run.lock` (an `RLock`) for the run. A gate
  breaks the loop (`AWAITING_GATE`); `decide` moves the cursor and calls `advance` again.
- **Concurrency exists only across runs.** Each run has its own lock and chain. The provider
  spend ledger reserves every call's worst case atomically (`live/ledger.py`, ADR 0007), and the
  provider cap held with 40 concurrent starts (ADR 0010).
- **The run budget check is not a reservation.** `_MeteredLLM._check_budget` stops a call when
  `run.cost_usd + estimate > run.budget_usd`, and `run.cost_usd` grows only after the call
  returns. That is correct while one station runs at a time. With two calls of the same run in
  flight, both could pass the check and together overshoot. **Any parallelism inside a run must
  change this first.**
- The line is an ordered list. `inputs` must name earlier, non-gate stations; a reader may not
  sit before the gate that approves what it reads; the side-effect check walks all ancestors
  (`LineDef._check_side_effects`). The inputs already form a DAG; the list order is a
  topological order the author chose.
- Several stations can already be independent: in a due-diligence line, three reviewers that
  each read only the intake never read each other. Today they still run one after another, and
  the run takes the sum of their times.

A "factory floor" view in the Control Room (another session) will show parallelism *across*
runs from existing data. This ADR is about true parallelism *inside* one run.

## Decision

### 1. Opt-in parallel groups; the DAG decides what may run together

A station may name a **parallel group**:

```yaml
  - id: legal_review
    kind: agent
    handler: dd.legal_review
    inputs: [intake]
    parallel: reviews
  - id: financial_review
    kind: agent
    handler: dd.financial_review
    inputs: [intake, ratios]
    parallel: reviews
```

Consecutive stations with the same `parallel` value form one **parallel step**. The engine runs
its members at the same time and continues past the step only when all have finished (the
**join**). Nothing runs in parallel unless the line says so: existing lines keep their exact
behaviour and chains.

Load-time rules (in `LineDef`, refused with `LineDefinitionError`):

1. A group has at least two members and its members are **contiguous** in the list.
2. **No gate in a group.** Gates stay sequential barriers: the step before a gate joins before
   the gate opens, and nothing after a gate starts until a human decides.
3. **No member reads another member** (`inputs`), so every member's inputs are released or
   approved before the step starts. The DAG therefore allows them to run together: their inputs
   are all available and they do not depend on each other.
4. **Members are side-effect `read` in this version.** AI stations already are; a tool with
   `write` or `external` may not be in a group. A failed sibling then never leaves a half-done
   external effect, and ADR 0009 (a gate binds what side effects act on) needs no change.
5. A gate whose `on_reject` points into a group must point to the **first member**: a rejection
   re-runs the whole group, and the rejection note goes to **every member whose artifact the gate
   reviewed** (question 10). (The worst-case count of ADR 0024, `budget.runs_per_station`,
   already counts every member then, because they all sit at or after the target; a test pins
   `runs_per_station` for a group.)
6. **Handlers must be registered as parallel-safe** (question 11). A member's handler is
   registered with `parallel_safe=True`; `Engine.start` refuses a line whose group member has a
   handler that is not. The contract: the handler uses only its `StationContext` (its own copies
   of inputs and initial data, its own `ctx.llm`), keeps no mutable state shared with other
   calls unless it locks it itself, and does not rely on the calling thread (thread-locals,
   signal handlers, the working directory). Tested with a fake real adapter and the scheduler
   off, so real interleavings are exercised.
7. **`max_parallel`** (question 13): how many members run at once, default 4, settable per line
   (`max_parallel:` on the line, left out of the fingerprint when unset). A larger group runs in
   batches, in line order, inside the same step reservation (section 3).
8. **Fingerprint.** `parallel` is left out of `fingerprint()` when unset, exactly as the model
   fields of ADR 0023, so every line written before this ADR keeps its `line_sha256` and every
   recorded chain keeps verifying against it.

Implicit parallelism (the engine finding independent stations by itself) is not proposed: it
would change the order, and so the chains, of every existing line, and the line author would no
longer say what runs together.

### 2. Execution

- When the cursor reaches the first member, the engine runs the step: it writes
  `parallel.started`, starts one **branch** per member on a bounded thread pool
  (`max_parallel`, rule 7), waits for all of them, writes
  `parallel.joined`, and moves the cursor past the group.
- The coordinating thread keeps `run.lock` for the whole step, as today. Branch threads never
  take it. `pull_andon` from the Control Room therefore finds the run busy and the branches stop
  at their next check, which is the documented behaviour today for one running station.
- Each branch gets its **own deep copy** of the initial data and of its inputs. Today
  `_collect_inputs` passes the artifact payload objects themselves; with threads a handler that
  mutated one would change what a sibling reads. (The `intact()` checks would catch it, but
  late and as a race.)
- Shared run state that branches touch (`cost_usd`, the new reservations, `executions`, the
  artifact store, the denial table) goes through one **run commit lock**, separate from
  `run.lock`. The audit log already has its own lock (`AuditLog._lock`), which keeps `seq`
  allocation gapless.
- OpenTelemetry: one `magister.parallel <group>` span with a child `magister.station <id>` span
  per branch; the context is copied into each worker thread (`contextvars.copy_context`). New
  metrics: `magister.parallel.steps` (counter, by line and outcome), `magister.parallel.branches`
  (gauge of branches running) and the step's wall time (histogram), documented in
  `docs/observability.md`.

### 3. Budget: one reserved share per member, stop all branches at the next check

**Where the bounds come from** (question 9). `Engine.start` takes a **per-station worst-case
table**: for each AI station, its per-call bound and its calls per execution (asks x (1 + JSON
repairs)), computed by the host from the pack's `LineSpec` with the adapter each station is
routed to (ADR 0023, ADR 0024; the CLI, `magister serve` and `deploy/` all have it). The table is
recorded in `run.started` (only for lines with a group, so other chains keep their bytes). A
simulated run without a table uses the simulator's own bounds. **A live run of a line with a
group and no table is refused** before any record.

**Per-member shares** (the design for question 4):

1. **Step admission (binding, all or nothing).** Before `parallel.started`, the engine computes
   one **share** per AI member: that member's worst case for one execution, from the table. It
   reserves the sum in `run.reserved_usd`, under the commit lock. If
   `cost_usd + reserved_usd + sum of shares > budget_usd`, no branch starts: automatic Andon
   `budget_exceeded`, with `step_max_usd` in the record. Tool members have a share of 0.
2. **Per call (binding, against the member's own share only).** A call of branch *m* is checked
   against *m*'s **remaining share** (its share minus what *m* has already been charged), never
   against "budget minus everything in flight", so nothing is counted twice. It is refused
   (automatic Andon `budget_exceeded`) if its estimate exceeds the remaining share. The engine
   passes `max_cost_usd` = *m*'s remaining share to `complete_bounded` (today `engine.py:258`
   passes the run's budget left). A branch is sequential code, so it has at most one call in
   flight.
3. **Release on every exit.** `_MeteredLLM.complete` (`engine.py:237-317`) charges the call and
   updates the share in a `try/finally` that covers every exit: success; `ModelCallError` (its
   `charged_usd` is charged); the disguised-answer error; a failed `_append_call` (the billed
   cost is charged); `LineStopped`; and the provider-cap refusal. When the branch ends, however
   it ends, its unused share is released from `run.reserved_usd` in the branch runner's own
   `finally`.
4. **Per call (binding, provider cap).** Unchanged: the adapter's ledger reserves each call's
   worst case atomically (ADR 0007), so branches are just more concurrent callers, the case
   already tested with 40 concurrent starts. At admission the engine also checks that the
   provider's remaining cap covers the first call of every branch (non-binding: other runs may
   take it meanwhile, and then this layer stops the call before it is sent).

Sequential stations keep today's check unchanged (`run.reserved_usd` is 0 outside a step), so
the chains of lines without groups do not change.

What this guarantees: **the engine never starts a call whose worst case does not fit** in the
member's share, hence in the run budget, nor in the provider cap. The overrun bound for a
provider that charges more than its own estimate (`estimate_exceeded`, ADR 0007) is unchanged:
that call is charged in full, the share goes negative, and the branch's next call is refused.
The run's total worst case (ADR 0024) does not change: the same stations run the same number of
times; what parallelism changes is how much is reserved at once.

**`allow_low_budget`** (ADR 0024). With a run budget below the line's worst case, step admission
is where the run stops if the step's shares do not fit: the Andon is pulled before any member
starts, the record says by how much (`step_max_usd`, `spent_usd`, `budget_usd`), and a Manager's
release with `extra_budget_usd` lets the step start. A step is never started partly.

**Andon, idempotent.** Every branch checks the run Andon, the global Andon and a **step cancel
flag** before each model call (where `_MeteredLLM` already checks) and when its handler returns.
Setting `run.andon` and writing its `andon.pulled` happen together under the commit lock, for
automatic, manual and global pulls alike: if the run Andon is already pulled, an automatic pull
writes nothing (two branches hitting a limit at once give one record), and a manual or global
pull is recorded (who pulled, and why) but does not replace the first reason. `andon.pulled` gets
no new fields on sequential lines. A call already sent cannot be recalled: it finishes, is charged
and recorded (`llm.call`), and was covered by its share. Then the branch commits nothing.
A member **queued** behind `max_parallel` that has not started when the Andon is pulled never
starts: it has no `station.started`, `parallel.joined` lists it under `not_started`, and it runs
when the Andon is released.

### 4. Audit: one chain, one total order

- The chain stays **one total order** (`seq`), signed and verified exactly as today. Parallel
  work does not get a second chain.
- New record types (additive, ADR 0019; listed in `docs/audit.md` with a format version bump):
  - `parallel.started` (actor `magister`): `group`, `stations` (in line order), `max_parallel`,
    `shares_usd` (per member) when a model is real;
  - `parallel.joined` (actor `magister`): `group`, `outcome` (`completed`, `failed`,
    `stopped`, `interrupted_before_start`), `finished`, `cancelled`, `not_started` (station ids),
    and `failed` (the id of the branch that failed or was refused, when there is one);
  - `station.cancelled` (actor `agent:<id>` or `tool:<id>`): `station`, `reason`
    (`sibling_failed:<id>`, `andon`).
- A branch's start and end are its existing `station.started` and `station.finished`, which
  gain `parallel: <group>` only for group members (so other chains keep their bytes).
- **Interleaving.** Records of different branches interleave in the order the engine wrote them
  (for example `station.started legal`, `station.started financial`, `llm.call legal`,
  `llm.call technical`, ...). Each `llm.call` already names its `station`, so attribution never
  depends on position. Records of one branch keep their own order.
- **Visual rebuild (ADR 0020).** A view reads the stations between `parallel.started` and
  `parallel.joined` as lanes; each lane runs from its `station.started` timestamp to its
  `station.finished` (or `station.cancelled`), with `llm.call` ticks by `station`. Overlapping
  intervals, not `seq`, are what show the work as parallel. The "factory floor" view lights one
  card per running lane.
- FinOps (`magister costs`) attributes by `station` and needs no change; a step's wall time is
  read from the two step records.

### 5. Determinism of the simulated model

`SimulatedLLM` keeps one script cursor per station, so each branch gets the same answers in any
order. What would vary is the **order of records** and the timestamps of `SimClock` (one step
per reading), and so the chain head. Golden chains need a defined order:

- In a run with a simulated model the engine uses a **deterministic scheduler**: branches take
  turns, round-robin in line order, at fixed points (start, before each model call, end). Only
  the branch that holds the turn runs; the others wait. The resulting interleaving is a pure
  function of the line and the script, so the chain head is reproducible, and the chain still
  shows real interleaving (the simulated rehearsal looks like the live run, not like a
  sequential one).
- With a real model, records are written in the order things happen. That order is not
  reproducible and does not need to be: the chain records what happened.
- Tests that need determinism with a fake real adapter can ask for the scheduler explicitly
  (engine option `deterministic_parallel=True`); the default follows `model_simulated`.
- The turn is released in a `finally` (a branch that raises always passes it on), and waiting
  for the turn has a timeout: a branch that keeps it too long fails the step with a clear error
  instead of hanging the run. The order is defined **within one process**; that is all golden
  chains need, since one engine runs a run.

### 6. Separation of duties and the ancestor checks still hold

- **Gate decisions are untouched.** A group never contains a gate, so a gate opens only after
  the join, `decide` still needs `AWAITING_GATE` and the run lock, and there is still at most one
  pending gate per run. The person who started the run still cannot approve it; an agent still
  cannot decide; an editor still cannot approve their own edit.
- **Branch identities are distinct agents** (`agent:legal_review`, ...), as for any station. A
  branch has no permission a sequential station lacks.
- **The ancestor / side-effect check is static and parallelism adds no edge.** It walks the
  `inputs` graph, which a group does not change: members read only stations before the group.
  So the rule "every AI artifact in the ancestry of a `write`/`external` station has been
  approved at an earlier gate" (ADR 0005, as corrected) holds unchanged.
- **The S6 fan-out bypass cannot appear.** S6 is a risk of a *coverage* rule (a gate vouching for
  an upstream station) that would be checked per station instead of per path. Magister has no
  coverage rule (ADR 0005 is deferred): the check is strict and transitive, every AI ancestor is
  checked on its own. A fan-out (one intake read by three branches, three branches read by one
  report tool) creates more paths, but every AI station on any of them must be reviewed by an
  earlier gate, or the line does not load. Test to add: a line where one branch's unreviewed AI
  output reaches a `write` tool after the join is refused, also when a sibling branch is
  reviewed.
- **No branch reads a proposed artifact.** Members cannot read each other (rule 3), so the
  proposed output of one branch (reviewed by the gate after the step) is never an input of a
  sibling. Every branch still runs the runtime checks of `_collect_inputs` (status consumable,
  content intact) on its own inputs.
  *Amended by [ADR 0027](0027-automatic-evaluator-before-the-gate.md) (2026-12-18):* the one
  exception is a member's own evaluator. A `check` handler of an evaluated member is shown that
  member's proposed attempt (`EvaluationContext.attempt`), inside the same branch, before the
  gate. It is not a sibling and it produces only an advisory `verdict` that no station can
  consume. Handlers, siblings included, still never read a proposed artifact.
- If ADR 0005 is ever revisited with `attests`, its per-path rule (0005.8) must treat the paths
  through every branch; that is already how it is specified.

### 7. Persistence and restart during a parallel step (ADR 0013)

- **State format bump** (question 12). The saved document gets a format version; the new format
  adds, only while a step is running or stopped inside a step,
  `parallel: {group, executing: [...], finished: [...], not_started: [...], shares_usd: {...}}`
  (the plain `executing` field stays `null` then). Restore reads both formats: a migration step
  turns an old document (no version, `executing` a station id or `null`) into the new shape, and
  a test opens a document written by the previous release (ADR 0019). `finished` is what lets a
  released Andon re-run only the unfinished members (section 8), also after a restart.
- **Consistent snapshots.** The state is saved before `parallel.started` (all members marked
  executing: the "saved before the first record" rule), after each branch finishes, and at the
  join. Each save is taken by the coordinating thread **under the commit lock**, so branches are
  quiesced at a commit point: the document and the chain position it names describe the same
  moment (no branch is half-way through charging a call or adding an artifact).
- **Restore is parallel-aware.** The new record types are **not** added to `NEUTRAL_TYPES` (types
  restore ignores): restore explains the records after the saved position step by step.
  - Only `parallel.started` after the saved position (no `station.started`, no `llm.call`): the
    crash happened before any branch started, nothing was spent, and the step is **safe to run
    again**. Restore writes `parallel.joined` with outcome `interrupted_before_start` and the run
    continues at the group.
  - Any member with records after the saved position (a `station.started`, an `llm.call`, even a
    `station.finished` the saved state does not list) is treated as **interrupted**: it is never
    re-run, because the saved state does not hold its artifacts and its calls may have been
    billed. Restore writes one `station.interrupted` per such member, with the shape restore
    already uses (`station`, `kind`, `side_effect`, `attempt`) plus `parallel: <group>`, then ends
    the run, failed. The calls those branches made are in the chain and counted in the closing
    record's cost.
  - Members listed as finished in the saved state keep their artifacts (only relevant when the
    run was stopped by an Andon inside the step).

### 8. Failure of one branch

- **A branch fails** (handler error, model error, no artifacts): its `station.failed` is
  written; the step cancel flag is set; siblings stop at their next check and write
  `station.cancelled` (`sibling_failed:<id>`); queued members never start; siblings that already
  finished keep their released artifacts. `parallel.joined` says `failed` and names the branch
  (`failed: <id>`), and the run ends `failed`, as a failing
  station ends it today. **Fail fast** is the default because a gate after the step
  would otherwise review an incomplete set without knowing it.
- **A branch is refused** (`GateViolation`, an integrity error): `gate.violation`, then the same
  as a failure.
- **A branch is stopped** (any Andon): every branch stops at its next check; `parallel.joined`
  says `stopped`; the run is `STOPPED` and the cursor stays on the group. When the Andon is
  released, **only the members that did not finish run again** (their attempt counter grows),
  like a sequential line, where stations finished before an Andon are not run again.
- A rejection at a later gate routed to the group re-runs all members (rule 5), and the
  reviewer's note goes to every member whose artifact the gate reviewed (question 10). Letting a
  gate name specific members to re-run is left for later.

## Alternatives considered

1. **Keep runs sequential and show parallelism only across runs** (the factory-floor view of
   many runs). No engine risk and already true. Rejected as the only answer: it does not show
   several agents working on one case, which is what the Architect asked. It stays the first
   thing the factory-floor view shows, and needs nothing from this ADR.
2. **Parallelism only in tools.** Deterministic code with no model has no budget race, but it
   shows no agents working, so it does not answer the question; tools are rarely the slow part.
3. **A full async engine** (`asyncio` everywhere: engine, adapters, stores, server). The right
   shape for thousands of concurrent calls, but it rewrites the engine and every adapter and
   store under contract, and puts the guarantees of ADR 0002/0007/0013 back to zero. Rejected
   for the beta; threads are enough for a handful of I/O-bound branches per run.
4. **One child run per branch** (each branch its own chain, the parent joins the child heads).
   Each chain stays strictly sequential and deterministic, and it reuses the cross-run
   concurrency already tested. Rejected for now: the evidence of one case is spread over several
   chains, budget and provenance must be split and summed across them, and gates and separation
   of duties would have to be defined across runs. Worth revisiting for dynamic fan-out.
5. **Dynamic fan-out** (one branch per input item, N known only at run time, e.g. one analyst per
   branch file). Deferred: the worst case is then data-dependent, so ADR 0024's "budget from
   the line" would need a declared bound (`max_branches`) and the line fingerprint would not say
   how many agents ran. Static groups come first; dynamic fan-out is now designed, with declared
   bounds and a master that dispatches, in
   [ADR 0025](0025-orchestrated-lines-master-and-workers.md) (Proposed, 2026-12-18).
6. **Commit all branches' records at the join, in line order** (no interleaving in the chain).
   Deterministic without a scheduler, but a billed call would sit outside the chain until the
   join (a crash would lose it, against review 2026-12-04, item 1) and the chain would not
   show what really ran at the same time. Rejected.

## Consequences

- **Performance.** A step takes as long as its slowest branch instead of the sum. With three
  reviewers of 20-40 s each on a real model, the step goes from about 90 s to about 40 s.
  Threads are adequate (model calls are I/O); the simulator gains nothing (it is already fast).
  More concurrent calls reach provider rate limits sooner; `max_parallel` bounds it per run, the
  provider cap and the adapters' retries stay as they are.
- **Store contracts (ADR 0019).** The audit-store contract already refuses a duplicate, a gap or
  a reordering of `seq`; one `AuditLog` per run serialises allocation in-process. New contract cases, run on
  memory, SQLite and Postgres in `store-contracts.yml`: N threads appending through one log give
  one gapless, verifying chain; concurrent `RunStateStore.put` of the same run never leaves a
  torn or older document when the writer with the newer chain position wins. The spend `Ledger`
  contract is unchanged (it is already concurrent).
- **Compatibility.** Lines without `parallel` keep their fingerprints, order and chains byte for
  byte (a test pins the reference chain heads quoted in the docs). New record types and the
  optional field on `station.started` are additive (ADR 0019); `docs/audit.md` lists them.
- **Restore.** Ends more runs on restart (any interrupted branch ends the run), consistent with
  ADR 0013's fail-closed rule.
- **Effort (estimate, not a commitment).** Line schema and validator: small. Step executor,
  commit lock, deterministic scheduler, cancellation: large (the risky part). Run-budget
  reservations: medium. Persistence and restore: medium. Audit types, docs, FinOps and visual
  rebuild: medium. Tests (validator, race tests for the budget, Andon during a step, restore
  mid-step, golden chains, contract cases): large. Roughly two to three weeks of agent work plus
  the second-model review; the use case's pack line and scripts on top.
- **AI Act.** Record-keeping (Art. 12) and human oversight (Art. 14) are unchanged in kind: one
  chain, every call recorded, the human gate after the join. To be confirmed by legal review,
  like every mapping in `docs/ai-act.md`.

## Architect decisions

Questions 1 to 8 were decided on 2026-12-18 ("ok alle raccomandazioni"), subject to the
second-model review; questions 9 to 13 came from that review and were decided the same day, with
the recommendations as written. Every recommendation is accepted; the decision is recorded under
each question.

1. **Opt-in groups (`parallel: <name>`) rather than implicit parallelism?**
   Recommendation: yes, opt-in groups. Existing lines and chains do not change, and the line
   author says what runs together.
   **Decision: accepted.**
2. **Members limited to side-effect `read` in the first version?**
   Recommendation: yes. A `write`/`external` tool in a group could leave a half-done external
   effect when a sibling fails; lift it later with its own analysis if a line needs it.
   **Decision: accepted.**
3. **Fail fast when one branch fails (the run fails, siblings are cancelled)?**
   Recommendation: yes. The alternative (continue with the survivors and tell the gate) is a
   new kind of partial result for the human to judge; it can come later as an explicit
   per-group option.
   **Decision: accepted.**
4. **Binding all-or-nothing reservation against the run budget at step admission, and a
   non-binding check against the provider cap?**
   Recommendation: yes. A binding wave reservation in the provider ledger needs a new adapter
   API and would hold shared cap away from other runs; the per-call atomic reservation already
   guarantees the cap.
   **Decision: accepted, with the per-member-share design of section 3** (the review's blocking
   finding B1: one share per member, each call checked only against its member's remaining
   share, `max_cost_usd` = that share, released in a `finally` on every exit).
5. **Deterministic round-robin scheduler for simulated runs, real order for live runs?**
   Recommendation: yes. Golden chains stay reproducible and rehearsals still show interleaving.
   **Decision: accepted.**
6. **On restart, end the run if any branch was interrupted (ADR 0013 unchanged)?**
   Recommendation: yes for now. Re-running interrupted `read` AI branches would be safe but
   spends money twice without a person deciding it.
   **Decision: accepted** (with the one safe exception of section 7: a crash after
   `parallel.started` and before any branch started re-runs the step).
7. **Static groups first, dynamic fan-out after them?**
   Recommendation: yes.
   **Decision: accepted. Dynamic fan-out is not deferred indefinitely:** it is designed now in
   [ADR 0025](0025-orchestrated-lines-master-and-workers.md) (orchestrated lines: a master
   dispatching to workers within declared `max_workers`, `max_rounds` and `max_tasks`), which
   builds on this ADR and replaces the `max_branches` idea above. This ADR's static groups are
   **phase 1**.
8. **Which use case to build first?**
   Recommendation: the multi-reviewer due diligence in
   [usecases/parallel-agents.md](../usecases/parallel-agents.md): three fixed reviewers fit
   static groups, mix model tiers, and end at a human gate.
   **Decision: accepted.** The owner also set the live demo budget at up to $3 a run; the use
   case uses it (large-tier legal and financial reviewers, a realistic dossier within the intake
   limit).
9. **Where do the per-member bounds come from?**
   Recommendation: `Engine.start` takes a per-station worst-case table computed by the host from
   the `LineSpec` (CLI, serve, deploy) and records it in `run.started`; simulated runs without
   it use the simulator's bounds; a live run without the table is refused.
   **Decision: accepted.**
10. **Who gets the rejection note when a gate sends work back to a group?**
    Recommendation: every member whose artifact the gate reviewed; letting the gate name
    specific target members comes later.
    **Decision: accepted.**
11. **How is a handler known to be safe to run in a thread?**
    Recommendation: it must be registered `parallel_safe=True` to be a group member, and the
    engine refuses otherwise; tested with a fake real adapter.
    **Decision: accepted.**
12. **How does the saved state change?**
    Recommendation: bump the state format, with a migration step for the old format.
    **Decision: accepted.**
13. **How many members run at once?**
    Recommendation: `max_parallel` defaults to 4 and can be set per line; larger groups run in
    batches inside the same step reservation.
    **Decision: accepted.**

## Implementation notes

What the code settled that the text above left open (engine `src/magister/engine.py`, line
`src/magister/line.py`, restore `src/magister/restore.py`, bounds `src/magister/budget.py`):

- **The table** (question 9) is `Engine.start(station_bounds={station: {"per_call_usd",
  "calls"}})`, computed by `magister.budget.station_bounds` from the same terms as the run budget
  (ADR 0024), with an optional per-station request size (`LineSpec.live_station_prompt_bytes`).
  Only AI stations of the line may appear; for a real model every AI member of a group must. A
  simulated run without the table reserves nothing (the simulator is not `BudgetAware`, it has
  no bounds of its own) and its calls keep the sequential check; with a table, its shares work
  as in a live run.
- **Shares.** `Run.reserved_usd` holds the unused shares of the step; each branch keeps its
  share and what it has been charged. Every charge (`llm.call`, a billed `llm.call_failed`)
  is added to the run's cost and taken from the share in one critical section; the branch
  runner gives the unused share back in its `finally`, and the join sets `reserved_usd` to 0.
  Outside a step `reserved_usd` is 0, so sequential checks and chains are unchanged.
- **The refusal of a call** that does not fit its share is an automatic Andon `budget_exceeded`
  with `share_left_usd` and `station`; a sequential refusal keeps its fields.
- **Rejection note** (question 10): to every member the gate's `reviews` lists; when a gate that
  reviewed none of them sends work back to the group (it reviewed a later station), every
  member gets the note, so no member re-runs without knowing why.
- **Parallel-safe** (question 11): `magister.parallel_safe(handler)` marks a handler (an
  attribute on the function); `Engine.start` refuses a member whose handler is not marked.
  A marked handler calls `ctx.llm` only from the thread it is called on, never from threads
  of its own (the branch's share and checks assume one caller).
- **State format 2** (question 12): the document always has `parallel` (null outside a step)
  and `station_bounds` (null without a table); the migration from format 1 adds both as null.
  The saved bounds must equal those recorded in `run.started`.
- **Restore** treats any record after the saved position whose `station` is a member, or whose
  actor is the member, as that member's: such a member was interrupted. When the only record
  after the saved position is the group's `parallel.started`, restore writes `parallel.joined`
  (`interrupted_before_start`, all members `not_started`) after `run.restored`, and the restart
  Andon a manager releases runs the step again.
- **Threads.** One daemon thread per branch; at most `max_parallel` run at once (the line's own,
  else the engine's, default 4). The coordinating thread keeps `run.lock`; branches write under
  `run.commit`, and each save takes the document under `run.commit`.
- **Deterministic turns** pass at three points: after `station.started`, before each model call,
  and before the branch commits its artifacts. Waiting for a turn times out after
  `turn_timeout_s` (engine setting, default 300 s): the waiting branch fails with a clear error
  and the step fails. The rehearsal chain of `tests/test_parallel.py` and the DD pack's three
  demo chains are pinned.
- **Record fields added** beyond section 4: `parallel.started.already_finished` (a step resumed
  after an Andon) and `station.cancelled.attempt` and `parallel`; `parallel` on
  `station.failed`, `gate.violation` and `station.interrupted` written for a member. All are
  written only for group members.
- **A crash in a branch** (a BaseException) stops the other branches at their next check without
  writing anything, and the engine re-raises it without saving, like a crash in a station.
- **Second-model review of the implementation:** requested; its findings are applied before
  merge.

## Review

- **Second-model review, 2026-12-18** (of head `d7029d8`): accept with changes; 1 blocking
  finding, 6 should-fix, 5 nits. All applied in this version:
  - B1 (blocking, budget): per-member shares, the source of the bounds (question 9), release on
    every exit, and the guarantee reworded to "never starts a call whose worst case does not
    fit; the overrun bound for providers that exceed their estimate is unchanged" (section 3).
  - S1: who gets the rejection note (rule 5, question 10). S2: snapshots under the commit lock,
    and what restore does with branch records after the saved position (section 7). S3: no new
    `NEUTRAL_TYPES`, a parallel-aware restore, the safe re-run before any branch started, the
    state-format bump (question 12), the shape of `station.interrupted` (section 7). S4: an
    idempotent Andon under the commit lock for automatic, manual and global pulls, and queued
    members that never started (section 3). S5: the handler thread-safety contract (rule 6,
    question 11). S6: the dossier intake size limit and what `check_citations` does not prove
    (in the use case).
  - Nits: N1 a test pinning `runs_per_station` for a group (rule 5); N2 the scheduler's turn in a
    `finally`, its timeout, and single-process order (section 5); N3 `parallel.joined` names the
    failed branch (section 4); N4 no new fields in `andon.pulled` on sequential lines (section 3);
    N5 how `allow_low_budget` and step admission interact (section 3).
- **Author's self-review**, 2026-12-18, by the authoring model (Opus 5.5) against the code on
  `main` (`engine.py`, `line.py`, `budget.py`, `restore.py`, `audit.py`, `simulation.py`,
  `live/ledger.py`).
