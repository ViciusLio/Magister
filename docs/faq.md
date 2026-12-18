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
A per-line budget and per-provider caps checked before each model call against the worst case of
the next attempt, an automatic Andon, and a manual one. A run with a real model is refused at
start if nothing bounds its spend. A budget stop is released only by adding budget. See
[Real models](models.md).

## "Can I run it without sending data to anyone?"
The engine is a library and the Control Room runs where you put it. Model calls go wherever your
adapter sends them: the simulator sends nothing, a local model (Ollama, LM Studio) stays on your
machine, and a hosted provider receives the prompts ([Real models](models.md)).

## "Is it production ready?"
Not yet. It is a beta (0.1.0b1). Run state is in memory, handlers are trusted in-process code,
identity is basic, and real model providers have been tested mostly against a local fake server (only Anthropic for
real, where the data demo completes end to end: [first real-provider test](real-provider-test.md)).
The [threat model](security/threat-model.md) lists the limits; the [roadmap](ROADMAP.md) lists
what closes them, and the [production-readiness checklist](production-readiness.md) lists,
area by area, what the beta lacks for production.

## "What is the licence?"
Apache-2.0. The core and reference packs are open source; enterprise modules, if any, are distributed separately.
