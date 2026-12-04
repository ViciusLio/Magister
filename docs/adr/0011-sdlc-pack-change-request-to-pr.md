# ADR 0011 — SDLC pack: from change request to pull request under human control

- Status: **Proposed** (2026-12-04), awaiting Architect approval and a second-model review
  (it runs model-written code in a subprocess and adds an `external` side effect: AGENTS.md).
- Date: 2026-12-04
- Depends on: ADR 0002 (gates, audit), ADR 0004 (advisory AI outputs), ADR 0007 (live
  adapters, budget), ADR 0009 (gates bind what side effects act on)

## Context
The "agent factory" programme targets the software lifecycle: specs, code translation,
re-engineering, test generation, release. Its draft architecture lists many agents (Knowledge
Graph Curator, Code Translator, Testbook, Re-engineering, Test Automation, Release Manager)
plus a human-in-the-loop gateway, budget control and tracing. Magister already provides the
last three as engine guarantees, but ships only a data pack. Without a pack that touches code,
repositories and CI, the factory cannot use Magister for its main case.

## Decision
Add `packs/sdlc` (`magister-sdlc`) with one reference line, `change_request_to_pr` v1:

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
 tool    agent    human       agent     human          tool       inspector     tool            human        tool (external)
```

1. **Scope comes from the ticket, not the model.** `ticket` lists `allowed_paths`; `spec` and
   `patch` are refused if they name any other file. Paths are validated (no `..`, no absolute,
   no hidden files).
2. **Two content gates.** A person approves the spec, then the code. A rejection note returns
   to the agent through `compose_prompt` feedback, so the revision provably depends on it.
3. **Checks run on a throw-away copy.** `sandbox_test` copies the repository to a temporary
   folder, writes the approved patch there, runs the ticket's check script with a fixed
   interpreter (`-S`), no shell, a stripped environment and a timeout. Side effect `read`: the
   real repository is never written.
4. **The release gate reviews a deterministic summary** (`change_summary`: files, line counts,
   per-file and patch hashes, check result), as ADR 0009 requires. The AI `review` is advisory.
5. **`open_pr` re-checks, independent of people.** It refuses unless the patch hash matches the
   one tested and summarised and the checks passed. A careless validator cannot ship a failing
   patch (demo persona `rubberstamp`).
6. **Bitbucket is simulated** by a local outbox (`<KEY>.pr.json`). A real adapter comes with
   MCP tool support (roadmap), behind the same refusal rules.

## What this does not guarantee
- **`sandbox_test` is not an isolation boundary.** Approved model-written code runs as the
  engine's user, with network access the host allows. Until out-of-process handlers exist
  (roadmap, Phase 1), run this line only on hosts where that is acceptable, or point the check
  at a container runner. This must be listed in `docs/guarantees.md` before any live use.
- Check scripts belong to the repository: the line trusts them. A patch may not edit them
  (they are outside `allowed_paths` in the reference ticket); packs must keep it so.
- A whole-file replacement patch is simple to verify but costly on large files; a unified-diff
  format is a later version of the line (new fingerprint).

## Consequences
- The factory's agents map onto stations of SDLC lines; Testbook and Test Automation become
  check stations, Release Manager becomes `gate_release` + `open_pr`, Re-engineering a variant
  of `patch` with a spec from a knowledge source.
- Next steps, in order: MCP tools (Jira read, Bitbucket PR, Jenkins build) as `tool` handlers;
  out-of-process sandbox; a hosted line in the Control Room once live models are allowed there;
  AI Act note (a coding assistant is not high-risk by default; flagged for legal review).

## Alternatives considered
- One "coding agent" station with tool calling that edits the repo itself: rejected, it puts
  a write side effect inside an AI station, which the engine forbids by design.
- Running checks only in CI after the PR: kept as an extra layer, not a replacement; the gate
  should see check results before releasing an external side effect.
