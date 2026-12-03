# ADR 0004 — Pack demos and advisory AI outputs

- Status: **Proposed** (2026-12-03), awaiting Architect approval
- Date: 2026-12-03
- Depends on: ADR 0002, ADR 0003

## Context
ADR 0003 asks for `magister demo data`. The core must not know about any domain
(AGENTS.md, principle 2), and building the reference line on the engine of ADR 0002 showed a
consequence of its data-flow rules that pack authors need to know.

## Decisions

### 1. Demos are discovered through an entry point group
- Packs register demos in the entry point group `magister.demos`. The entry point name is the
  demo name; its object is a callable `main(argv: list[str]) -> int`.
- `magister demo` lists installed demos; `magister demo NAME ARGS...` passes `ARGS` unchanged.
- The core CLI only discovers and dispatches. Installed packages are trusted code, as handlers
  already are (see `docs/security/threat-model.md`).

### 2. Intermediate AI outputs are advisory unless a gate approves them first
- The engine refuses a line where AI output could reach a `write`/`external` station without
  an earlier gate reviewing it, transitively; and no station can read an artifact still waiting
  at a gate. Together these mean an AI station cannot feed another AI station whose output
  then drives a tool, unless a gate sits between them.
- Packs therefore either put a gate after an AI output that another agent must read (the
  data pack's `gate_profile` approves the profile before `propose_rules` reads it), or treat
  the output as **advisory**: generated tests and inspector verdicts inform the humans at the
  gates and the inspector, but tools consume only tool output and human-approved artifacts.
- Since 2026-12-03 the line validator also refuses, at load time, a station that reads a
  reviewed station before its gate (it used to load and always fail at run time).
- A possible relaxation is described in ADR 0005 (Proposed); it is not implemented.
- A deterministic tool that guards a write step must not reuse an AI-proposed artifact as its
  reference (an approved mapping can still be wrong). The data pack's `reconcile` reads the raw
  exports with schemas fixed in the pack and is only as strong as those schemas.

## Consequences
- New packs ship demos without touching the core.
- If a future line needs an AI-to-AI chain that drives a tool, it adds a gate in between, or
  a new ADR revisits the rule. The rule is not relaxed silently.
