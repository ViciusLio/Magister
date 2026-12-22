# Vital signs of a line

*[Italiano](vitals.it.md)*

`magister vitals` reads one audit database and answers "how is this line?" with four signs: how its
runs end, which runs are open and where they rest, how long work waits at each gate, and which stops
and file writes need someone. It works offline, only reads, and stores nothing
([ADR 0032](adr/0032-vital-signs-of-a-line.md)).

> **It does not judge people.** The signs describe the line. Do not use them to assess, compare or
> rank anyone. Measuring how work moves through people can count as monitoring workers, which many
> countries limit: **where employees' work is concerned, a legal check comes first**, on the purpose,
> on who sees the output, on how long it is kept, and on whether `--include-small-groups` may be
> used at all. This page is not legal advice.

```bash
magister vitals [--db magister.db] [--line NAME] [--since DATE] [--runs real|mixed|rehearsal]
                [--key-file FILE] [--include-small-groups] [--format text|json]
```

## Example

**EXAMPLE, SIMULATED DATA.** Real output of the command on seven runs of `magister demo data`
(simulated model and simulated people, four personas), copied into one database:

```text
Vital signs of the line, not of people. Runs shown: rehearsal 7
Runs not shown: real 0, mixed 0.
Global Andon (simulated people): none.
Signatures not checked (no --key-file).
No times: a rehearsal's clock is not a real one.

retail_sales_consolidation: runs 7, versions of the line 1
1 Ends         completed 2   failed 2   rejected 2   open 1
               failed at catalogue: 2, 2 after an approval
               rejected at gate_publish: 2
2 Open runs    retail-absent-seed7  waiting at gate gate_profile
3 Gate waits   gate_profile  6 decided, 1 open, asked again 0
               gate_rules  8 decided, 0 open, asked again 2
               gate_publish  6 decided, 0 open, asked again 0
4 Stops        none
  Writes       none

Cost, rework and decisions by station: magister costs report
```

## The four signs, and what to do with them

| Sign | What it says | What you can decide |
|---|---|---|
| **1 Ends** | How many runs completed, failed, were rejected or are open; at which station the failed ones stopped, and how many of them after a person had already approved something | Which station to fix first. If the failure was a check refusing, move the check before the gate |
| **2 Open runs** | Every run without a closing record, where it rests, and the age of its last record | Who has to act today: decide a gate, release an Andon, start a dead run again |
| **3 Gate waits** | Per gate: decided and open requests, how many asked again for the same gate of the same run, and the median, shortest and longest wait | Add an approver, notify differently, merge or move a gate |
| **4 Stops and writes** | Andon stops by cause, with the longest; results saved, not written or uncertain | Fix the budget or the connector; look for a file by hand |

Counts are never turned into percentages: with few runs a percentage looks more certain than it is.
Money, rework and decisions by station are in [`magister costs report`](finops.md).

## How to read it

- **Real and simulated runs never mix.** One call shows one group. `real` (the default) is a live
  model and real people. `rehearsal` is a simulated model with simulated people, or a demo run.
  `mixed` is the rest. The header counts the groups not shown.
- **No times in a rehearsal**: its simulated clock moves one second per record.
- **Waits are elapsed time**, nights and weekends included. Beside them: how many ended on a later day,
  touched a Saturday or Sunday, or overlapped an Andon. Days follow the time zone of the machine that
  runs the command, printed in the header. Magister knows nobody's working hours.
- **A median needs 5 decided requests.** Requests still open are counted beside it. A request never
  decided in a run that has ended is not shown.
- **"With no stop record"**: the run failed, and its chain does not say where. This happens to a run that
  could not be restored after a restart.
- **"By a person"** is an Andon someone pulled. Their reason is never printed. The global Andon is
  read from the engines' control chains and shown in the header; if one of those does not verify, it is
  "unknown". Engines with real people and engines with simulated people are read apart: a demo's global
  Andon never stops a real run.
- **"Stopped, unless the global Andon was released"** is a run in that unknown state.
- **`--since`** leaves out ended runs that started earlier. Open runs are always read, with their gates,
  stops and writes, so that an old one is not forgotten.
- **"Look for the file of"** a run: its last write is unknown or unresolved. See
  [Save approved results](save-results.md).

## Gates decided by few people

Where one person decides, "the gate waits 20 hours" is a statement about that person. So a gate shows
no number, only its open requests, when fewer than **3** different people decided there, or when one of them
decided more than half. The rejected runs of that line are then counted without naming any gate.

`--include-small-groups` shows them, with a warning in the output. Read the legal note above first.

**This does not make the output anonymous.** The shortest and the longest wait are each one person's
decision; two calls, before and after a decision, isolate it; an open gate with one approver points at that
person. And whoever can read the database can read every decision with its author.

What never leaves the command, in any mode: who decided, a count per person, notes, reasons and error
texts. It prints ids, codes and counts. Do not put a person's name in the id of a run, a line or a station.

## What it cannot tell

- Whether an open run is alive or its process died, or whether a person has opened the gate's page.
- Whether a station failed because a check refused or because of a fault: read the run for that.
- That a chain was cut at its end: it looks like an open run ([Audit trail](audit.md#what-it-cannot-prove-alone)).
- Whether a global Andon still holds. The chain keeps the last pull even when no engine does any more:
  after a restart without saved run state, or when an engine is gone for good. With two real engines on
  one database it cannot tell whose Andon it is: the last pull or release of either one counts for both.
  The header then says "pulled", and waits since that pull count as "during an Andon". Before looking for
  someone to release it, check the Control Room.
- The global Andon of a run started from the Python API with a `people_simulated` value different from its
  engine's. It is not matched to that run: a stopped run shows as waiting, and the header can say "none".
  The Control Room and `magister run` always use the same value, so they are not affected.
- Runs written before provenance was recorded (ADR 0008) by a Control Room look like rehearsals and stay
  there: a real run can be missed, a rehearsal is never shown as real.

## Trust and exit status

Only chains that verify give numbers. One that does not is listed with the reason, whatever the
filters. Without `--key-file` signatures are not checked, and the header says so; for a full check use
[`magister audit verify`](audit.md#verify-it).

| Exit | Meaning |
|---|---|
| 0 | every chain verified, also when all runs belong to another group |
| 2 | at least one chain did not verify: its numbers are left out |
| 1 | bad input: no audit database, one that [cannot be read](audit.md#a-database-that-cannot-be-read), no runs, a wrong date or key file |

## JSON

`--format json` holds the same values as the text, with `format: magister.vitals/1`; new keys keep the
number. Times are in seconds. A value that is not shown is `null`, never zero, and `withheld` says why:
`too_few` (fewer than 5 decided requests), `small_group`, or `rehearsal` (only the times are left out).
