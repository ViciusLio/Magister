# FAQ and objections

Short, honest answers to the questions sceptics, security teams and lawyers ask first.

## "A person clicking approve is theatre."
Sometimes it is. So the design does not rely on attention alone: the decision is bound to the
exact content shown, deterministic checks block errors even after approval, and every decision
is recorded. Try `magister demo data --persona rubberstamp`: the validator approves everything
and wrong data is still not published. What no software can do is make someone read.

## "Is this not just LangGraph, CrewAI or similar?"
Those orchestrate agents. Magister governs them: gates, audit, budget and stop that the engine
enforces rather than the agent promising. It is a young project with its own engine; adapters for
existing tools and models are on the [roadmap](ROADMAP.md).

## "Does it make me AI Act compliant?"
No. It provides record-keeping, oversight and transparency features and maps them to articles
([AI Act](ai-act.md)). Compliance is an assessment of your deployment.

## "GDPR Art. 22 and SCHUFA: is a human gate enough?"
It makes human involvement demonstrable. Whether it is meaningful for your case is a legal
question for you and your adviser ([AI Act](ai-act.md)).

## "What if the audit database is tampered with?"
Edits and deletions break the hash chain and are caught by `magister audit verify`. A full
rebuild or truncation by someone with write access needs an HMAC key and an externally stored head
to detect ([Audit trail](audit.md)).

## "Can an agent skip a gate?"
Not in the way that matters. Output of a station a gate reviews stays unreadable until a person approves it, the line stops at the gate by position, and a line is refused at load time if unreviewed AI output could reach a station that writes or sends. Unreviewed AI output can still feed read-only stations, where it is advisory.
Agents and system accounts cannot decide at all.

## "What stops runaway cost?"
A per-line budget checked before each model call, an automatic Andon, and a manual one. A budget
stop is released only by adding budget.

## "Can I run it without sending data to anyone?"
The engine is a library and the Control Room runs where you put it. Model calls go wherever your
adapter sends them. Today only the simulated model ships; real model adapters are planned.

## "Is it production ready?"
Not yet. It is pre-alpha (0.0.x). Run state is in memory, handlers are trusted in-process code and
identity is basic. The [threat model](security/threat-model.md) lists the limits; the
[roadmap](ROADMAP.md) lists what closes them.

## "What is the licence?"
Apache-2.0. The core and reference packs are open source; enterprise modules, if any, are distributed separately.
