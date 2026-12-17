# ADR 0015 — SDD pack: governed spec-driven development with traceability and spec rework

- Status: **Accepted** (Architect, 2026-12-17), after a second-model review (Sonnet) of
  PR #21, as AGENTS.md requires for a line that runs model-written code and declares two
  `external` side effects. The Architect's decisions are recorded under "Architect decisions
  (2026-12-17)".
- Date: 2026-12-17
- Depends on: ADR 0002 (gates, audit), ADR 0009 (gates bind what side effects act on),
  ADR 0011 (SDLC pack: path rules, patch format, out-of-process check runner)

## Context
An earlier review concluded that Magister is a substrate for *governed* spec-driven
development: tools such as AWS Kiro and GitHub Spec Kit structure requirements, design and
tasks, but (as documented, see [docs/sdd.md](../sdd.md), read on 2026-12-17) their phases
are agent conventions, without engine-enforced gates, separation of duties or a hash-chained
record. The same review named three gaps in Magister's SDLC line (ADR 0011):

1. acceptance criteria are not linked to checks, so the release gate cannot show coverage;
2. there is no requirements -> design -> tasks decomposition;
3. there is no spec rework: a downstream gate cannot send work back to the spec.

## Decision
Add `packs/sdd` (`magister-sdd`, 0.1.0b1), depending on `magister-sdlc` and reusing by import
its path rules (`magister_sdlc.paths`), patch format and PR text sanitiser
(`magister_sdlc.handlers`) and out-of-process check runner (`magister_sdlc.checks.run_check`).
No file of `packs/sdlc` and no core file changes. One line, `sdd_feature` v1:

```
request ─ steering ─ requirements ─ [gate_requirements] ─ design ─ [gate_design] ─ tasks ─ [gate_tasks]
  ─ implement ─ [gate_code] ─ checks ─ traceability ─ [gate_release] ─ publish
```

1. **Decomposition with ids.** `requirements` (agent) produces numbered requirements whose
   acceptance criteria are EARS text with ids `REQ-n.AC-m` (sequential, checked). `design`
   (agent) names, per component, the requirement ids it serves and its files (only files the
   request allows, never a check file). `tasks` (agent) produces ordered tasks `T-n`, each with
   the ids it serves, dependencies on earlier tasks only, and files the design names.
   `implement` (agent) writes one patch for all tasks, only to files the tasks name. A model
   may not invent ids: a reference to an unknown id fails the station. Every step that acts on
   these artifacts re-validates the whole chain, because a person may edit any of them at a gate.
2. **Checks linked to criteria (gap 1).** The architect's check file is the SDLC format with one
   more field per case: `verifies`, the criterion ids the case is evidence for. It is data
   (`ast.literal_eval`), the patch may not touch it, and it is hashed at `request` and re-checked
   at `checks` and `publish`. `checks` runs each check file on its own throw-away copy with the
   SDLC runner; a case without a per-case result (early exit, import error, timeout) counts as
   failed, never as missing.
3. **Traceability matrix and release rule.** `traceability` (tool, deterministic) builds the
   matrix requirement -> criterion -> tasks -> files -> check cases, coverage (criteria with a
   check, criteria verified), and blockers: a criterion with no check, a failing criterion, a
   check file that did not pass, a check case verifying no approved criterion, a task with no
   requirement, a requirement with no task. It also builds the exact release (the four Markdown
   documents and the PR payload) and its hash. `gate_release` reviews that (ADR 0009).
   `publish` rebuilds the release from the approved artifacts, refuses any difference from what
   was approved, refuses while any blocker exists, refuses a changed base or check file, and
   writes `<outbox>/<KEY>/.kiro/specs/<slug>/{requirements,design,tasks,traceability}.md` and
   `<KEY>.pr.json` exclusively (a second release for a key is refused). The rule does not
   depend on people: a validator who approves everything cannot publish below 100%.
4. **Spec rework with what the engine allows today (gap 3).** The engine gives each gate one
   fixed `on_reject` target, and the line validator accepts a target only if no write or
   external station lies between it and the gate. The line uses: `gate_requirements` ->
   `requirements`, `gate_design` -> `requirements`, `gate_tasks` -> `design`, `gate_code` ->
   `requirements`, `gate_release` -> end. All stations between those targets and gates are
   read-only, so the line validates without a core change. A rejection re-runs every station
   from the target, and every later gate decides again on the new versions. The engine gives
   the note only to the target station; the pack copies a station's own notes into its output
   (`rework_notes`, deterministic, not model-written), so later agents receive them through
   approved artifacts. Each gate allows two rejections; the third ends the run.
5. **Steering.** `steering` (tool) reads `*.md` files from `.kiro/steering/` of the repository
   (architect-configurable; regular files only, no links, at most 10 files of 20 kB), records
   each file's SHA-256 and a combined hash in its artifact (so in the audit chain), and agents
   receive the text inside data delimiters.
6. **No autopilot.** Gates cannot be skipped by configuration (AGENTS.md principle 1), so the
   pack has no mode that approves automatically; docs/sdd.md explains how Kiro's supervised and
   autopilot modes map to gates.
7. **Live models.** `implement` refuses every non-simulated model, and `magister demo sdd
   --live` is refused with a message. There is no configuration that exempts a run (see the
   Architect decisions below): a live model will be accepted only once this pack's checks run
   behind the SDLC pack's check isolation boundary (ADR 0014) and a passing proof of it is
   recorded in the run. The spec stations would accept a live model (they run no code), but no
   live path is offered until the whole line can run one.
8. **Self-report against evidence.** `implement` also returns, per task, the agent's claim
   (`task_id`, `claimed_status` done|partial|not_done, `claimed_checks_passing`, `note`). The
   patch is validated strictly; the claims are set aside and validated one by one, so a missing
   or malformed claim never fails the station (the task is `no claim`, malformed entries are
   counted). `traceability` compares each claim with the evidence of the criteria the task
   serves and names each disagreement (claimed done with a failing linked check, claimed
   checks passing with a failure, claimed done with criteria without a check, and two
   understatements). The result is shown in the matrix at `gate_release`, published in
   `traceability.md`, and stored as its own artifact of the station (`self_report`), whose
   hash is in the audit chain; no core record type is added. The run's self-report accuracy
   (claims confirmed / claims made) is in the artifact and the PR payload, for later use as a
   trust signal in cost and quality reporting. Claims never change a status or a blocker.

## Architect decisions (2026-12-17)
Taken after the second-model review (Sonnet) of PR #21:

1. **No self-declared isolation.** The workspace flag `live_sandbox_verified` (a boolean the
   caller could set to let `implement` accept a live model) is removed. Accepting a live model
   for the code relies only on the real isolation proof: the audited record produced by the
   SDLC pack's boundary self-test (ADR 0014, PR #19), checked next to the model's answer, as
   the SDLC pack does. Until this pack runs its checks behind that boundary, live models are
   refused for the code. A test asserts that the workspace has no such field.
2. **Order of merge.** PR #21 merges after PR #19. When #19 is in, the pack imports the SDLC
   pack only from its public API, `magister_sdlc.api`, and the internal import shim
   (`magister_sdd/_sdlc.py`, every name of which `magister_sdlc.api` exports) is deleted.
3. **This ADR is accepted** with the decisions above.

## Proposed core change (not implemented): reviewer-chosen rework target
A reviewer at `gate_code` may find that the *design* is wrong, or that the *requirements* are;
today the line fixes one target per gate. Proposal: `on_reject` may be a list of earlier
stations (each satisfying today's rule), and `Engine.decide(..., decision=REJECT,
rework_to=<station>)` picks one of them (default: the first), recorded in `gate.decided`.
The validator rule, the retry bound and the feedback path stay as they are. This changes the
line schema and the decision record, so it needs its own review; until then the fixed targets
above apply.

## What this does not guarantee
- Everything ADR 0011 says about the check runner holds here: it is **not an isolation
  boundary**; approved code runs as the engine's user; a malicious patch can cheat from outside
  the check process and is stopped only by the person at `gate_code`.
- A check proves its listed cases only. 100% coverage means every criterion has at least one
  passing case whose `verifies` names it, as the architect wrote it; it does not mean the case
  tests the criterion well.
- The EARS check is structural (pattern and keywords), not semantic.
- Check files are written against criterion ids. If the requirements are numbered differently
  (for example after rework adds or reorders requirements), the matrix reports unknown ids and
  the release is refused until the architect updates the check file.
- The base binds only the allowed files and the check files. Steering files are hashed when
  read (the hash is in the audit chain) but not re-checked at `publish`; other repository files
  are not bound.
- The published Markdown is model text approved by people; control characters are replaced,
  nothing else is escaped. It is documentation, not instructions for a tool.
- AI Act classification of this pack is not assessed (Art. 6 and Annex III to be checked by
  legal review).

## Consequences
- A fifth pack. The demo runs offline with the simulated model; its tests that need the real
  runner are POSIX-only and run in `.github/workflows/sdd-pack.yml` on Linux.
- The pack depends on names in `magister_sdlc` (`paths`, `checks.CheckSpec`/`Case`/`run_check`,
  `handlers.Patch`/`patch_sha256`/`sanitise`/`MAX_FILE_BYTES`, `demo.shown_context`), imported
  only in `magister_sdd/_sdlc.py` (a test enforces it). These are internal SDLC modules today;
  when the SDLC pack publishes its public API (PR #19) the shim switches to it. A rename there
  breaks this pack's tests, which is the intended early warning. Both dependencies are pinned
  `>=0.1.0b1,<0.2`.
- The JSON this pack writes into approved artifacts carries a versioned format id
  (`magister.sdd.traceability/1`, `self-report/1`, `release/1`, `pr/1`). The id is part of the
  hashed content, so a later change of shape gets a new id instead of silently changing what an
  approved hash means.
- Next steps: switch to `magister_sdlc.api` and delete the shim when PR #19 is merged; run
  `checks` behind the ADR 0014 boundary and record its proof in the run, then allow `--live`
  with a low budget; reviewer-chosen rework target (above).

## Alternatives considered
- Extend the SDLC line instead of a new pack: rejected for now, the SDLC line is owned by
  another work stream and its fingerprint would change; the SDD line reuses its pieces instead.
- Let the model write the check cases: rejected, the evidence for a criterion would come from
  the same source as the code it judges. Checks stay architect-owned data.
- Compute coverage in an AI inspector: rejected, the release rule must be deterministic and
  identical to what the person saw.
- Hooks on file events (Kiro): rejected, side effects in Magister are declared tool stations
  behind gates.
