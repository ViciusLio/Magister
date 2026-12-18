# Governed spec-driven development

Spec-driven development (SDD) writes down *what* to build (requirements), *how* (design) and
*in which steps* (tasks) before an agent writes code, and keeps those documents next to the
code. Several tools now support it. This page says what two of them do today, what Magister
adds, and how the `sdd_feature` line of the SDD pack (`packs/sdd`, [ADR 0015](adr/0015-governed-sdd-pack.md),
Accepted) uses those ideas.

The comparison below was written from the tools' public documentation, **read on
2026-12-17**. Tools change quickly: check the linked pages before relying on a detail. Where
the documentation did not say something, this page says so instead of guessing. Kiro and Spec
Kit are named only to compare; Magister is not affiliated with either.

## What the tools do (as documented on 2026-12-17)

### AWS Kiro

Sources: [Specs](https://kiro.dev/docs/specs/) (page dated 2026-12-15),
[Feature specs](https://kiro.dev/docs/specs/feature-specs/) and
[Requirements-first](https://kiro.dev/docs/specs/feature-specs/requirements-first/)
(2026-11-15), [Best practices](https://kiro.dev/docs/specs/best-practices/) (2026-09-25),
[Steering](https://kiro.dev/docs/steering/) (2026-12-15), [Hooks](https://kiro.dev/docs/hooks/)
and [Hook types](https://kiro.dev/docs/hooks/types/) (2026-11-15, 2026-12-16),
[Permission modes](https://kiro.dev/docs/ide/chat/autopilot/) (2026-11-10),
[Correctness](https://kiro.dev/docs/specs/correctness/) (2026-08-04).

- **Specs.** A spec is a folder `.kiro/specs/<name>/` with `requirements.md` (or `bugfix.md`
  for a bugfix spec), `design.md` and `tasks.md`. Requirements are user stories with
  acceptance criteria in **EARS** notation (`WHEN <event> THE SYSTEM SHALL <behaviour>`).
  The design covers architecture, components, data models, error handling and a testing
  strategy. Tasks are discrete, trackable items with dependencies; optional sub-tasks are
  marked.
- **Workflow.** Requirements-first (requirements, design, tasks) or design-first; a "quick"
  variant produces all three without stopping. In the requirements-first flow the user reviews
  and confirms each phase. The documentation describes this as the workflow, not as a check
  enforced by code, and we found no description of a record of who confirmed what.
- **Steering.** Markdown files in `.kiro/steering/` (workspace) or `~/.kiro/steering/`
  (global); the foundation files are `product.md`, `tech.md` and `structure.md`. Front matter
  sets when a file is included: always (default), when a file pattern matches, manually, or
  automatically by description. `AGENTS.md` is also read.
- **Hooks.** JSON files in `.kiro/hooks/` that run a shell command or an agent prompt on
  events: file create/save/delete by the agent, prompt submit, agent stop, session start,
  before/after a tool use, before/after a spec task, and others.
- **Supervised and autopilot.** The page now lists three permission modes. *Supervised*
  pauses for approval after each turn that edits files, per hunk. *Accept file changes*
  (formerly "Autopilot") edits files without asking (it still asks before commands unless a
  rule allows them) and lets the user view and revert all changes afterwards. *Approve for me*
  lets a model decide on actions no rule covers.
- **Traceability.** The Correctness page describes a link between requirements and generated
  property-based tests. We did not find a requirement-to-task-to-check matrix, a coverage
  figure, or an approval log in the pages read. Whether acceptance criteria are numbered, and
  in which syntax tasks reference them, was **not** stated in those pages.

### GitHub Spec Kit

Sources: [repository README](https://github.com/github/spec-kit),
[documentation site](https://github.github.io/spec-kit/) ("last updated November 4, 2026"),
[command reference](https://github.github.io/spec-kit/reference/agentic-sdd.html),
[quickstart](https://github.github.io/spec-kit/quickstart.html), the templates
[spec](https://raw.githubusercontent.com/github/spec-kit/main/templates/spec-template.md),
[plan](https://raw.githubusercontent.com/github/spec-kit/main/templates/plan-template.md) and
[tasks](https://raw.githubusercontent.com/github/spec-kit/main/templates/tasks-template.md),
[releases](https://github.com/github/spec-kit/releases) (latest v1.5.1, 15 December).

- **Commands.** Run inside a coding agent: `/speckit.constitution` (project principles),
  `/speckit.specify` (the spec), `/speckit.clarify`, `/speckit.plan` (technical plan),
  `/speckit.checklist`, `/speckit.tasks`, `/speckit.analyze` (read-only cross-artifact
  consistency report), `/speckit.implement`, `/speckit.converge`. Newer agents use the
  `/speckit-specify` skill form. Extensions add bugfix and assessment commands.
- **Files.** Per feature, `spec.md`, `plan.md` (with research, data model, quickstart and
  contracts alongside) and `tasks.md`, in a `specs/<number>-<feature>/` folder.
- **Formats.** The spec template uses functional requirement ids (`FR-001`), success
  criteria (`SC-001`) and prioritised user stories with Given/When/Then acceptance scenarios.
  Tasks are checkbox lines with an id (`T001`), an optional parallel marker and a user-story
  label, grouped in phases (setup, foundational, one per story, polish). The task template
  does not reference requirement ids.
- **Enforcement.** The plan template has a "Constitution Check" marked as a gate, whose
  content comes from the project's constitution; it is evaluated by the agent. `analyze` is
  read-only; `implement` asks before continuing when checklist items are unchecked. The
  documentation does not claim gates enforced by code; community extensions add policy checks.

## What Magister adds

Both tools structure the *conversation* with a coding agent. Their phases are prompts and
conventions: a person is asked to look, but nothing outside the agent stops a skipped review,
records who approved what, or refuses to release code whose acceptance criteria were never
checked. Magister's engine is that "outside":

| Concern | Kiro / Spec Kit (as documented) | Magister `sdd_feature` |
|---|---|---|
| Phase approvals | the user confirms in chat; a quick mode skips them | a **gate per phase**, enforced by the engine; a line without the gate before an external step does not load ([guarantees](guarantees.md)) |
| Who approves | the person in the session | **separation of duties**: the person who started the run cannot approve it; an edit needs a second person |
| Record | the files in the repository, version control | **hash-chained audit** of every artifact, model call, prompt hash, cost and decision, bound to the content the person saw (ADR 0009) |
| Rework | edit the documents and re-run | a rejection returns the run to an earlier station **with the reviewer's note**; every later step and gate runs again on the new version |
| Coverage | `analyze` reports (Spec Kit); requirement-linked tests (Kiro) | a **deterministic traceability matrix** (requirement, criterion, task, file, check case) and a release rule: no publish below 100% of criteria with a passing check |
| Cost | the agent's account | per-run **budget**, refused before a call that could exceed it |
| Stop | interrupt the agent | **Andon**: a person with the right stops one run or all runs; it also fires by itself before a model call that would exceed the budget |
| Steering | included in prompts | read by a tool, **hashed and recorded**; agents get it as delimited data |

What Magister does **not** add: it is not an IDE, it does not edit your working tree, and its
checks are only as good as the check cases the architect wrote (see "Limits").

## Ideas adopted

- **Three documents with stable ids** (from both tools). Requirements carry ids `REQ-1`,
  criteria `REQ-1.AC-2`, tasks `T-3`. Ids are sequential and checked, so a criterion id names
  one criterion. The id syntax is Magister's own.
- **EARS acceptance criteria** (Kiro). Each criterion must match an EARS pattern (ubiquitous,
  event, state, optional, unwanted or complex); the check is structural and linear-time
  (`packs/sdd/src/magister_sdd/ears.py`). It cannot tell whether a criterion is *true*.
- **Kiro folder layout** for the published spec: `.kiro/specs/<name>/requirements.md`,
  `design.md`, `tasks.md`, plus `traceability.md`. The content is plain Markdown in
  Magister's own format; Spec Kit users can read it, but its file names differ (`spec.md`,
  `plan.md`).
- **Steering files** (Kiro): `product.md`, `tech.md`, `structure.md` in `.kiro/steering/` of
  the repository. The `steering` station reads them (regular files only, no links, size
  limits), records each file's SHA-256 and a combined hash, and passes the text to the agents
  as data. Front-matter inclusion modes are not implemented: every steering file is included.
- **Tasks that name what they serve** (an addition): every task lists the requirement or
  criterion ids it serves, the earlier tasks it depends on and its files. A task box is ticked
  in the published `tasks.md` only when every criterion it serves has a passing check in that
  run, never because a model says it is done.
- **Checks linked to criteria** (an addition): each case of an architect's check file says
  which criteria it verifies (`"verifies": ["REQ-1.AC-2"]`).
- **Self-report against evidence** (an addition): the coding agent's own "done" is recorded
  and compared with the checks, never used to tick a task (see below).

Not adopted: hooks that run commands on file events (in Magister a side effect is a declared
tool station behind a gate, never a trigger), the constitution as a prompt-level gate (the
Magister equivalent is the line definition and the engine rules), and quick modes that skip
phases.

## Supervised, autopilot, and why there is no autopilot here

Kiro's modes decide **how often a person is asked** while an agent edits files. In Magister
that question is answered by the line, not by a mode: AGENTS.md principle 1 says a gate
cannot be skipped by an agent and a configuration flag defaults to "gated". So:

- Magister is always "supervised" **at the gates**: requirements, design, tasks, code and
  release each wait for a person, every time. There is no flag to approve them automatically.
- Between gates the agents work without asking, like an autopilot, but they **cannot act on
  anything**: AI stations have no side effects by construction; only tool stations do, and only
  after a gate approved every AI output they depend on.
- A person who approves everything without reading (the demo's `rubberstamp` persona) gets
  the same release rule as everyone else: `publish` recomputes the matrix and refuses while
  a criterion lacks a passing check.

Fewer gates for low-risk work would be a different line definition, reviewed as an ADR, not a
runtime mode.

## The `sdd_feature` line

```
request ─ steering ─ requirements ─ [gate_requirements] ─ design ─ [gate_design] ─ tasks ─ [gate_tasks]
  ─ implement ─ [gate_code] ─ checks ─ traceability ─ [gate_release] ─ publish
```

| Station | Kind | Does |
|---|---|---|
| `request` | tool | validates the feature request (key, title, allowed files, chosen checks); hashes the allowed files and check files (the base) |
| `steering` | tool | reads and hashes the steering files |
| `requirements` | agent | numbered requirements, EARS criteria with ids |
| `design` | agent | components (each naming requirement ids and files), data, interfaces, risks |
| `tasks` | agent | ordered tasks: what they serve, dependencies, files (only files the design names) |
| `implement` | agent | one patch for all tasks (only files the tasks name) |
| `checks` | tool, external | runs the architect's check files on a throw-away copy, out of process (SDLC runner) |
| `traceability` | tool | the matrix, coverage, blockers and the exact release (documents and PR) with its hash |
| `publish` | tool, external | rebuilds the release, refuses any difference or blocker, writes the spec and PR to the outbox |

**Spec rework.** `gate_design` and `gate_code` send a rejection back to `requirements`;
`gate_tasks` back to `design`; `gate_requirements` to `requirements`. Each gate allows two
rejections, the third ends the run. The engine gives each gate one fixed target; letting the
reviewer choose the target is proposed in ADR 0015. The reviewer's note reaches the target
agent, and the pack carries it in the approved artifact (`rework_notes`) to every later agent.

**Release rule.** `publish` refuses when any criterion has no check case, any case for a
criterion fails, a check file did not pass, a check case verifies an id the approved
requirements do not have, a task serves no requirement, or a requirement has no task.

**The agent says done, the checks say no.** Coding agents report their own progress ("all
tasks done, tests pass"), and tools that tick a task because the agent said so turn that claim
into the record. Here the `implement` agent also states, per task, `claimed_status`
(`done`, `partial`, `not_done`), `claimed_checks_passing` and a note. The claim is data and is
never trusted:

- it is parsed leniently: a missing or malformed claim never fails the run, the task is marked
  `no claim`, and malformed entries are counted;
- the deterministic `traceability` station compares each claim with the evidence (the check
  results of the criteria the task serves) and names every disagreement: *claimed done, linked
  check failed*; *claimed checks passing, some failed*; *claimed done, criteria without a
  check*; and the understatements *claimed not done, evidence verified* and *claimed checks
  failing, all passed*;
- disagreements appear in the matrix shown at `gate_release` and in `traceability.md`, and
  the comparison is its own artifact of the traceability station (`self_report`), so its hash
  is in the audit chain and the release decision binds it (no new core record type);
- the run gets a **self-report accuracy**, claims confirmed over claims made (none made: not
  available), also in the PR payload, as a trust signal that cost and quality reporting can use
  later;
- a claim never changes a criterion's status or the release rule: evidence decides. A task box
  in the published `tasks.md` is ticked from the evidence, never from the claim.

In the demo, the first code has a boundary bug (`>` instead of `>=`) and the agent claims both
tasks done with passing checks. The matrix shows `0/2 claims confirmed` and, for each task,
*claimed done, linked check failed (REQ-1.AC-2)*. After the careful validator's rework, the
three new claims are all confirmed.

## Try it

```bash
pip install -e . -e packs/sdlc -e packs/sdd
magister demo sdd --persona careful      # spec rework at gate_code, then publish (exit 0)
magister demo sdd --persona rubberstamp  # approves everything; publish refuses (exit 1)
magister demo sdd --live                 # refused: checks not yet behind a proven boundary (exit 2)
```

The demo needs Linux or macOS (the check runner uses process groups and resource limits).

## Limits

- The checks run model-written code with the SDLC pack's runner, which is **not an isolation
  boundary** (ADR 0011): the code runs as your user. Live models are refused for the
  `implement` station, and `--live` is refused, until this pack's checks run behind the SDLC
  pack's check isolation boundary (ADR 0014) with a passing proof recorded in the run. No flag
  skips that proof (Architect decision, ADR 0015).
- A check proves only its listed cases. The matrix shows that every criterion *has* a passing
  case, not that the case tests the criterion well; that is the architect's judgement when
  writing `verifies`, and the validator's at `gate_release`.
- The EARS check is structural. "THE system SHALL be good" passes it.
- Check files name criterion ids before the requirements exist. If the requirements agent
  numbers them differently, the matrix shows unknown ids and the release is refused; the
  architect updates the check file (a new run, a new base).
- AI Act classification of this pack is not assessed (to be checked by legal review).
