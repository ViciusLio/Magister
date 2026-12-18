# ADR 0027 — An automatic evaluator before the gate (the adaptive evaluation loop)

- Status: **Accepted** (2026-12-18) by the Architect: all 12 recommendations accepted, with the
  second-model review's fixes applied (see "Review"). Proposed 2026-12-18. Phase 1 (the
  deterministic check) implemented 2026-12-18 (see "Implementation notes"); the AI judge is
  phase 2.
- Date: 2026-12-18
- Depends on: ADR 0002 (gates, audit), ADR 0004 (advisory AI outputs: the inspector), ADR 0013
  (persistent run state), ADR 0016 (parallel stations), ADR 0019 (compatibility rules), ADR 0023
  (per-station models), ADR 0024 (worst-case budget), ADR 0025 (orchestrated lines; its advisory
  supervisor and `different_model_from` / `different_provider_from`)
- Fits with (in progress): ADR 0025 phase 2 (tool master), ADR 0026 (run inputs, document
  triage), ADR 0028 (YAML-only lines with built-in handlers)
- Amends: **ADR 0016 section 6** ("No branch reads a proposed artifact") and **ADR
  0025 section 3** (no proposed attachment): an evaluator, and only an evaluator, is shown the
  proposed attempt of the station it evaluates (decision 6). Ordinary handlers still cannot read
  a proposed artifact.

## Context

The Architect asked on 2026-12-18 for an **adaptive evaluation loop**: agents whose work is
checked, and improved, before a person looks at it. Today the only loop is driven by people:

- A gate rejection needs a note (`engine.py:1808`), adds one to the gate's attempts, and either
  ends the run (`on_reject: end`, or the attempts are above `max_retries`) or moves the cursor
  back to `on_reject` (`engine.py:1892-1911`). The note goes to the station's `feedback`
  (`engine.py:1910`), which the handler gets as `ctx.feedback` (`engine.py:112`, `:1639`) on its
  next execution. `on_reject` and `max_retries` are gate fields (`line.py:54-55`); the target
  must be an earlier non-gate station with only `read` stations between it and the gate
  (`line.py:199-207`), and inside a parallel group it must be the first member, so the whole
  group runs again (`line.py:246-257`).
- The worst case counts those re-runs: a station runs once plus `max_retries` for every later
  gate that sends rejections to it or to an earlier station (`budget.py:46-60`).
- The **inspector** is an AI station whose output is advisory (`line.py:19`, `:23`; ADR 0004).
  It runs as a station of its own, after the gate that approved what it reads: nothing may read a
  proposed artifact (`engine.py:1691`, and the load check at `line.py:215-222`). So an inspector
  can never check work *before* its gate. The due diligence works around it: each reviewer files
  its own citation report next to its review, computed in code, and `check_citations` repeats
  the check **after** `gate_reviews` and fails the run whatever people approved
  (`vendor_due_diligence.line.yaml:9-14`, `handlers.py:226-234`).

So a mechanical error (a citation to a page the dossier does not have,
`script.py:104-107`) costs a person a review and a rejection, and the run a full re-run of the
three-reviewer group. A machine could have caught it and asked for a fix before anyone looked.

What has to stay true: people decide at the gates; an agent never decides; every model call is
bounded and counted in the worst case; one tamper-evident chain records every attempt.

## Predictions written before the design (to check when it is built)

1. **The dd demo with a deterministic citation check** (decision 11): the technical reviewer's
   page-5 citation is sent back automatically before `gate_reviews` opens, and the person no
   longer rejects over a citation. The person still rejects once, over the financial review's
   missing provision (finding F4, `script.py:84-85`: a quote that is on its page, a claim that is
   still wrong, as the comment at `script.py:80` says).
   *Exit rule:* if, with the check on, the scripted run still needs a human rejection over a
   citation, the design is wrong where it sits (decision 2) and goes back to review.
2. **Lines without `evaluate` are unchanged byte for byte** (the shipped dd line included: the
   demo uses a new line, decision 11): same `line_sha256`, same golden
   chains, same worst case. *Exit rule:* any golden chain or fingerprint test that changes
   without `evaluate` in the line blocks the merge.
3. **Worst case:** with `max_auto_retries: 1` and a deterministic check on the three dd
   reviewers, the reviewers' share of the live worst case doubles (each runs at most
   2 x 2 = 4 times instead of 2), and the line's total rises by less than 2x (cross_check is
   unchanged). An AI judge adds its own calls on top.
4. **An AI judge will sometimes pass work a person then rejects**, and sometimes send back work a
   person would have approved. Neither weakens a gate (a pass leads to the same gate), but the
   first costs trust and the second costs money. *Exit rule:* in the real-provider test
   (`docs/real-provider-test.md`, at least 20 runs of one line), if the share of runs where the
   judge passed and the person then rejected is not lower than the share of human rejections
   without the judge, the AI judge stays off in every shipped line and the docs say it did not
   help there.

## Decision

### 1. What evaluates: a deterministic check, an AI judge, or both

Options:

- **(a) Deterministic check only.** A registered handler in code (`kind`-like a `tool`,
  side-effect `read`, no model). Cannot be talked into a pass, costs nothing, reproducible. Covers
  only what can be coded: citations, schemas, sizes, required fields, arithmetic.
- **(b) AI judge only.** A model with a rubric. Covers judgement (completeness, tone, whether a
  claim follows), but it is noisy, costs calls, and reads content that may carry instructions.
- **(c) Both, check first.** The check runs first; the judge runs only when the check passes
  (no money spent judging work that is mechanically broken) and sees the check's result.

**Recommendation: (c), built in two phases.** Phase 1: the deterministic `check` (the dd demo
needs nothing more). Phase 2: the AI `judge`, behind the separation rule of decision 5. A station
may declare either or both, at most one of each.

### 2. Where it sits: a station attribute, not a new station kind

Options:

- **(a) An `evaluate:` block on the evaluated station.** The loop is local to the station: the
  engine runs the station, evaluates its outputs, and either keeps them for the gate or runs the
  same station again. The cursor never moves; nothing else re-runs.
- **(b) A new station kind `evaluator`** between the station and its gate, with a send-back
  field like a gate's `on_reject`. It would have to read proposed artifacts, which the engine
  refuses for every station (`engine.py:1691`, `line.py:215-222`); it would move the cursor
  backward like a gate, re-running every station in between; and it could not sit inside a
  parallel group (members cannot read each other, `line.py:238-245`), so one member's fix would
  re-run the whole group.

**Recommendation: (a).** Syntax (sketch):

```yaml
  - id: technical_review
    kind: agent
    handler: dd.technical_review
    inputs: [intake]
    parallel: reviews
    model: large
    max_tokens: 3000
    evaluate:
      max_auto_retries: 1          # required, 1..3 (engine limit 3)
      max_attempt_bytes: 16000     # required: largest attempt shown back to the station
      check: dd.citations_check    # optional: deterministic, a registered handler
      judge:                       # optional (phase 2): an AI judge
        handler: dd.review_judge   # or a built-in prompt judge (ADR 0028)
        model: review
        max_tokens: 1500
        criteria: [every_finding_cited, severity_justified, no_unsupported_claim]
        different_provider_from: technical_review   # or different_model_from (decision 5)
```

Load-time rules (`LineDefinitionError` otherwise):

1. Only `agent` and `inspector` stations may have `evaluate` (a tool is deterministic: its
   own code can check itself).
2. **The evaluated station must be reviewed by a gate** (`LineDef.reviewing_gate`,
   `line.py:169`). The evaluator filters work on its way to a person; it never stands in for
   one. A station no gate reviews cannot be evaluated.
3. Bounds are required: `max_auto_retries` (1 to 3) and `max_attempt_bytes` (1 to 200,000
   bytes; a bound of its own, not `MAX_TOKENS_LIMIT` at `line.py:37`, which counts tokens). At
   least one of `check`, `judge`.
4. `criteria` (judge only): 1 to 12 codes matching the station id pattern. The judge answers
   per code (decision 4); the codes are fixed by the line, never by the model.
5. Not allowed on a station with `orchestrates` (ADR 0025) in this version (decision 8).
6. The block counts in the fingerprint and is left out when absent (`_OPTIONAL_FIELDS`,
   `line.py:41`), so every existing line keeps its `line_sha256` and its chains (prediction 2).

### 3. The automatic send-back count: bounded, and in the worst case

- **One counter per execution of the station.** An execution (the first, or one after a human
  rejection) runs at most `1 + max_auto_retries` attempts. A human rejection that sends work back
  starts a new execution with a fresh counter: the person's note deserves the same chance to be
  acted on. **An Andon release does not reset it**: the counter is in the run state and a
  resumed execution goes on with the attempts it has left. (Re-runs after an Andon release stay
  outside the worst case, as ADR 0024 item 3 says: only a real manager releases a live run and
  the release grants the budget it needs.)
- **Worst case (ADR 0024, core `magister.budget`).** For an evaluated station:
  `runs_per_station x (1 + max_auto_retries)` executions of its own calls, plus the judge's
  calls: `runs_per_station x (1 + max_auto_retries) x asks x (1 + repairs) x the judge's
  per-call bound`. The deterministic check costs 0. The multiplication is the honest bound: a
  human rejection and every automatic retry can both happen. `runs_per_station`
  (`budget.py:46`) is unchanged; a new `auto_attempts(line, station)` multiplies it in **both**
  `worst_case` (`budget.py:122-137`) and `max_model_calls` (`budget.py:63-65`), so the call
  count shown at startup stays honest.
- **The per-station table** (`Engine.start(station_bounds=...)`, validated at
  `engine.py:671-685`, used for parallel shares at `engine.py:1475-1478`) has one rate per
  station. It gains an optional `judge: {per_call_usd, calls}` entry for an evaluated station with
  a judge (the judge may be routed to a dearer or cheaper model), and `calls` of the station
  itself counts its attempts (`x (1 + max_auto_retries)`). Absent for every station without
  `evaluate`, so existing tables stay valid.
- **Packs state the retry prompt in their own bound.** The dd pack's `NOTE_BYTES` (4,000,
  `packs/dd/src/magister_dd/budget.py:46`) covers human notes; an evaluated station adds
  `max_attempt_bytes` plus the notes cap to its `station_prompt_bytes`.
- **Per-call bounds use the real largest prompt.** A retry's prompt is the station's own plus
  its previous attempt (at most `max_attempt_bytes`) plus the evaluation notes (at most 12 notes
  of 300 characters). The judge's prompt: its system message + the station's prompt bound +
  `max_attempt_bytes` + the rubric. The pack's `budget.py` states each, as for every station.
- **Size never skips the deterministic check.** The check runs on every attempt, whatever its
  size. An attempt above `max_attempt_bytes` is not given to the judge and not shown back to the
  station: the judge is recorded as skipped, the loop ends, and the attempt goes to the gate as
  it is, flagged `too_large_to_retry` in red on the page. It is never cut. (Otherwise a long
  answer, or an injected document, would escape evaluation by being long.)
- **Andon:** the loop checks the stop flag before each evaluation and each retry. A run budget
  check happens before every call as today (`engine.py:408-420`); a judge call that does not fit
  stops the run at the Andon (`budget_exceeded`) like any call.

### 4. The stop rule: pass/fail per criterion, plus "no improvement"; scores never steer

Options:

- **(a) A score threshold** (judge gives 0-100, retry below 80). Simple to write, but a model's
  score is uncalibrated and drifts between providers and versions; a threshold turns noise into
  control, and it is what a gaming loop optimises (decision 10).
- **(b) Pass/fail.** The check returns problems (code + detail); the judge returns, per declared
  criterion, `pass` or `fail` with a short reason. Pass means every criterion passes and the
  check found no problem.
- **(c) "No improvement".** Stop retrying when an attempt fails no fewer criteria (and check
  problem codes) than the one before.

**Recommendation: (b) and (c) together; a score may be recorded but is advisory only.** The loop
ends at the first of: everything passes; `max_auto_retries` used; no improvement (the set of
failing codes is not a strict subset of the previous attempt's); the evaluator failed
(decision 6); the attempt is too large to retry. Whatever ends it, **the last attempt goes to
the gate**: the evaluator never ends the run and never picks which attempt a person reviews
(picking the "best" one would be a small approval). A person who prefers an earlier attempt can
use the edit decision, as today (a second person approves the edit).

**Passing by deleting.** A retry can pass a check by dropping what failed it (a finding whose
citation was wrong disappears, and the review now has fewer findings). Two defences, both
recommended: the gate page shows **a diff of each attempt against the one before**, so a person
sees what was removed; and the engine records `items_removed` in `artifact.returned` /
`evaluation.ended` when a pack declares a countable list for the station (the dd reviewers:
`findings`), flagging a retry with fewer items. A check may also fail it (`fewer_items`), the
pack's choice.

Options for "exhausted without passing": **(i) to the gate, flagged** (recommended: a person
decides, and the flag is in the request); (ii) fail the run. (ii) is safe in direction but takes
the decision from the person; a line that needs it can keep a binding check after the gate, as
the dd line does with `check_citations`.

### 5. Separation: the judge must not be the model it judges

- **A judge must declare `different_model_from: <station>` or `different_provider_from:
  <station>`; a judge with neither is refused at load.** It is checked at start, with ADR 0025's
  rule 8 semantics: the run is refused if both resolve (ADR 0023 routing, made aware of the
  judge, as ADR 0025 makes it aware of worker kinds) to the same provider and model, or to the
  same provider. Two stations that both fall back to the host's default model resolve to the
  same one: refused.
- In simulated runs every model is `simulated`, so the check compares the line's model
  references (tiers), as the ADR 0025 phase 2 work does.
- What it proves is only what ADR 0025 says: **different names as configured**, not independent
  models and not a good judge. The gate page says so next to the result.
- The deterministic check needs no separation: it is code, registered by the pack, with no model.

### 6. Who the evaluator is, and what it can and cannot do

- Principals: the check is `system:<station>:check`; the judge is `agent:<station>:judge`. Both
  are distinct from the station's `agent:<station>`. Neither can decide a gate: `decide` refuses
  every principal that is not a human (`engine.py:1784`), and the evaluator path never calls it.
- **It reads exactly what the station read, plus the attempt.** Its inputs are the station's
  consumed artifacts (already approved or released) and the attempt's outputs, which are
  `proposed`. This is the one place a proposed artifact is shown to anything but a person, and it
  is safe for the same reason the station's own retry is: what the evaluator writes can reach
  nothing except the station's next attempt, and that attempt still goes to the gate. No station
  can list an evaluation as an input (its station id contains `:`, which the id pattern
  `^[a-z][a-z0-9_]*$` refuses, `line.py:48`). The evaluator gets its own context type
  (`EvaluationContext`), not `StationContext`: `_collect_inputs` keeps refusing proposed artifacts
  for every handler (`engine.py:1691`), and only the engine's evaluation step hands an attempt to
  the evaluator.
- **An evaluator failure is not a work failure.** If the check raises, or the judge errors,
  refuses, or returns an answer that fails its schema after its repairs, the evaluation is
  recorded as `error` and the attempt goes to the gate flagged "not evaluated". It never counts
  as a pass and it never fails the run (as ADR 0025's supervisor, section 7). A stop (Andon,
  budget) is still a stop.
- **Order inside the loop** (each step a record, under the commit lock):
  `station.started` -> the attempt's `artifact.proposed` -> `station.finished` ->
  `evaluation.recorded` (check, then judge) -> either `artifact.returned` (the attempt becomes
  `returned` at this record, so it leaves `current()` before the next attempt starts; an attempt
  whose artifact names differ from the next one's can never linger at the gate) and the next
  `station.started`, or `evaluation.ended`. **No gate opens until `evaluation.ended`**: attempts
  are never visible to a gate while the loop runs. `run.executions` and `ctx.attempt` count
  executions as today (one per execution, not per automatic attempt, so restore's checks at
  `restore.py:443` and `:620-626` keep their meaning); the automatic attempt is the separate
  `auto_attempt` (1-based, in the state and on the records).
- What the station gets on a retry: a new `ctx.evaluation` (`None` on a first attempt), with the
  attempt number, the failing codes, the notes, and the previous attempt's outputs. **`ctx.feedback`
  stays the list of human notes only**, so a handler (and a prompt) can tell a person's note from
  a machine's.

### 7. What the person sees at the gate

- The request is for **the last attempt's artifacts**, as today (`engine.py:1700-1737`); the
  decision binds to them through `seen_sha256`, unchanged.
- The request also lists, in a new field `evaluation`, **every attempt of the loop**: the
  returned artifacts with their hashes, each evaluation artifact with its outcome, failing codes
  and notes, and how the loop ended (`passed`, `exhausted`, `no_improvement`, `evaluator_error`,
  `too_large_to_retry`). The page shows them all; the evaluator's view never replaces the raw
  work (ADR 0004, ADR 0025 section 1).
- **Scores, when a judge gives them, are labelled advisory**, next to what the evaluation does
  not prove (the check: that cited passages are on their pages, not that they support the claim,
  `handlers.py:227-229`; the judge: a different model's opinion, not an approval).
- `decide` gets `seen_evaluation_sha256` (the evaluation artifacts and returned attempts the page
  showed). **It is required when the request carries `evaluation`** (a decision without it is
  refused, so a client cannot decide blind to the loop) and must match; it is recorded in
  `gate.decided` only on such gates, so every other gate's record is unchanged; entries the page listed but the person never opened are recorded as `unopened`
  (ADR 0025's anti-rubber-stamp rule). The evaluation artifacts are not consumable, so they are
  bound here, not through `seen_context_sha256` (whose check requires consumable artifacts,
  `engine.py:1943-1946`).
- **Returned attempts are never approved.** On the decision they stay `returned` (decision 9);
  only the artifacts under review change status.

### 8. Parallel groups (ADR 0016) and orchestration rounds (ADR 0025)

- **A member of a parallel group may be evaluated.** The loop runs inside the member's branch:
  only that member retries, its siblings are not touched, and no member reads another (the
  evaluator reads only its own station's inputs and attempt). The member's reserved share is its
  worst case times `1 + max_auto_retries`, plus its judge's calls, reserved all or nothing at
  step admission as ADR 0016 requires. Every evaluator call is a turn of that branch in the
  deterministic scheduler, so simulated chains stay a pure function of the line and the script.
  The loop calls `branch.checkpoint()` between attempts and between evaluations, so a sibling's
  failure or an Andon stops it at the next step, as ADR 0016 requires.
  Fail fast: an evaluator error is not a branch failure (decision 6), so it cancels no sibling.
- A **human** rejection sent to the group still re-runs every member (`line.py:246-257`), each
  with a fresh loop.
- **Orchestration (ADR 0025): not in this version.** `evaluate` is refused on a station with
  `orchestrates` and is not a field of worker kinds. There, the supervisor already evaluates each
  wave, and the master can re-dispatch a failed or weak task within `max_tasks`: that is the
  evaluate-and-retry loop of an orchestrated line, bounded by its own counters. Letting a worker
  kind declare `evaluate` (its retries counted in `max_tasks`) is a later option with its own
  decision, once ADR 0025 phase 2 is built.
- **ADR 0028 (YAML-only lines).** A judge can be the built-in prompt handler with `criteria` and a
  rubric in YAML, so an evaluated station needs no Python. Built-in deterministic checks
  (schema-valid, required fields, size) are ADR 0028's to define; `check:` names a handler
  either way.
- **ADR 0026 (uploads).** The judge of a station that read an uploaded document reads text that
  came from outside; decision 10 applies to it in full.

### 9. Audit records and state (ADR 0019 compatible)

- **Additive only.** New record types and new optional fields; no field changes meaning.
  A line without `evaluate` writes exactly the chain it writes today (prediction 2).
- New artifact status **`returned`**: an attempt the evaluator sent back. Inactive (never
  `current`, never consumable: added to `INACTIVE`, `artifacts.py:23`), kept in the store and in
  the state for the gate page. Not `rejected` (`artifacts.py:18`), which means a person decided;
  not `superseded` (`:19`), which means a person edited.
- Records:
  - `evaluation.recorded` (actor: the check's or the judge's principal): `station`, `attempt`,
    `evaluator` (`check` | `judge`), `outcome` (`pass` | `fail` | `error`), `evaluated`
    (artifact ids and hashes), `evaluation` (the evaluation artifact id and `content_sha256`),
    `failing` (codes), and `score` only when a judge gave one, with `advisory: true`.
  - `artifact.returned` (actor `magister`): `station`, `attempt`, `artifacts`, `evaluation`,
    `next_attempt`. The engine sends back; the evaluator only reported.
  - `evaluation.ended` (actor `magister`): `station`, `attempts`, `reason` (decision 4).
  - The judge's model calls use the existing `llm.call` record (`engine.py:392-406`) with
    `purpose: "evaluation"` (the field already exists for `json_repair`) and the judge's actor.
    `_MeteredLLM` hard-codes the actor `agent:<station>` (`engine.py:394`): the judge gets its
    own metered client with its actor and its routed adapter.
  - **Every new record carries `station`** (the evaluated station), the judge's `llm.call`
    included: restore finds an interrupted parallel member by `station` or by the actors
    `agent:<m>` / `tool:<m>` (`restore.py:615-618`), and the new actors match neither.
  - The station's retries use `station.started` / `station.finished` as today, with an added
    `auto_attempt` field (absent on a first attempt and on every line without `evaluate`).
  - `gate.requested` gains `evaluation` (decision 7) only when the gate reviews an evaluated
    station; `gate.decided` gains `seen_evaluation_sha256` and `unopened` only when given.
- **Provenance.** An evaluation artifact (station id `<station>:eval`, status `released`,
  `ai_generated` true for a judge) is `derived_from` the station's consumed inputs and the
  evaluated attempt. A retry's artifacts are `derived_from` its inputs **and** the evaluation
  artifact it was shown (everything shown to the call, ADR 0025 section 3).
- **State and restore (ADR 0013).** The loop's counters and the `returned` status are in the run
  state: a new `STATE_FORMAT` (`state.py:25`), coordinated with ADR 0016's and ADR 0025's bumps
  (one bump if they land together), with a migration test. A restart inside a loop is a station
  interrupted mid-execution: never re-run, the run ends failed, as today. The new record types
  are explained by restore, not added to `NEUTRAL_TYPES` (`restore.py:57`). Restore's artifact
  check (`_ARTIFACT_TYPES`, `restore.py:58`, used at `:337-343`) learns `evaluation.recorded` (it
  creates the evaluation artifact) and `artifact.returned` (it changes a status). Tests: a crash
  between each pair of consecutive new records, sequential and in a parallel member.
- **Artifact ids.** Ids are `{station}.{name}.v{n}` (`artifacts.py:90`); an evaluation's id is
  `technical_review:eval.verdict.v1`. Before building, check that no reader splits ids on `:`
  (FinOps, the Control Room, verification).
- **FinOps.** Spend of returned attempts is `rework`, split as `auto_rework_usd` (an added key,
  so `magister.finops.report/2` stays; `finops.py:36-43`); evaluator spend is assurance, like the
  inspector's (`finops.py:42`), never rework. An evaluated **inspector**'s returned attempts are
  `rework` too: `CHECK_KIND` makes an inspector's spend `prevented` only when a person rejected
  its finding (`finops.py:139-149`), and a returned attempt is not that. New signals: auto send-backs per station, and
  "evaluator passed, person rejected" per line (prediction 4's measure).
- Telemetry: counter `magister.evaluation.attempts` (by line, station, outcome) and a
  `magister.evaluation <station>` span per evaluation.

### 10. Injection from the evaluated content, and the gaming loop

The evaluated work is model output, possibly built from an uploaded document (ADR 0026). It is
untrusted data for the judge, and the judge's notes are untrusted data for the station's retry.

- **The judge's prompt** puts the attempt and the inputs in the data part of `compose_prompt`
  (`simulation.py:41-53`, whose neutralisation removes any section marker the content wrote) and
  the rubric in a section. The judge has no tools and writes nothing but its verdict.
- **The verdict is structured** and validated: one entry per declared criterion (no other code
  accepted), each `pass` / `fail` with a reason of at most 300 characters; at most 12 notes. A
  verdict that fails its schema after its repairs is an evaluator error (decision 6), never a
  pass.
- **The notes reach the retry framed as data**, in a section of their own (`evaluation`), apart
  from the human `feedback` section; the station's handler treats them as it treats any input.
- **What a successful injection can do is bounded.** A forced *pass* leads to the same human gate
  as no evaluator at all. A forced *fail* costs at most `max_auto_retries` more attempts, inside
  the worst case, and the person sees every attempt. A note that carries instructions to the
  retry is at most 12 x 300 characters, labelled as data, and its result still goes to the gate.
  Deterministic checks cannot be injected; prefer them wherever the criterion can be coded.

**The gaming loop** (the station learns to satisfy the judge instead of the task; or the two
agree on something a person would not): bounded by

- **few rounds**: at most 3 automatic retries, and "no improvement" stops earlier;
- **a stateless judge**: each judgement sees the rubric, the inputs and the current attempt
  only, never its own earlier verdicts or the station's replies to them, so the station cannot
  argue with it across rounds;
- **fixed criteria**: the rubric is in the line, fingerprinted; nothing adapts it during or
  between runs. "Adaptive" means the work adapts within a run, never the bar;
- **separation** (decision 5) against a model grading its own style;
- **a pass grants nothing**: no gate is skipped, no budget is released, no status changes;
- **visibility**: every attempt and verdict at the gate, and the FinOps signal "evaluator passed,
  person rejected" that shows a judge drifting away from the people it filters for
  (prediction 4).

### 11. The simulated demo: due diligence

A **new line** in the dd pack, `vendor_due_diligence_evaluated` (the shipped
`vendor_due_diligence` keeps its fingerprint, its pinned budget tables in `tests/test_dd_line.py`
and its golden chains). Same stations, plus `evaluate` with the deterministic check on the three
reviewers (`max_auto_retries: 1`), reusing `citation_problems` (`handlers.py:124`) as the check:

1. The three reviewers run in parallel. The technical reviewer's first answer cites page 5 of the
   security questionnaire (`script.py:104-107`), a page the dossier does not have.
2. The check fails it with `citation_page_missing`; the engine records `evaluation.recorded`
   (fail) and `artifact.returned`, and runs the technical reviewer again inside its branch, with
   the note in the `evaluation` section. Legal and financial pass at once.
3. `gate_reviews` opens with three reviews, each with its loop: the technical one shows two
   attempts, the check's note and the diff. The financial review passed the check: its quote is
   on its page, its claim (F4, `script.py:84-85`) is still wrong. The person rejects over the
   provision, as today; the whole group runs again (`line.py:246-257`), each member with a fresh
   loop.
4. After the gate, `check_citations` still runs and still fails the run on a bad citation
   (`handlers.py:226-234`): the evaluator adds a filter, it removes no check.

**The script needs its own entries.** The simulator hands out answers per station by call number
(`simulation.py:192-197`), and the dd script's fixed answers match only the `feedback` section
(`script.py:153-160`). With the loop, the technical reviewer is called three times (first
answer, automatic retry, re-run after the human rejection), so the new line's script is:
`technical_review: [TECHNICAL_FIRST, When(TECHNICAL_FIXED, "citation_page_missing",
section="evaluation"), TECHNICAL_FIXED]`; legal `[LEGAL, LEGAL]` and financial
`[FINANCIAL_FIRST, fixed_fin]` are unchanged. The pack's `NOTE_BYTES` grows for the new line
(decision 3). An end-to-end test runs the scripted chain and pins it.

The story it tells: the machine catches the mechanical error and asks for a fix; the person
catches the error of judgement. The chain shows both, in order. A document-triage variant (ADR
0026) is a later demo once uploads are built. If an AI judge is added (phase 2), the simulator
keys it as `<station>:judge`, and `fast_forward` (`simulation.py:172`) skips the judge's entries
with its station's.

## Alternatives considered

1. **A new `evaluator` station kind** (decision 2, option b). Rejected: it needs proposed
   artifacts to be readable by stations, moves the cursor like a gate, and cannot fix one member
   of a parallel group without re-running the group.
2. **Let the evaluator approve when it is sure** (skip the gate on a high score). Rejected by
   principle 1 of AGENTS.md: a gate cannot be skipped by an agent. The evaluator only filters.
3. **A score threshold as the stop rule.** Rejected (decision 4): uncalibrated, drifts, and
   invites gaming.
4. **The evaluator rewrites the work itself** (a "fixer" instead of a judge). Rejected: the
   artifact under review would be written by a second agent the station's provenance does not
   name, and the evaluator would become a producer whose own output nobody evaluates.
5. **Unbounded retries until pass.** Rejected: no worst case, and a judge that never passes would
   spend the run's budget and stop it at the Andon.
6. **Show the person only the final attempt.** Rejected: the person could not see what the
   machine asked for, or whether a correct first attempt was sent back for a bad reason.

## Consequences

- Lines that opt in get fewer mechanical rejections at their gates, at a cost bounded in the
  worst case. Lines that do not opt in are unchanged (prediction 2).
- Worst cases of evaluated stations multiply by `1 + max_auto_retries`; with ADR 0024 a live run
  with no configured budget gets the bigger bound automatically, and a configured budget below it
  is refused unless `allow_low_budget` is set.
- The engine gains a loop inside `_execute`, a new artifact status, three record types, a
  state-format bump and kind-aware routing for judges (shared with ADR 0025's worker kinds).
- **Effort (estimate):** phase 1 (deterministic check, dd demo, budget, audit, restore, gate
  page) about one week of agent work; phase 2 (AI judge, separation, schema, FinOps signal)
  about one more week, after ADR 0025's kind-aware routing.
- **AI Act** (to be confirmed by legal review, like every mapping in `docs/ai-act.md`): human
  oversight (Art. 14) is unchanged in kind, since every output still reaches a person, and the
  person sees what the automatic checks asked for; record-keeping (Art. 12) covers every
  attempt and evaluation.

## Architect decisions

Decided on 2026-12-18: all 12 recommendations accepted, as written below. Phase 1 (the
deterministic `check`, the new dd line) is built first; the AI judge is phase 2.

1. **Evaluator kind:** deterministic check first, AI judge in phase 2, both allowed on one
   station (check first)? Recommendation: yes.
2. **Placement:** an `evaluate:` block on the station, not a new station kind? Recommendation:
   yes.
3. **Only stations a gate reviews may be evaluated?** Recommendation: yes.
4. **Bound:** `max_auto_retries` required, 1 to 3, a fresh counter per execution, the worst case
   multiplied by `1 + max_auto_retries`? Recommendation: yes.
5. **Stop rule:** pass/fail per declared criterion plus "no improvement"; scores advisory only;
   the last attempt always goes to the gate (flagged when it did not pass)? Recommendation: yes.
6. **Separation:** a judge must declare `different_model_from` or `different_provider_from`,
   refused at start when it resolves to the same, refused at load when it declares neither?
   Recommendation: yes.
7. **Evaluator failure** goes to the gate flagged "not evaluated", never a pass, never a failed
   run? Recommendation: yes.
8. **The gate shows every attempt and verdict** with a diff against the attempt before, binds
   them with `seen_evaluation_sha256` (required on gates that carry an evaluation), records
   `unopened`? Recommendation: yes.
9. **Audit:** status `returned`, records `evaluation.recorded`, `artifact.returned`,
   `evaluation.ended`, `purpose: "evaluation"` on `llm.call`, `auto_attempt` on station records,
   one state-format bump? Recommendation: yes.
10. **Parallel members may be evaluated** (loop inside the branch, share multiplied); **not on
    orchestrating stations or worker kinds** in this version? Recommendation: yes.
11. **Demo:** a new dd line with the citation check on the three reviewers, leaving the
    shipped line untouched? Recommendation: yes.
12. **Amend ADR 0016 section 6 and ADR 0025 section 3** so that an evaluator, through its own
    context type, is shown the proposed attempt it evaluates? Recommendation: yes; no other
    handler gains that.

## Implementation notes

Phase 1, 2026-12-18. The loop lives in `src/magister/evaluation.py`; the engine has thin hooks
(`_run_station` dispatches an evaluated station to `run_loop`, `_execute` takes an
`auto_attempt`, `_open_gate` and `decide` carry the evaluation binding).

- **Line syntax.** `evaluate: {max_auto_retries: 1..3, max_attempt_bytes: 1..200000, check:
  <handler>, items: <artifact>.<key>}`; only `agent` and `inspector` stations, and only when a
  gate reviews them. A check handler of a parallel-group member must be `@parallel_safe`
  (`engine.concurrent_handlers` lists it with the member's handler). A station with
  `orchestrates` cannot be evaluated (decision 8; ADR 0025 masters are tools today, so the kind
  rule refuses it too).
- **Check contract.** A check receives an `EvaluationContext` (`run_id`, `station`, `principal`
  `system:<station>:check`, `initial`, `inputs`, `attempt`, `auto_attempt`) and returns a list of
  `{code, detail}`: `code` matches `^[a-z][a-z0-9_]{0,63}$`, `detail` is 1 to 300 characters,
  at most 50 problems. Anything else, or an exception, is `evaluator_error`. The retry is shown
  at most 12 notes, the rest counted.
- **"No improvement", as built (review item 3).** Decision 4 words it two ways: option (c)
  counts ("fails no fewer criteria and check problem codes"), the recommendation compares sets
  ("the set of failing codes is not a strict subset"). The implementation follows the counting
  reading, with one guard from the set reading: an attempt **improved** when it has **fewer
  problems and no new problem code** (`_improved`). So three problems of code X going to two
  of code X is progress (two of three citations fixed), and any new kind of problem never is.
  The set reading alone would stop a loop that is fixing one citation at a time. This note is
  the rule; the Architect may still ask for the set reading (one function).
- **Records** (decision 7): `evaluation.recorded`, `artifact.returned`, `evaluation.ended`;
  `auto_attempt` on `station.started`/`station.finished` of a retry; `gate.requested` gains
  `evaluation` and `evaluation_sha256` and `gate.decided` gains `seen_evaluation_sha256` (and
  `unopened`) only on a gate that reviews an evaluated station. Other chains keep their bytes.
  The verdict is an artifact of station `<station>:eval`, name `verdict`, never consumable.
- **State.** `STATE_FORMAT` 4, migration `_three_to_four` (adds `evaluations` and the gate's
  evaluation fields), after ADR 0025's format 3.
- **`unopened`.** The decision takes `unopened` (the returned attempts and verdicts the page
  listed but the person did not open). ADR 0025's end gate records its own `unopened` from an
  `opened` list; a gate with both writes one list, the closure's first. **An omitted
  `unopened` means nothing is known to be opened** (review item 1): every returned attempt and
  verdict is recorded as unopened, as ADR 0025 does for an omitted `opened`. The Control Room
  always sends the list, empty when the person opened everything.
- **After an edit** (review item 2), the reopened gate still carries the loop: the edited
  artifact's `derived_from` leads back to the attempt it replaced, which is then shown and bound
  like a returned attempt (`evaluation_sha256`), so the second person sees every attempt, the
  verdicts and how the loop ended (`exhausted`, `evaluator_error`, ...).
- **The one exception to "the last attempt always goes to the gate"** (review item 4): a stop
  during a retry. If the retry crashes the engine, is refused by the budget, or meets the Andon,
  the run fails or stops as any station would, with the earlier attempts already `returned`;
  nothing reaches the gate from that execution. An Andon release resumes the loop with the
  attempts left; a crash ends the run (ADR 0013), never re-running the station.
- **`items_removed`** (review item 5) is in `evaluation.ended` and in the gate request's
  summary of the loop (and the gate API's `EvaluationOut`), when the block names `items`.
- **Budget.** `budget.attempts_per_station` multiplies an evaluated station's calls by
  `1 + max_auto_retries`, and the core's per-call bound adds `retry_prompt_bytes` (the notes
  section at its cap). The dd pack's `NOTE_BYTES` is unchanged: the evaluated dd line is
  simulated only (`hosted.vendor_due_diligence_evaluated`), and its worst case comes from the
  core.
- **FinOps.** Returned attempts are `rework`, also reported as `auto_rework_usd` in the JSON
  report (not a CSV column).
- **Telemetry.** Counter `magister.evaluation.attempts`.
- **Demo.** `vendor_due_diligence_evaluated` in the dd pack, check `dd.citations_check` (reusing
  `citation_problems`), code `citation_page_missing`. It runs in the Control Room with demo
  pacing; the gate page shows each attempt, the check's verdict and the diff, and sends the
  hash of what it showed as `seen_evaluation_sha256`.

## Review

- **Author's self-review**, 2026-12-18, by the authoring model (Opus 5.5), against the code it
  cites: the reject path and feedback in `engine.py`, the gate and side-effect rules in
  `line.py`, `budget.runs_per_station`, the artifact statuses, `restore.NEUTRAL_TYPES`, the FinOps
  buckets, `simulation.compose_prompt`, and the dd line, handlers and script.
- **Second-model review, 2026-12-18** (Sonnet 5.5, on the first draft): accept with changes;
  1 blocking, 8 should-fix, 6 nits; every cited `file:line` checked and found right to within a
  line. All applied:
  - B1: the demo as first written would fail (the script hands out answers by call number, and
    the fixed answers match only `feedback`): a new line, its own script entries, an end-to-end
    test, `NOTE_BYTES` (decision 11).
  - S1: the judge's own rate in the per-station table, `auto_attempts` in `max_model_calls`
    too (decision 3). S2: the counter survives an Andon release (decision 3). S3: the order of
    records inside the loop, `returned` applied at its record, no gate before the loop ends,
    `executions` vs `auto_attempt` (decision 6). S4: restore's artifact types, `station` on every
    new record, the judge's own metered client, crash tests (decision 9). S5: passing by
    deleting: attempt diff and `items_removed` (decision 4). S6: size never skips the check
    (decision 3). S7: amends ADR 0016 and 0025, `EvaluationContext` (header, decision 6,
    question 12). S8: `seen_evaluation_sha256` required on gates with an evaluation (decision 7).
  - Nits: N1 F4 at `script.py:84-85`; N2 a wrong cross-reference; N3 a bytes bound of its own;
    N4 an evaluated inspector's returned attempts are rework; N5 the judge's simulator key and
    `fast_forward`; N6 ids containing `:`.
