# Glossary

[Italiano](glossary.it.md)

The words Magister uses, in plain language. Magister borrows them from a factory floor: AI
agents work on a production line, and people stand at the points where a decision matters.
For more depth, read [Concepts](concepts.md) and [Guarantees](guarantees.md).

Each term has a fixed anchor (for example `glossary.md#gate`), the same in the Italian page.

<a id="line"></a>
## Line

A piece of work described as a sequence of steps, written in a YAML file: for example "read the
sales exports, clean them, check them, publish them". The line also sets the budget. The engine
checks the file when it loads it and refuses a line that breaks its rules.

<a id="station"></a>
## Station

One step of a line. A station is done by an AI model, by ordinary code, or by a person. Each
station has a [kind](#kind).

<a id="kind"></a>
## Kind

What sort of station it is. There are four:

- **agent**: an AI model produces something (a draft, a proposal).
- **inspector**: an AI model checks other stations' work and gives advice.
- **tool**: ordinary code, which always does the same thing with the same input.
- **gate**: a person decides.

Agents and inspectors can only read. Only tools can change anything outside the run.

<a id="side-effect"></a>
## Side effect

Anything a step does outside the run itself: writing a file, publishing a dataset, sending a
message, opening a pull request. Every tool must declare whether it only reads (`read`), writes
(`write`) or reaches another system (`external`). The engine refuses any line in which AI output
that no person approved could reach a `write` or `external` step.

<a id="parallel-group"></a>
## Parallel group

Consecutive steps of one run that work at the same time, because the line says so
(`parallel: <name>`, [ADR 0016](adr/0016-parallel-stations-in-one-run.md)): for example three
reviewer agents reading the same dossier. They only read, none reads another and no gate is among
them; nothing after them starts until all have finished (the join). Before they start, their
worst case must fit in the run budget; an Andon or a failing member stops them all. Their records
interleave in the run's single audit chain.

<a id="gate"></a>
## Gate

A stop on the line where a person must decide: approve, reject with a note, or edit. A rejection
sends the work back with the note. No agent can skip a gate. In the Control Room the decision is
tied to the exact content the person saw: if the content changed in between, the decision does
not count.

<a id="run"></a>
## Run

One execution of a line, from start to end. A run has a status (running, waiting at a gate,
stopped, completed, rejected, failed), a cost and its own [audit chain](#audit-chain).

<a id="pack"></a>
## Pack

A separately installed Python package that brings one business domain: its lines, its code and
a demo. The engine knows no domain; packs do. Examples on `main`: data, spec, pm, sdlc.

<a id="andon"></a>
## Andon

The cord that stops the line, named after the one on a Toyota assembly line. A person can stop
one run or all runs at any time. The engine also pulls it by itself when the next model call
could exceed the [budget](#budget). A run stopped for budget restarts only when someone adds
budget.

<a id="budget"></a>
## Budget

The most money a run may spend on model calls. Before each call the engine adds what the run
has spent to the worst case of the next call, and refuses the call if that would exceed the
budget. With a real model, each provider also has its own spending cap, and a run with no limit
on spending is refused at the start. In the demos the model and its costs are simulated.

<a id="audit-chain"></a>
## Audit chain

The record of a run: every step, model call and human decision, in order. Each record carries a
fingerprint (a SHA-256 hash) of the one before it, so changing or deleting a record in the
middle breaks the chain. `magister audit verify` checks it. On its own it cannot detect that the
whole database was replaced or cut short; for that, keep the last fingerprint somewhere else
([Audit trail](audit.md)).

<a id="provenance"></a>
## Provenance

Where something came from: which station made it, from which inputs, with which model and
version, at what cost, and who approved it. Each run also records whether its model was
simulated and whether its people were simulated, separately, so a rehearsal is never mistaken
for real work.

<a id="separation-of-duties"></a>
## Separation of duties

No one approves their own work. The person who started a run cannot approve it, a person who
edited something cannot approve their own edit, and AI agents and system accounts can never
decide at a gate.

<a id="architect"></a>
## Architect

The person who designs a line: its stations, gates, rules and budget. The Architect also takes
the design decisions recorded as ADRs.

<a id="validator"></a>
## Validator

The person who decides at gates: reads what the agents produced and approves, rejects with a
note, or edits it.

<a id="manager"></a>
## Manager

The person who watches cost, status and problems, can stop the line (Andon) at any time, and can
add budget to release a stopped run.
