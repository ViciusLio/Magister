# Magister SDLC pack

Reference line **`change_request_to_pr`** (v2): a ticket becomes a pull request, with a person
approving the spec, the code and the release. Design and limits: [ADR 0011](../../docs/adr/0011-sdlc-pack-change-request-to-pr.md) (Proposed).

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
```

## Try it (offline, no keys)

```bash
pip install -e . -e packs/sdlc
magister demo sdlc --persona careful      # rejects a patch that drops rounding; the fix ships as a PR (exit 0)
magister demo sdlc --persona rubberstamp  # approves everything; the failing patch is still refused (exit 1)
```

The command exits 0 when the run completed and 1 when it did not (failed, rejected or
stopped), so `rubberstamp` exits 1 by design. The PR is written to
`bitbucket_outbox/SHOP-142.pr.json` in the demo folder (a stand-in for Bitbucket); a second run
for the same ticket is refused instead of overwriting it. The original repository is never
modified.

## Guarantees in this line
- **Scope.** A ticket is validated (key like `SHOP-142`, bounded text, at most 10 allowed paths,
  no other fields). One path rule everywhere: no `..`, dot-prefixed or empty segments, no
  absolute paths, no symlinks, no compiled Python. The patch may touch only files the ticket
  allows and the approved spec names; it is re-validated by every step that acts on it, also
  after a person edits it at a gate.
- **A check cannot pass by exiting early or faking equality.** Check files are chosen by the architect
  (`Workspace.checks`); a ticket can only pick one, and the patch cannot touch it. A check file is
  data (`CHECK = {"module", "function", "argument", "cases"}`) read without executing it. The
  code under test runs in a separate process (`python -I -S -B`: standard library plus the
  repository) that receives only the inputs; the engine compares `str(result)` with the expected
  text. Exiting early, overriding `__eq__` or printing "PASS" fails the check.
- **Bound to the allowed files and the check.** The ticket records hashes of the allowed files
  and the check file, and nothing else; the check and the PR are refused if one of them changed
  since. Other files of the repository, including modules the tested code imports, are not
  bound.
- **The PR is the one approved.** `gate_release` reviews the exact PR payload (title,
  description, branches, files with diffs, patch, base and check hashes) and its hash; `open_pr`
  rebuilds it and refuses any difference or a failed check. Title and description have common
  mentions, links, images and HTML tags removed (best effort, one pass: not a defence against
  crafted markup; a real Bitbucket adapter must escape on its side).
- The AI review is advisory.

The station name `sandbox_test` is historical: it is not a sandbox, and the Architect may
decide to rename it (`run_checks`) before ADR 0011 is accepted, because a rename changes the
line fingerprint.

## What is not guaranteed
**The check is not a sandbox.** The approved code runs as your user with resource limits, a
closed stdin, its own process group and a stripped environment, but it can still read your files,
the engine's environment (`/proc/<ppid>/environ`, so API keys) and the network. A passing check
shows only that the listed inputs produced the expected text; a malicious patch can cheat from
outside the process (read the expected values from the repository, write a fake PR file) and is
stopped only by the person at `gate_code`. The pack therefore **refuses live models** until an
out-of-process sandbox exists. Run it only where running the approved code is acceptable.
