# ADR 0011 — SDLC pack: from change request to pull request under human control

- Status: **Proposed** (2026-12-04), awaiting Architect approval. A second-model adversarial
  review was done and its findings fixed (see "Review"); the line runs model-written code in a
  subprocess and declares two `external` side effects (AGENTS.md).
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
Add `packs/sdlc` (`magister-sdlc`) with one reference line, `change_request_to_pr` v2 (v1 was
replaced after the adversarial review below; the fingerprint changed):

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
 tool    agent    human       agent     human      tool (external)  inspector     tool            human        tool (external)
```

1. **Scope comes from the ticket, not the model.** `ticket` validates the ticket with a pydantic
   model (key `^[A-Z][A-Z0-9]{1,9}-[0-9]{1,7}$`, bounded title, description and number of
   `allowed_paths`, no other fields); one bad entry refuses the whole ticket. One path rule
   (`paths.py`) is used everywhere: relative, `/`-separated, no `.`/`..`/empty segment, no
   dot-prefixed segment, no leading dash or trailing dot, no compiled Python, no symbolic link
   on disk, regular files only. `spec` may name only allowed files; `patch` only files the
   approved spec names; duplicate paths are refused.
2. **The base is recorded and bound.** `ticket` records the SHA-256 of every allowed file and
   of the check file, and nothing else: other files of the repository, including modules the
   tested code imports, are not bound and may change between the ticket, the check and the PR.
   `sandbox_test` checks the copy it tests against it, `open_pr` checks the
   real repository against it; either refuses on a difference. Base and check identity appear
   in `change_summary` and in the PR.
3. **Two content gates.** A person approves the spec, then the code. A rejection note returns to
   the agent through `compose_prompt` feedback. Ticket and source text are delimited in prompts
   as data. A person may edit the patch at `gate_code` (a second person approves the edit): the
   patch hash is never stored by the agent; every acting step re-validates the approved patch
   (pydantic, scope, spec files, duplicates) and recomputes its hash, so a legitimate edit ships
   and a scope-escaping edit is refused.
4. **Checks run out of the engine's process, on a throw-away copy, and are judged in the engine.**
   The check is architect configuration: a ticket can only pick one of `Workspace.checks`, a file
   in the repository that the patch may not touch. It is *data* (a `CHECK` literal: module,
   function, argument type, cases), read with `ast.literal_eval` and never executed. A separate
   runner process (`python -I -S -B`, so only the standard library plus the repository, appended
   after the standard library) receives only the inputs, never the expected values, and writes
   `str(result)` per case with a per-run nonce. The engine compares; the run passes only with the
   nonce, one result per case, every result equal to the expected text, and exit code 0. Exiting
   early (`sys.exit(0)`), faking equality (`__eq__`) or printing "PASS" proves nothing.
   The copy skips `.git`, `__pycache__`, compiled Python, special files and the check file, keeps
   symbolic links as links and has file and byte limits. The runner has stdin closed, its own
   session (process group killed on exit and timeout, plus a best-effort kill of processes still
   carrying the run's environment marker), output to a file capped by `RLIMIT_FSIZE`, rlimits on
   CPU, address space, open files and processes (set in the runner before any repository code is
   imported, because `preexec_fn` is unsafe in a threaded host), and a stripped environment. Raw
   output is never kept or sent to a model; only per-case results are.
   `sandbox_test` is declared `side_effect: external`: it runs approved code that could act on
   the host. The line still validates (both AI inputs are reviewed by earlier gates).
   The station name `sandbox_test` is historical: it is not a sandbox, and the Architect may
   decide to rename it (`run_checks`) before acceptance, because a rename changes the line
   fingerprint.
5. **The release gate reviews the exact pull request** (`change_summary`: the PR payload with
   title and description with common mentions, links, images and HTML tags removed (best
   effort, one pass: not a defence against crafted markup; a real Bitbucket adapter must escape
   on its side), branches, files, unified diffs, patch, base and check hashes, check result, and the payload's hash), as ADR 0009
   requires. The AI `review` is advisory.
6. **`open_pr` re-checks, independent of people.** It re-validates the patch, rebuilds the PR
   payload and refuses any difference from the approved summary, refuses failed checks and a
   changed base, and creates `<KEY>.pr.json` exclusively inside the outbox (a second run for the
   same key is refused, never overwrites). A careless validator cannot ship a failing patch
   (demo persona `rubberstamp`). The demo binds every decision with `seen_sha256` and
   `seen_context_sha256` (ADR 0009). Its `shown_context` computes the context hashes from the
   run (the current artifacts the write and external steps after the gate will read, and the
   initial data); the demo script never looks at that content, so the hashes show the binding
   mechanism, not that anyone read the context. ADR 0009 says the demo personas send no context
   hashes; that was written for the data pack's demo and does not hold for this one.
7. **Live models are refused** by the pack (any answer whose provider is not the simulator fails
   the station) until an out-of-process sandbox exists. The refusal happens after the first
   answer, so up to two bounded calls (the answer and one JSON repair) may be billed.
8. **Bitbucket is simulated** by a local outbox. A real adapter comes with MCP tool support
   (roadmap), behind the same refusal rules.

## What this does not guarantee
- **`sandbox_test` is not an isolation boundary.** The approved code runs as the engine's user:
  it can read and write anything that user can (files outside the copy, the original repository,
  the outbox), use the network the host allows, and read the engine's environment through
  `/proc/<ppid>/environ` (API keys included). As root, `RLIMIT_NPROC` is not enforced and a
  forked process that clears its environment escapes the reaper. The rlimits are Linux-tested;
  elsewhere the runner may refuse to start (the check then fails closed).
- **The check proves less than "correct".** It proves that the patched function returned the
  expected text for the listed inputs in a process that did not know the expected values. A
  patch that hard-codes the cases, or a malicious patch that reads the check file from the
  original repository or writes a fake PR straight into the outbox, is stopped only by the person
  at `gate_code`. Read the code before approving it.
- The check files belong to the architect: the line trusts them, and refuses a ticket that lets
  the patch change one.
- **Approving at `gate_code` gives the patch the engine user's privileges**: on a server (once the
  line is hosted) that includes the audit key and the audit database. One validator can do it. The reviewer sees
  whole files, not a diff. Per-case results are written by the code under test and are stored
  and shown.
- A whole-file replacement patch is simple to verify but costly on large files; a unified-diff
  format is a later version of the line (new fingerprint).

## Review (2026-12-04)
A second model attacked v1 with reproducing probes: checks passed without running
(`sys.exit(0)` at import, `__eq__` always true, stale `.pyc`); `check_command`, `allowed_paths`
and the ticket key were path-traversable (secret read into the prompt, a check script outside
the repository, a PR file outside the outbox); approvals were not bound to the files they acted on;
symlinks were followed and FIFOs broke the copy; daemons outlived the run; output was buffered in
memory; human edits bypassed the scope check (or a legitimate edit was refused); duplicate paths
diverged between test and PR; a quadratic regex in the parser; unbounded model fields; the PR
text was not what `gate_release` showed; a second run overwrote the first PR. Fixed with
regression tests, except that the base binding covers only the allowed files and the check file,
and the PR text sanitiser is best effort (`packs/sdlc/tests/test_review_fixes.py`); the residual risks are listed above
and in `docs/guarantees.md`.

## Consequences
- The pack adds a fourth pack to the list in AGENTS.md (data, commercial, HR, and now SDLC);
  AGENTS.md's mission line and repository layout name it.
- The factory's agents map onto stations of SDLC lines; Testbook and Test Automation become
  check stations, Release Manager becomes `gate_release` + `open_pr`, Re-engineering a variant
  of `patch` with a spec from a knowledge source.
- Next steps, in order: out-of-process sandbox first (container or VM per check, no network,
  no access to the engine's environment); only then MCP tools with real credentials (Jira read,
  Bitbucket PR, Jenkins build, as `tool` handlers), live models and a hosted line in the
  Control Room.
- AI Act classification of this pack is not assessed (Art. 6 and Annex III to be checked by
  legal review).

## Alternatives considered
- One "coding agent" station with tool calling that edits the repo itself: rejected, it puts
  a write side effect inside an AI station, which the engine forbids by design.
- Keep the check as a script and trust a result file with a nonce written by it: rejected, code
  under test in the same process can forge any in-process signal (it can read the nonce and
  patch the comparison). Only a comparison outside the process that never sends the expected
  values to it is meaningful.
- Running checks only in CI after the PR: kept as an extra layer, not a replacement; the gate
  should see check results before releasing an external side effect.
- Open a draft PR and let isolated CI run the checks: recorded as the fallback until an
  out-of-process sandbox exists. The draft PR is itself an external side effect, opened on
  the code approved at `gate_code` before any check result is known; `gate_release` would then
  review CI results instead of local ones.
