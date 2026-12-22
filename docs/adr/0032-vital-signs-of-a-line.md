# ADR 0032 — `magister vitals`: read-only vital signs of a line

- Status: **Accepted** (2026-12-22) by the Architect, with all nine recommendations. The
  first slice is built: [guide](../vitals.md).
- Date: 2026-12-22, corrected the same day after a second-model review
- Depends on: ADR 0002 (gates, Andon, audit), ADR 0008 (provenance), ADR 0013 (restart), ADR 0019
  (compatibility), ADR 0020 (demo people), ADR 0025 (orchestrations), ADR 0027 (evaluator), ADR 0029
  (hooks), ADR 0031 (connector writes)
- Changes no earlier decision. 0030 stays reserved for retention of documents.

## Context

Magister stops, asks and records well, but nobody can ask a line "how are you?". Checked in the code at
`9434fcb`:

| Already there | What it answers | What it does not |
|---|---|---|
| `magister costs report` | spend, budget use, rejections, edits, first-pass rate, failed stations, rework in USD, per run, line or station | no waiting time (only model latency), nothing per gate, no open run's resting place, no Andon duration, no connector write |
| OpenTelemetry metrics | counters of runs, decisions, Andon pulls | no gate wait (`magister.gate.wait` is only proposed in [Observability in production](../observability-production.md)); needs a collector; not evidence |
| Control Room overview | gates waiting **now**, with their age; runs by status | no history: a wait disappears when the gate is decided |
| `magister audit verify` | whether a chain is intact | nothing about the line |

The records needed are already in the chain. One limit matters: **the chain has no record of a person opening a
gate.** It holds the request and the decision, so reading time cannot be told from waiting time.

## Decision

A command that reads one audit database and prints four signs per line. It stores nothing.

### 1. The signs, and the decision each can change

| # | Sign | Question | Decision it can change |
|---|---|---|---|
| 1 | **Ends** | How do runs end, and where do they stop? How many failed *after* a person had approved something? | Which station to fix first; if the failure was a check refusing, move it before the gate (ADR 0027) |
| 2 | **Open runs** | Which runs have no closing record, where do they rest, since when? | Who has to act today: decide a gate, release an Andon, start a dead run again |
| 3 | **Gate waits** | How long does work wait at each gate, and how often is it asked again? | Add an approver, notify differently (ADR 0029), merge or move a gate |
| 4 | **Stops and writes** | Which Andon stops a line, for how long? Which results were not surely saved? | Fix the budget or the connector; look for a file by hand |

**Dropped, because they change no decision or already have a home:**

- *Cost against the reserved worst case*: `costs report` has `budget_utilisation`, and `costs recommend` has
  `budget_tight` and `budget_far_above_spend`. The chain has the run's budget, not whether it was the computed
  worst case (ADR 0024). `vitals` points there.
- *Gate outcomes* (approved, sent back, edited), a sign of the first draft: `costs report --by station` has them
  for the station whose work was reviewed, and `auto_rework_usd` for automatic returns. Only "asked again" is
  kept, inside sign 3, because each new request adds a wait.
- *Approved without changes, items not opened, time to decide*: they describe a person's care, not the line, and
  read two opposite ways; the third is not in the chain.
- *Undelivered notifications*: the Control Room and `magister.hooks.deliveries` show them.

### 2. Records, formulas, minimum sample, blind spots

Only verified chains count. Two kinds of chain are not runs: control chains (`run.started.control`), read only
for the global Andon, and anchoring alerts (`run.started.line` is `audit.anchoring`), skipped.

| Sign | Records and fields | Formula | Shown from |
|---|---|---|---|
| Ends | `run.completed`, `run.ended`: `status`. `gate.decided`: `gate`, `decision`. `station.failed`, `gate.violation`, `station.interrupted`, `orchestration.refused`: `station`. `line.tampered` | Count by `status`. `rejected`: the gate of the last rejection. `failed`: the last failure record, only if no `station.started`, `gate.requested` or `gate.decided` follows it; otherwise "no stop record". *After an approval*: an `approve` came earlier in the run | 1 run, as counts |
| Open runs | the last record's `ts`; `gate.requested` without `gate.decided` (`request`); `run.halted`, `andon.*` | No closing record. Rests at: stopped (rule below), else gate, else inside a station, else not started. Age: now minus the last record. `--since` does not apply: an old open run must not disappear | 1 run |
| Gate waits | `gate.requested` and `gate.decided`: `ts`, `gate`, `request` | Decision `ts` minus request `ts`, joined on `request`. Median, shortest, longest. *Asked again*: an earlier request of the same gate in the run; for an orchestration, in the same round | 5 decided requests |
| Andon | `andon.pulled`, `andon.released`: `scope`, `automatic`, `reason`, `ts`, in run and control chains | Rule below. Automatic reasons are shown as the engine's codes, a person's pull as "by a person" | 1 stop |
| Writes | `connector.intent`, `connector.called` (`outcome`), `connector.unresolved` | `saving.write_status`: the state of the **last** write of each run (saved, not written, unknown, unresolved, also when still in progress). Earlier failed attempts show as Andon stops | 1 write |

**Andon: two scopes, followed separately**, as in `restore.py`:

- *Run scope*: from the first `andon.pulled` with `scope: run` to the next `andon.released` without a `scope`
  (the engine writes none on a run release). Later pulls do not start another stop.
- *Global scope*: only from the control chains, all together in time order: pulled if the last global record is
  a pull, "unknown" if a control chain does not verify. The run's chain is not enough: it gets no global release
  if its own Andon is still pulled. Printed once, in the header. Without saved run state a restart drops the
  global Andon and records nothing, so the chain still says pulled: a stated limit.
- A run is **stopped** when a pull or `run.halted` has no `station.started` or `gate.requested` after it, and
  either scope is still pulled. This covers a run started under a global Andon, which has only `run.halted`.
- A stop never released in a run that then closed (for example ended at restore) lasts until the closing record
  and is counted as "ended while stopped". In an open run it is "still stopped".

> **Implementation note, 2026-12-22, after the review of the code.** "All together" let a rehearsal's old
> global pull stop every later real run in the same database. Control chains are therefore read all together
> *within* engines with real people and *within* engines with simulated people (the chain's `simulated` flag),
> and each run is matched with its own kind. An open run is stopped while its own Andon is not released, or
> while the global Andon is pulled *and* its own chain says that a global Andon stopped it, with no release or
> new step since. Two real engines on one database still cannot be told apart. Nor is the global Andon matched
> to a run that a program starts from the Python API with a `people_simulated` value different from its
> engine's: that run shows as waiting although it is stopped. The Control Room and `magister run` always use
> the same value.
>
> In the table above, "else not started" (row "Open runs") reads "else not inside a station": the run has not
> started a station, or rests between two, and the output says both.

**Reading the numbers.**

- **Counts, not percentages**: "3 of 13". With 5 independent waits the true median lies between the shortest and
  the longest about 94% of the time (1 − 2 × 0.5⁵), with 4 about 88%: hence 5, and the range beside the median.
- **Free text is never printed**: error texts, end reasons, a person's Andon reason and gate notes can hold
  content or names. Only ids (without control characters), engine codes and counts leave the command.
- **Orchestration gates** (`<master>:plan:<round>:<attempt>`) are grouped as `<master>:plan` and
  `<master>:results`; a new round is normal work, not "asked again". A worker's failure that the master handled
  is not a stop: the rule in "Ends" sees to it.

**What the chain cannot tell:** whether an open run is alive or its process died; if and when a person opened
the page; whether a station failed because a check refused or because of a fault (`station.started.kind` is
`tool` for both, `error_type` is only a hint); why a run that could not be restored ended (free text only, so
"no stop record"); a chain cut at the end, which looks open (docs/audit.md).

**Nights and weekends.** A wait is *elapsed* time and every output says so. Next to it: how many waits ended on
a later day and how many touched a Saturday or Sunday, in the printed time zone of the machine that runs the
command. No "working hours": Magister knows no one's hours, holidays or shifts. Waits that overlap an Andon stay
in the median and are counted; still-open requests, which would raise it, are listed beside it.

### 3. The command

```bash
magister vitals [--db magister.db] [--line NAME] [--since DATE] [--runs real|mixed|rehearsal]
                [--key-file FILE] [--include-small-groups] [--format text|json]
```

`--since` (by run start; not for open runs), `--key-file` and the default database work as in `costs`.

**Real and simulated never mix.** Every run is in one group, and one call shows one group:

- `real` (default): live model and real people;
- `rehearsal`: simulated model, and simulated people or a **demo run**. `run_provenance` reports a demo run of
  the Control Room as "people real", although a script may decide in it (ADR 0020), so `vitals` also reads
  `run.started.demo` and `gate.decided.simulated_person`;
- `mixed`: the rest, for example real people with a simulated model.

The header counts the other groups. A chain with inconsistent provenance is listed, in no group. Waits in a
rehearsal are never shown: the simulated clock moves one second per record.

| Chain | Behaviour |
|---|---|
| Altered, unreadable or badly signed | No number is read from it. Listed with its id and the reason, never hidden by a filter. Exit 2 |
| Open | Counted in "Open runs", and its decided gates count too. Exit 0 |
| Older version | Missing records mean no such event; missing fields are "?". Before ADR 0008 a Control Room run cannot be told from a rehearsal and stays there: a real run can be missed, a rehearsal never passes for real |
| Without `--key-file` | Same limit as `audit verify`: a consistent rewrite is not detected. The header says signatures were not checked |

Exit codes as in `costs`: **0** all verified, **2** a chain did not verify, **1** bad input (no database, not an
audit database, locked, no runs). Only runs of other groups: 0, and it says so.

**Opening read-only.** SQLite with `Path.resolve().as_uri() + "?mode=ro"`, never `immutable`. A plain
`file:{path}?mode=ro` loses the mode when the path holds a `#`, and creates a stray file. One `SELECT` per run
keeps locks short. A journal left by a crash prevents a read-only open: the message says to start the server.

**A defect this found.** `costs report` and `audit verify` open with `SqliteAuditStore`, which adds its table to
a foreign SQLite file. `audit verify` also creates a missing file, and prints a traceback on a file that is not
SQLite. The same read-only reader fixes both. Proposal: do that first, as its own small PR, whatever is decided
about `vitals`.

**JSON**: `format: magister.vitals/1` (new keys keep the number), the header's facts, and `lines[]` with `ends`,
`open_runs`, `gates`, `stops`, `writes`. A value not shown is `null` with a `withheld` reason, `too_few` or
`small_group`, never zero. Text and JSON are two views of the same values.

**Example, invented data.** The numbers come from a throwaway script that applies the formulas above to a
synthetic database, seen on 18 December. It is not a real line and the command does not exist yet.

```text
EXAMPLE, SYNTHETIC DATA
Vital signs of monthly_brief: 14 real runs, 2 versions of the line
Not shown: 3 rehearsals, 0 mixed.  Not verified: 1 (run-23: record 2 was altered)
Global Andon: none.  Signatures not checked (no --key-file).
Times are elapsed, nights and weekends included (UTC+01:00).

1 Ends         completed 9   failed 2   rejected 1   open 2
               failed at figures_check 2, both after an approval; rejected: gate not named
2 Open runs    run-09  stopped by the Andon      last record 7.9 days ago
               run-13  waiting at gate review    last record 47.0 hours ago
3 Gate waits   review    16 decided, 1 open, asked again 3
                         median 2.8 h, shortest 36 min, longest 2.8 days; later day 4, weekend 2
               release   not shown: too few people decide here
4 Stops        budget_exceeded 1 (2.2 h)   connector_write_unknown 1 (still stopped)
  Writes       saved 9   unknown 1: look for the file of run-09
Cost, rework, decisions by station: magister costs report --line monthly_brief
```

A manager reads there: see whether `figures_check` refused or broke, look for one file, decide one gate.

### 4. Privacy

- No output has a person's id, a count per person or an order of people, and no option adds one. The `actor` of
  a decision is used only to apply the rule below.
- **Small groups.** Where one person decides at a gate, "the gate waits 20 hours" is a statement about that
  person. Waits, decided count and "asked again" of a gate are withheld when fewer than **3** different people
  decided there in the period, **or one of them decided more than half** of the requests. The rejected runs of
  that line are then counted without naming any gate, and no total over gates is printed.
  `--include-small-groups` shows them, with a warning in the output.
- **What stays possible.** Shortest and longest are each one person's single decision. Two calls, before and
  after a decision or with two `--since` values, isolate one. Sign 2 shows that a gate is waiting, and for how
  long, even with one approver, because someone must act. "Failed after an approval" can point at a single
  approver. And whoever reads the database can read every decision with its author. The rule guards against
  careless use; it does not make the output anonymous.
- **For legal review, not legal advice:** measuring how work moves through people can count as monitoring
  workers, which many countries limit. Before use with employees, a lawyer should check the purpose, who sees
  the output, how long it is kept, and whether `--include-small-groups` may be used at all.

### 5. Limits of the first slice

It never writes to a run, a chain or a fingerprint, never stops or approves, and emits no telemetry, like `costs`.
**Out:** thresholds, colours and alarms; the three-band view; reflexes; the
Control Room page; new metrics; Postgres; comparison between periods; CSV. None is indispensable: without real
numbers any threshold is a guess.

### 6. Accepted when

1. The bytes and the directory listing are identical before and after a call, also for a path with `#`, `?`, `%`
   or a space; a missing, foreign or non-SQLite file is refused with one sentence. A write through the reader
   fails.
2. While another process appends for 10 seconds, every call succeeds and the writer gets no error.
3. On `tests/data/finops_persona_chains.jsonl`: `retail-rubberstamp-seed7` failed at `catalogue` after an
   approval, `retail-hasty-seed7` was rejected at `gate_publish`. On the chain that `magister demo data
   --persona absent` writes: open at `gate_profile`.
4. Altering one record removes that run from every number, lists it and gives exit 2, with any filter.
5. Andon chains made with the engine: (a) run pull, global pull, run release: stopped until the global release;
   (b) started under a global Andon: stopped, not "inside a station"; (c) global pull, run pull, global release,
   run release: running again; (d) ended at restore while stopped; (e) a control chain altered: "unknown".
6. An open run older than `--since` is still listed. An anchoring alert chain is not a run. The factory demo's
   three plan rounds give no "asked again".
7. Provenance: a demo run decided by a script is a rehearsal; a rehearsal shows no wait; `old-live` in
   `tests/data/pre_adr0008_chains.jsonl` is mixed and `old-control-room` a rehearsal; an inconsistent chain is
   listed and in no group.
8. With 4 decided requests, 2 deciders, or 3 of whom one decided more than half, the values are `null` with the
   reason; with 5 requests shared 2, 2 and 1 they appear.
9. With a fixed time zone, a wait from Friday 23:30 to Saturday 00:30 local is a later day and a weekend, and
   the same instants in another zone may be neither. A negative wait is excluded and counted.
10. No output in any mode holds a principal id, a note, an error text or an Andon text (marked strings in every
    such field, control characters included). Text and JSON show the same values and withhold the same ones.
11. A run that failed at restore after an earlier rejection is "no stop record", not "rejected".
12. Existing fingerprints and golden chains are unchanged, and `engine.py` is not in the diff. There is a guide
    in English and Italian, `docs/audit.md` lists the fields read, and a second model has reviewed the change.

## What was checked for this ADR

With a throwaway script outside the repository, on 2026-12-22, on Windows:

- 14 chains from the simulated demos of five packs, the factory demo's chain, and 94 left by the repository's
  tests for saving, restart, hooks, orchestration and evaluation. The fields used are there, and the one altered
  chain was refused.
- Two formulas were wrong and are corrected above: an old rejection was blamed for a run that failed at restore
  (in at least ten test runs a failed run has no stop record), and, found by the review, a stop ended too early
  under a global Andon. The new Andon rule was checked on three such runs made with the engine.
- Demo runs of the Control Room are labelled "people real" by `run_provenance`, scripted decisions included.
- `mode=ro` refused writes and missing files. In 10 seconds of continuous appends (420) neither side had an
  error; the slowest append took 0.34 s. An exclusive lock, or a journal left by a killed writer, gives an error.

**Not checked:** any run with real people; Linux and macOS; complete SDLC and SDD runs (their check runner needs
Linux); very large databases; the legal points.

## Predictions, written before any real data

1. In the first 30 real runs the longest wait of a gate is at least 5 times its median, mostly across a night or
   a weekend, and at least one run fails after an approval.
2. With the default rule, at least half of the gates are withheld as small groups.
3. The slice needs under 450 lines of product code and no change to the engine.

**Exit rule.** After 30 real runs, or 8 weeks of use, ask which decision each sign changed. A sign that changed
none is removed; if none did, the command goes and reflexes are not built. If the slice needs an engine change
or passes 700 lines, stop and come back here.

## The strongest argument against

With a handful of runs and two or three people, everybody already knows where work waits. The small-group rule
then hides the most interesting numbers, while `costs report` and the Control Room cover much of the rest. This
is true today. The answer is modest: signs 1, 2 and 4 work from the first run, the slice is removable, and any
later reflex would otherwise rest on opinions.

## Alternatives

- **Do nothing.** Free, and right if real use stays at a few runs. Where people's time goes stays unknown.
- **SQL on the database.** Good for one question, but skips verification, mixes demo and real runs, prints names.
- **Existing metrics plus `magister.gate.wait`.** Right for alarms and still worth doing, but it needs a
  collector and starts from the day it is installed.
- **Extend `costs report`.** Fewer commands, but its rows are money per station and its privacy rule differs.
- **A Control Room page first.** It fixes the layout before anyone knows which signs matter.

**Effort:** 300 to 450 lines of code, as many of tests, and a guide in two languages: one implementation session
plus the second-model review. No new dependency.

## Architect decisions

Taken on 2026-12-22: every recommendation below is approved.

| # | Decision | Recommendation |
|---|---|---|
| 1 | First fix the opening of `audit verify` and `costs report` with a read-only reader, as a separate small PR? | **Yes**, even if `vitals` is refused |
| 2 | Build the read-only command as described, separate from `costs`? | **Yes** |
| 3 | Four signs, dropping "gate outcomes" from the first slice because `costs report` has them by station? | **Yes.** To keep it: one more line per gate, under the small-group rule |
| 4 | Show only `real` runs by default, and count demo runs as rehearsals whatever their provenance says? | **Yes** |
| 5 | Withhold waits and outcomes of a gate decided by fewer than 3 people, or mostly by one, with an explicit option to show them? | **Yes.** Stricter: no option at all. Looser: a warning only |
| 6 | Minimum of 5 decided requests for a median, counts and never percentages? | **Yes** |
| 7 | Elapsed time with "later day" and "weekend" counts, no working-hours calendar? | **Yes** |
| 8 | Keep thresholds, alarms, reflexes and the Control Room page out until the exit rule has been answered? | **Yes** |
| 9 | Require a legal check before it is used on employees' work? | **Yes**, on the points in section 4 |
