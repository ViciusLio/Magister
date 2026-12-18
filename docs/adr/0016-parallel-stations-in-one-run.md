# ADR 0016 — Parallel stations inside one run

- Status: **Accepted** (2026-12-18) by the Architect, who took all eight recommendations (see
  "Architect decisions" below). Implemented in the engine and in the DD pack (`packs/dd`); see
  "Implementation notes" for what the code settled that the text left open.
- Date: 2026-12-18
- Depends on: ADR 0002 (engine, gates, audit, budget Andon), ADR 0005 (ancestor check, deferred,
  and the evaluation's S6 fan-out bypass), ADR 0007 (live adapters, worst-case checks, provider
  ledger), ADR 0009 (gates bind what side effects act on), ADR 0010 (live lines, global cap),
  ADR 0013 (persistent run state), ADR 0019 (compatibility rules, store contracts), ADR 0020
  (visual views), ADR 0023 (per-station models), ADR 0024 (live budget from the worst case)
- Needs: a second-model review before it is accepted (it touches gates, audit and budgets;
  AGENTS.md). The author's own review is lean (see "Review" at the end).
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

## Decision (proposed)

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
   re-runs the whole group. (The worst-case count of ADR 0024, `budget.runs_per_station`,
   already counts every member then, because they all sit at or after the target.)
6. **Fingerprint.** `parallel` is left out of `fingerprint()` when unset, exactly as the model
   fields of ADR 0023, so every line written before this ADR keeps its `line_sha256` and every
   recorded chain keeps verifying against it.

Implicit parallelism (the engine finding independent stations by itself) is not proposed: it
would change the order, and so the chains, of every existing line, and the line author would no
longer say what runs together.

### 2. Execution

- When the cursor reaches the first member, the engine runs the step: it writes
  `parallel.started`, starts one **branch** per member on a bounded thread pool
  (`max_parallel`, an engine setting, default 4), waits for all of them, writes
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

### 3. Budget: reserve before you start, stop all branches at the next check

Three layers, all of which must hold:

1. **Step admission (binding, run budget).** Before `parallel.started`, the engine computes the
   step's worst case: for every AI member, asks per run x (1 + JSON repairs) x the per-call
   bound of the adapter the member is routed to (ADR 0023, the same terms as `magister.budget`,
   for one execution). It **reserves that amount against the run budget** (`run.reserved_usd`).
   If `cost_usd + reserved_usd + step worst case > budget_usd`, no branch starts: automatic
   Andon `budget_exceeded`, with `step_max_usd` in the record. All or nothing.
2. **Per call (binding, run budget).** Each call reserves its own estimate under the commit
   lock: refused if `cost_usd + in-flight estimates > budget_usd`. After the call the
   reservation is replaced by the actual cost, in the same critical section that writes
   `llm.call`. This closes the race described in the context; it also holds for any future
   concurrency in a run.
3. **Per call (binding, provider cap).** Unchanged: the adapter's ledger reserves each call's
   worst case atomically (ADR 0007), so branches are just more concurrent callers, the case
   already tested with 40 concurrent starts. At admission the engine also checks that the
   provider's remaining cap covers the first call of every branch (non-binding: other runs may
   take it meanwhile, and then layer 3 stops the call before it is sent).

Whatever the interleaving, a run never spends past its budget and a provider never past its cap.
The run's total worst case (ADR 0024) does not change: the same stations run the same number of
times; what parallelism changes is how much is in flight at once.

**Andon.** Every branch checks the run Andon, the global Andon and a **step cancel flag** before
each model call (where `_MeteredLLM` already checks) and when its handler returns. An automatic
Andon raised by one branch (budget, provider cap) sets the run Andon, so all branches stop at
their next check. A call already sent cannot be recalled: it finishes, is charged and recorded
(`llm.call`), and was covered by its reservation. Then the branch commits nothing. Two branches
that hit a budget limit at the same moment write one `andon.pulled`, not two: the automatic
Andon is set under the commit lock, and the second branch finds it already pulled.

### 4. Audit: one chain, one total order

- The chain stays **one total order** (`seq`), signed and verified exactly as today. Parallel
  work does not get a second chain.
- New record types (additive, ADR 0019; listed in `docs/audit.md` with a format version bump):
  - `parallel.started` (actor `magister`): `group`, `stations` (in line order), `max_parallel`,
    `step_max_usd` when a model is real;
  - `parallel.joined` (actor `magister`): `group`, `outcome` (`completed`, `failed`,
    `stopped`), `finished`, `cancelled` (station ids);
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
- If ADR 0005 is ever revisited with `attests`, its per-path rule (0005.8) must treat the paths
  through every branch; that is already how it is specified.

### 7. Persistence and restart during a parallel step (ADR 0013)

- The saved state gains, only while a step is running or stopped inside a step,
  `parallel: {group, executing: [...], finished: [...]}` (the plain `executing` field stays
  `null` then). `finished` is what lets a released Andon re-run only the unfinished members
  (section 8), also after a restart. It is saved before
  `parallel.started` (all members marked executing, the "saved before the first record" rule),
  after each branch finishes (by the coordinating thread) and at the join.
- **Restart during a step:** today's rule applies per branch. A branch that has a
  `station.started` after the saved position and was not finished was executing; it is **never
  re-run**, and the run is ended, failed, with `interrupted` listing every such branch (kind,
  side effect, attempt). Calls those branches made are in the chain (`llm.call`) and counted in
  the closing record's cost.
- Restore's list of record types it can explain gains the three new types.

### 8. Failure of one branch

- **A branch fails** (handler error, model error, no artifacts): its `station.failed` is
  written; the step cancel flag is set; siblings stop at their next check and write
  `station.cancelled` (`sibling_failed:<id>`); siblings that already finished keep their
  released artifacts. `parallel.joined` says `failed` and the run ends `failed`, as a failing
  station ends it today. **Fail fast** is the proposed default because a gate after the step
  would otherwise review an incomplete set without knowing it.
- **A branch is refused** (`GateViolation`, an integrity error): `gate.violation`, then the same
  as a failure.
- **A branch is stopped** (any Andon): every branch stops at its next check; `parallel.joined`
  says `stopped`; the run is `STOPPED` and the cursor stays on the group. When the Andon is
  released, **only the members that did not finish run again** (their attempt counter grows),
  like a sequential line, where stations finished before an Andon are not run again.
- A rejection at a later gate routed to the group re-runs all members (rule 5), and **every
  member gets the reviewer's note** in its `feedback` (each must know why it runs again; this
  text first gave it only to the target member, see "Implementation notes").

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

## Questions for the Architect

Each with the author's recommendation.

1. **Opt-in groups (`parallel: <name>`) rather than implicit parallelism?**
   Recommendation: yes, opt-in groups. Existing lines and chains do not change, and the line
   author says what runs together.
2. **Members limited to side-effect `read` in the first version?**
   Recommendation: yes. A `write`/`external` tool in a group could leave a half-done external
   effect when a sibling fails; lift it later with its own analysis if a line needs it.
3. **Fail fast when one branch fails (the run fails, siblings are cancelled)?**
   Recommendation: yes. The alternative (continue with the survivors and tell the gate) is a
   new kind of partial result for the human to judge; it can come later as an explicit
   per-group option.
4. **Binding all-or-nothing reservation against the run budget at step admission, and a
   non-binding check against the provider cap?**
   Recommendation: yes. A binding wave reservation in the provider ledger needs a new adapter
   API and would hold shared cap away from other runs; the per-call atomic reservation already
   guarantees the cap.
5. **Deterministic round-robin scheduler for simulated runs, real order for live runs?**
   Recommendation: yes. Golden chains stay reproducible and rehearsals still show interleaving.
6. **On restart, end the run if any branch was interrupted (ADR 0013 unchanged)?**
   Recommendation: yes for now. Re-running interrupted `read` AI branches would be safe but
   spends money twice without a person deciding it.
7. **Static groups first, dynamic fan-out after them?**
   Recommendation: yes. The "later" is now
   [ADR 0025](0025-orchestrated-lines-master-and-workers.md) (orchestrated lines: a master
   dispatching to workers within declared `max_workers`, `max_rounds` and `max_tasks`), which
   builds on this ADR and replaces the `max_branches` idea above.
8. **Which use case to build first?**
   Recommendation: the multi-reviewer due diligence in
   [usecases/parallel-agents.md](../usecases/parallel-agents.md): three fixed reviewers fit
   static groups, mix model tiers, and end at a human gate.

## Review

Lean self-review by the authoring model (Opus 5.5), 2026-12-18, against the code on `main`
(`engine.py`, `line.py`, `budget.py`, `restore.py`, `audit.py`, `simulation.py`,
`live/ledger.py`). Checked: the sequential loop, the non-reserving run budget check, the
per-call ledger reservation, the restore rule for an executing station, the per-station script
cursor of the simulator, the fingerprint omission of unset fields. **Not yet reviewed by a
second model**, as AGENTS.md requires for gate, audit and budget designs: that review is due
before the Architect decides.

## Architect decisions (2026-12-18)

The Architect accepted the eight recommendations:

1. opt-in groups (`parallel: <name>`), no implicit parallelism;
2. members limited to side-effect `read`;
3. fail fast: a failing branch cancels the others and fails the run;
4. an all-or-nothing reservation of the step's worst case against the run budget, a check (that
   holds no reservation) against the provider cap, and the per-call atomic reservations kept;
5. a deterministic round-robin schedule for simulated runs, the real order for live runs;
6. on restart, a run with an interrupted branch ends (ADR 0013 unchanged);
7. static groups first; dynamic fan-out comes with the orchestrated-lines ADR (0025);
8. the multi-reviewer due diligence first (`packs/dd`).

## Implementation notes

What the code settled that the text above left open (engine `src/magister/engine.py`, line
`src/magister/line.py`, restore `src/magister/restore.py`):

- **Note to every member.** A rejection whose `on_reject` is the first member of a group gives
  the note to every member (section 8 now says so). Sequential lines are unchanged.
- **Admission terms.** The step's worst case is `branch_calls x per-call bound` for each AI
  member, the bound asked of the member's own routed adapter for a prompt of
  `branch_prompt_bytes`. Both are arguments of `Engine.start` (defaults 2 and 0), saved with the
  run state; the Control Room passes the live line's own terms (`live_asks_per_run x (1 +
  live_json_repairs)`, `live_prompt_bytes`), the same as its run budget (ADR 0024), and so does
  `magister demo dd --live`. A run with a simulated model skips admission (no money is at
  stake; its per-call check still applies). When the provider's remaining cap cannot cover the
  first call of every branch, no branch starts either (automatic Andon
  `provider_budget_exceeded` with `step_first_calls_usd`): the check holds no reservation.
- **Per-call reservation** is in every run, not only in steps: `Run.in_flight_usd`, checked and
  reserved under the run's commit lock, replaced by the charge where `llm.call` is written. In a
  sequential run nothing is in flight at a check, so records and chains keep their bytes; an
  `andon.pulled` gains `in_flight_usd` only when something was in flight.
- **Threads.** One daemon thread per branch, at most `max_parallel` (engine setting, default 4)
  running at once. The coordinating thread keeps `run.lock`; branches write under `run.commit`.
- **Deterministic turns** pass at three points: after `station.started`, before each model call,
  and before the branch commits its artifacts. The rehearsal chain of `tests/test_parallel.py`
  and the DD pack's three demo chains are pinned.
- **Record fields added** beyond section 4: `parallel.started.already_finished` (a step resumed
  after an Andon), `parallel.joined.not_started` (members that never began: no
  `station.started` and no `station.cancelled`), `station.cancelled.attempt` and `parallel`,
  and `parallel` on `station.failed`, `gate.violation` and `station.interrupted` written by a
  branch. All are written only for group members.
- **Restore.** The saved `parallel` state lists, for each executing member, the attempt its
  `station.started` will carry. A member whose record with that attempt is in the chain was
  interrupted; members that never started may run after a manager releases the restart Andon.
- **A crash in a branch** (a BaseException) stops the other branches at their next check without
  writing anything, and the engine re-raises it without saving, like a crash in a station.
- **Second-model review** of the implementation: requested; its findings are applied before
  merge.
