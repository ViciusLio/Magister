# ADR 0032 — `magister vitals`: read-only vital signs of a line

- Status: **Proposed** (2026-12-22). Design only: no code is written before the Architect decides.
- Date: 2026-12-22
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

The records needed are already in the chain. One limit matters: **the chain has no record of a person
opening a gate.** It holds the request and the decision, so reading time cannot be told from waiting time.

## Decision

A command that reads one audit database and prints five signs per line. It stores nothing.

### 1. The signs, and the decision each can change

| # | Sign | Question | Decision it can change |
|---|---|---|---|
| 1 | **Ends** | How do runs end, and where do they stop? How many failed *after* a person had approved something? | Which station to fix first; move a check before the gate (ADR 0027), so people do not review work a check then refuses |
| 2 | **Open runs** | Which runs have no closing record, where do they rest, since when? | Who has to act today: decide a gate, release an Andon, start a dead run again |
| 3 | **Gate waits** | How long does work wait at each gate? | Add an approver, notify differently (ADR 0029), merge or move a gate |
| 4 | **Gate outcomes** | How often is work sent back or edited at each gate, by people or by the automatic check? | Fix the prompt or the input of the station before that gate |
| 5 | **Stops and writes** | Which Andon stops a line, for how long? Which results were not surely saved? | Fix the budget or the connector; look for a file by hand |

**Dropped, because they change no decision or already have a home:**

- *Cost against the reserved worst case*: `costs report` has `budget_utilisation`, and `costs recommend`
  has `budget_tight` and `budget_far_above_spend`. The chain has the run's budget, not whether it was the
  computed worst case (ADR 0024). `vitals` points there.
- *Approved without changes, items not opened, time to decide*: they describe a person's care, not the
  line, and read two opposite ways; the third is not in the chain.
- *Undelivered notifications*: in the Control Room and in `magister.hooks.deliveries`.

### 2. Records, formulas, minimum sample, blind spots

Only verified chains count. The control chain (`run.started.control`) is skipped.

| Sign | Records and fields | Formula | Shown from |
|---|---|---|---|
| Ends | `run.completed`, `run.ended`: `status`. `gate.decided`: `gate`, `decision`. `station.failed`, `gate.violation`, `station.interrupted`, `orchestration.refused`: `station`. `line.tampered` | Count by `status`. `rejected`: the gate of the last rejection. `failed`: the last failure record, only if no `station.started`, `gate.requested` or `gate.decided` follows it; otherwise "no stop record". *After an approval*: an `approve` came earlier in the run | 1 run, as counts |
| Open runs | the last record's `ts`; `gate.requested` without `gate.decided` (`request`); `andon.pulled` without `andon.released` | No closing record. Rests at: Andon, else gate, else inside a station. Age: now minus the last record | 1 run |
| Gate waits | `gate.requested` and `gate.decided`: `ts`, `gate`, `request` | Decision `ts` minus request `ts`, joined on `request`. Median, shortest and longest | 5 decided requests |
| Gate outcomes | `gate.decided`: `gate`, `decision`. `artifact.returned`: `station` | Counts of approve, reject, edit; runs asked more than once at the gate; automatic returns by station | 5 decided requests |
| Andon | `andon.pulled`: `automatic`, `scope`, `reason`, `ts`. `andon.released`: `ts` | One stop runs from the first pull to the next release (later pulls do not add one). Automatic reasons are shown as the engine's codes, a person's pull as "by a person" | 1 stop |
| Writes | `connector.intent`, `connector.called` (`outcome`), `connector.unresolved` | The existing `saving.write_status` of each run: saved, not written, unknown, unresolved (also a write in progress in an open run) | 1 write |

- **Counts, not percentages**: "3 of 13". With 5 independent waits the true median lies between the
  shortest and the longest about 94% of the time (1 − 2 × 0.5⁵); with 4 it is 88%. Hence 5, and hence the
  range next to the median. No average, no p95: with these samples p95 is just the longest.
- **Free text is never printed.** `station.failed.error`, `run.ended.reason`, a person's Andon reason and
  gate notes can hold content or names. Only ids, engine codes and counts leave the command. Ids are
  stripped of control characters.
- **Orchestration gates** (`<master>:plan:<round>:<attempt>`) are grouped as `<master>:plan` and
  `<master>:results`. A worker's failure that the master handled is not a stop: the rule in "Ends" sees to it.
- A line edited between runs mixes versions: the header counts the `line_sha256` seen; `--since` helps.

**What the chain cannot tell:** whether an open run is alive or its process died; if and when a person
opened the page; whether a station failed because a check refused or because of a fault (`error_type` is a
hint only); why a run that could not be restored ended (free text only, so "no stop record"); a chain
cut at the end, which looks open (docs/audit.md).

**Nights and weekends.** A wait is *elapsed* time and every output says so. Next to it: how many waits
ended on a later day and how many touched a Saturday or Sunday, in the printed time zone of the machine that
runs the command. No "working hours": Magister knows no one's hours, holidays or shifts. Waits that overlap an Andon stay in the median and are
counted, because gates cannot be decided then. Still-open requests are listed beside the median, which
they would raise. A negative wait (clock moved back) is excluded and counted.

### 3. The command

```bash
magister vitals [--db magister.db] [--line NAME] [--since DATE] [--runs real|mixed|rehearsal]
                [--key-file FILE] [--include-small-groups] [--format text|json]
```

`--since`, `--key-file` and the default database work as in `magister costs`. One database per call.

**Real and simulated never mix.** Every run is in one group, and one call shows one group:

- `real` (default): live model and real people;
- `rehearsal`: simulated model, and simulated people or a **demo run**. `run_provenance` reports a demo run
  of the Control Room as "people real", although a script may decide in it (ADR 0020), so `vitals` also
  reads `run.started.demo` and `gate.decided.simulated_person`;
- `mixed`: the rest, for example real people with a simulated model.

The header counts the other groups. A chain with inconsistent provenance is in no group and is listed.
Waits in a rehearsal are fiction (the simulated clock moves one second per record): never shown.

| Chain | Behaviour |
|---|---|
| Altered, unreadable or badly signed | No number is read from it. Listed with its id and the reason, never hidden by a filter. Exit 2 |
| Open | Counted in "Open runs", and its decided gates count too. Exit 0 |
| Older version | Missing records mean no such event; missing fields are "?". Before ADR 0008 a Control Room run cannot be told from a rehearsal and stays there: a real run can be missed, a rehearsal never passes for real |
| Without `--key-file` | Same limit as `audit verify`: a consistent rewrite is not detected. The header says signatures were not checked |

Exit codes as in `costs`: **0** all verified, **2** at least one chain did not verify, **1** bad input: no
database, not an audit database, locked, no runs. A database with only other groups gives 0 and says so.

**Opening read-only.** SQLite URI `mode=ro`, never `immutable`. The present `SqliteAuditStore`, which `costs`
and `verify` use, runs its `CREATE TABLE` on opening: on another SQLite file it adds the audit table. A
small read-only reader with the same `records` and `run_ids` avoids that. One `SELECT` per run keeps locks
short and each chain consistent. A database left with a pending journal by a crash cannot be opened
read-only: the message says to start the server once.

**JSON**: `format: magister.vitals/1` (keys may be added; a removal or a new meaning raises the number),
the header's facts, and `lines[]` with `ends`, `open_runs`, `gates`, `andon`, `writes`. A value not shown is
`null` with a `withheld` reason, `too_few` or `small_group`, never zero.

**Example, invented data.** The numbers come from a throwaway script that applies the formulas above to
a synthetic database, seen on 18 December. It is not a real line and the command does not exist yet.

```text
EXAMPLE, SYNTHETIC DATA
Vital signs of monthly_brief: 14 real runs, 2 versions of the line
Not shown: 3 rehearsals, 0 mixed.  Not verified: 1 (run-23: record 2 was altered)
Signatures not checked (no --key-file).  Times are elapsed, nights and weekends included (UTC+01:00).

1 Ends         completed 9   failed 2   rejected 1   open 2
               failed at figures_check 2, both after an approval; rejected: gate not named
2 Open runs    run-09  stopped by the Andon      last record 7.9 days ago
               run-13  waiting at gate review    last record 47.0 hours ago
3 Gate waits             decided  open  median   shortest to longest   later day  weekend
               review         16     1   2.8 h    36 min to 2.8 days            4        2
               release        11     0   not shown: fewer than 3 people decided here
4 Outcomes     review    approved 13, sent back 2, edited 1; asked again in 3 of 13 runs
               release   not shown: fewer than 3 people decided here
5 Stops        budget_exceeded 1 (2.2 h)   connector_write_unknown 1 (still stopped)
  Writes       saved 9   unknown 1: look for the file of run-09
Cost and rework in money: magister costs report --line monthly_brief
```

A manager reads there: a check refused two approved runs, so it belongs before the gate; one file needs a look.

### 4. Privacy

- The signs describe lines, stations and gates. No output has a person's id, a count per person or an order
  of people, and there is no option for it. The `actor` of a decision is used only to count how many
  different people decided at a gate; that number is not printed.
- **Small groups.** Where one person decides at a gate, "the gate waits 20 hours" is a statement about that
  person. When fewer than **3** different people decided at a gate in the period, its waits and outcomes
  are not shown, and the rejected runs of the line are counted without naming any gate. No total over gates
  is printed: it would give the hidden number by subtraction. `--include-small-groups` shows them, with a
  warning in the output.
- This guards against careless use only: whoever reads the database can read every decision with its author.
  And with one gate and one approver, "failed after an approval" still points at someone.
- **For legal review, not legal advice:** measuring how work moves through people can count as monitoring
  workers, which many countries limit (information, agreement with worker representatives, purpose). Before
  use with employees, a lawyer should check the purpose, who sees the output, how long it is kept, and
  whether `--include-small-groups` may be used at all.

### 5. Limits of the first slice

It never writes, stops, approves or changes a run, adds no audit record, and changes no fingerprint or
chain. It emits no telemetry, like `costs`. **Out:** thresholds, colours and alarms; the three-band view;
reflexes; the Control Room page; new metrics; Postgres; comparison between periods; CSV. None is
indispensable: without real numbers any threshold is a guess. Later signs or reflexes need their own decision.

### 6. Accepted when

1. Database bytes are identical before and after a call, and a missing or foreign SQLite file is refused and
   not created or changed. A test proves that a write through the reader fails.
2. While another process appends for 10 seconds, every call succeeds and the writer gets no error.
3. On the recorded demo chains the numbers equal ones worked out by hand, among them: the rubber-stamp data
   run is "failed at `catalogue`, after an approval"; the absent one is open at `gate_profile`.
4. Altering one record removes that run from every number, lists it and gives exit 2, with any filter.
5. A demo run decided by a script never appears under `real`; a rehearsal shows no wait.
6. With 4 decided requests, or 2 deciders, the values are `null` with the reason; with 5 and 3 they appear.
7. No output in any mode holds a principal id, a note, an error text or an Andon text, tested with
   marked strings in every such field, control characters included.
8. A run that failed at restore after an earlier rejection is "no stop record", not "rejected".
9. Existing fingerprints and golden chains are unchanged, and `engine.py` is not in the diff.
10. A guide in English and Italian, `docs/audit.md` with the fields read (as `docs/finops.md` does), and a
    second-model review.

## What was checked for this ADR

With a throwaway script outside the repository, on 2026-12-22, on Windows:

- 14 chains from the simulated demos of five packs, the factory demo's chain, and 94 left by the
  repository's tests for saving, restart, hooks, orchestration and evaluation. The fields used are there,
  and the one altered chain was refused.
- The first formula was wrong: it blamed an old rejection for a run that failed at restore. Hence the
  "nothing follows it" rule and criterion 8. In at least ten test runs a failed run has no stop record.
- Demo runs of the Control Room are labelled "people real" by `run_provenance`, scripted decisions included.
- `mode=ro` refused writes and missing files. During 10 seconds of continuous appends: 420 appends, no error
  on either side, slowest append 0.34 s. An exclusive lock gives "database is locked";
  a journal left by a killed writer makes the read-only open fail, and a normal open repairs it.
- Verifying and reading a 42-record chain 1,000 times took under a second, without the database reads.

**Not checked:** any run with real people; Linux and macOS; complete SDLC and SDD runs (their check runner
needs Linux); very large databases; the legal points.

## Predictions, written before any real data

1. In the first 30 real runs the longest wait of a gate is at least 5 times its median, and most of the long
   ones cross a night or a weekend.
2. At least one of those runs fails after an approval.
3. With the default rule, at least half of the gates are withheld as small groups.
4. The slice needs under 450 lines of product code and no change to the engine.

**Exit rule.** After 30 real runs, or 8 weeks of use, ask which decision each sign changed. A sign that
changed none is removed; if none did, the command goes and reflexes are not built. If the slice needs an
engine change or passes 700 lines, stop and come back here.

## The strongest argument against

With a handful of runs and two or three people, everybody already knows where work waits. The small-group
rule then hides the most interesting numbers, so the first users may see mostly "not shown", while `costs
report` and the Control Room cover much of the rest. This is true today. The answer is modest: signs 1, 2
and 5 work from the first run, the slice is removable, and any later reflex would otherwise rest on opinions.

## Alternatives

- **Do nothing.** Free, and right if real use stays at a few runs. Where people's time goes stays unknown.
- **SQL on the database.** Good for one question. It skips verification, mixes demo and real runs, and
  prints names unless each author remembers not to.
- **Existing metrics plus `magister.gate.wait`.** Right for alarms in production and still worth doing. It
  needs a collector, starts from the day it is installed, and is not evidence.
- **Extend `costs report`.** Fewer commands, but its rows are money per station and its privacy rule differs.
  Its date parsing and the verification are reused instead.
- **A Control Room page first.** It fixes the layout before anyone knows which signs matter.

**Effort.** One module, one CLI entry, one test file, one guide in two languages: 300 to 450 lines of code
and as many of tests, in one implementation session plus the second-model review. No new dependency.

## Decisions for the Architect

| # | Decision | Recommendation |
|---|---|---|
| 1 | Build the read-only command as described, as a separate command and not inside `costs`? | **Yes** |
| 2 | These five signs, with cost left to `costs report` and person-related signs excluded? | **Yes** |
| 3 | Show only `real` runs by default, and count demo runs as rehearsals whatever their provenance says? | **Yes** |
| 4 | Withhold waits and outcomes of a gate decided by fewer than 3 people, with an explicit option to show them? | **Yes.** Stricter: no option at all. Looser: a warning only |
| 5 | Minimum of 5 decided requests for a median, counts and never percentages? | **Yes** |
| 6 | Elapsed time with "later day" and "weekend" counts, no working-hours calendar? | **Yes** |
| 7 | Keep thresholds, alarms, reflexes and the Control Room page out until the exit rule has been answered? | **Yes** |
| 8 | Require a legal check before it is used on employees' work? | **Yes**, on the points in section 4 |
