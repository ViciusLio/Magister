# ADR 0004 — Pack demos and advisory AI outputs

- Status: **Accepted** (2026-12-04) by the Architect, with the wording changes the
  [evaluation of 2026-12-04](EVALUATION-2026-12-04.md) asked for (applied below, 2026-12-04).
  Proposed 2026-12-03.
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
  then drives a `write` or `external` station, unless a gate sits between them. A `read` tool
  may consume unreviewed AI output (it is `released`, and only side-effect stations are
  protected).
- Packs therefore either put a gate after an AI output that another agent must read (the
  data pack's `gate_profile` approves the profile before `propose_rules` reads it), or treat
  the output as **advisory**: generated tests and inspector verdicts inform the humans at the
  gates and the inspector. In the data pack, tools consume only tool output and human-approved
  artifacts; that is a **convention of the data pack**, not an engine rule (the engine allows a
  `read` tool to consume released AI output).
- Since 2026-12-03 the line validator also refuses, at load time, a station that reads a
  reviewed station before its gate (it used to load and always fail at run time).
- A possible relaxation was described in ADR 0005; it is **Deferred** and not implemented.
- `side_effect` is **declared by the line author**, and handlers are trusted code. A tool
  declared `read` that fetches a URL taken from unreviewed AI output is an exfiltration channel
  this rule does not see. Line authors must declare honestly, and a reviewer of a line must check
  what each `read` tool really does (see `docs/security/threat-model.md`).
- A deterministic tool that guards a write step must not reuse an AI-proposed artifact as its
  reference (an approved mapping can still be wrong). The data pack's `reconcile` reads the raw
  exports with schemas fixed in the pack and is only as strong as those schemas.

## Consequences
- Decisions 1 and 2 are unrelated; later ADRs keep one decision per record.
- New packs ship demos without touching the core.
- If a future line needs an AI-to-AI chain that drives a tool, it adds a gate in between, or
  a new ADR revisits the rule. The rule is not relaxed silently.
