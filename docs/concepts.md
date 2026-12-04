# Concepts

Magister borrows its vocabulary from a factory floor. Eight words are enough.

## Line
A **line** is a production process written as data (YAML): an ordered list of stations, a
budget, and the rule that people who start a run cannot approve it. A line is validated when
loaded and frozen when a run starts; its fingerprint is checked while the run is live.

## Station
A step on the line. There are four kinds:

| Kind | Who does it | Can have side effects? |
|---|---|---|
| `agent` | an AI model produces an artifact | no, read only |
| `inspector` | an AI model checks other artifacts (advisory) | no, read only |
| `tool` | deterministic code (reads, writes, calls out) | yes, must declare `read`, `write` or `external` |
| `gate` | a human decides | none |

The rule that matters: **an AI station can never act on the world.** Its output must pass a
gate before a tool can use it.

## Artifact
What a station produces: canonical JSON with a content hash, who or what made it, from which
inputs, and its status (`proposed`, `approved`, `released`…). A station only reads approved or
released artifacts. Output of a gated station stays `proposed` until a human approves it, and a line is refused at load time if unreviewed AI output could reach a station that writes or sends.

## Gate
A point where a person approves, rejects (with a note) or edits. A rejection can send the run
back to an earlier station with the note attached, up to a retry limit. A decision can be bound
to the hash of what the person saw (`seen_sha256`, required by the Control Room, optional in the
Python API): content cannot change between being shown and being approved. What a person
approves is what the gate reviews; in the Control Room the gate page also shows, and binds, what
the writing or sending steps after the gate will read
([ADR 0009](adr/0009-gates-bind-what-side-effects-act-on.md)).

## The three human roles
- **Architect** designs the line, its gates and budget.
- **Validator** decides at gates.
- **Manager** watches cost and status, stops and restarts the line.

Agents and system accounts cannot decide. The person who started a run cannot approve it, and
whoever edited an artifact cannot approve their own edit: it goes back to the gate for a second person.

## Andon
Named after the cord on a Toyota line. Anyone responsible can **stop the line**: for one run or
for all runs. It also fires by itself when the budget would be exceeded (checked before each
model call). A budget stop can only be released by adding budget.

## Run
One execution of a line. It has an audit chain, a status (running, awaiting a gate, stopped,
completed, rejected, failed) and a cost.

## Pack
A domain installed as a separate Python package: its line, handlers, demo and tests. The engine
knows nothing about retail, sales or HR; packs do. See [Packs](packs.md).

---
Next: [Getting started](getting-started.md) · [Guarantees](guarantees.md)
