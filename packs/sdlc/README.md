# Magister SDLC pack

Two lines:

- **`orchestrated_change`**, the flagship: ["the factory that built Magister"](../../docs/usecases/factory-that-built-magister.md)
  ([ADR 0025](../../docs/adr/0025-orchestrated-lines-master-and-workers.md), phase 2: tool
  master). Runs on every platform and in the Control Room.
- **`change_request_to_pr`**: the sandbox line, below (Linux).

## The factory that built Magister (`orchestrated_change`)

```
ticket ─ master ⇉ [plan gate] ⇉ wave of workers ⇉ supervisor ⇉ … ─ [gate_architect] ─ change_summary ─ [gate_release] ─ open_pr
```

```bash
magister demo factory                          # Ada opens every artifact at the end gate (exit 0)
magister demo factory --persona rubberstamp    # she opens none: all 25 are recorded as unopened
```

A deterministic master plans ticket REP-21 ("add CSV export to the report module") in rounds:
two spec writers, then two coders and two test writers at the same time, then a fix for the
supervisor's open issue and two reviews on another provider. Every plan waits at a plan gate;
the Architect approves the bundle and the 24 messages behind it at `gate_architect`; the pull
request (`bitbucket_outbox/REP-21.pr.json`) is built from the approved worker artifacts by id and
hash. **The line ends in a pull request proposal in the outbox; no real pull request is opened.
The tests are written by the workers but not run in this line**, so it runs no model-written
code. Running them in the sandbox (ADR 0014) and opening a real pull request is a documented
follow-up, Linux only. Worst case and
bounds: `magister_sdlc.factory_budget` computes them ($5.62 with `REFERENCE_PRICES`, the prices of
docs/models.md, limit $7; the figure here is a copy of what the engine computes). In
the Control Room (`orchestrated_change`, simulated model), the factory floor shows each wave of
workers under the master; with `demo_pace_ms` the four workers of round 2 are seen at once.

## The sandbox line (`change_request_to_pr`)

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

## Run it with a real model (Linux, opt-in)

By default the pack refuses live models, because the check runs model-written code as your
user. On a disposable Linux machine (a GitHub Codespace, a devcontainer, a CI runner) you can
let checks run as a separate, unprivileged OS user with no network, and then use a real model
([ADR 0014](../../docs/adr/0014-sdlc-check-isolation-separate-user.md), Accepted).

> **This is a minimal boundary**: one separate OS user and a firewall rule, **not a container,
> a namespace or a VM**. It keeps the checked code away from your keys, your private files and
> the network, and kills it after the run. It does **not** stop it from reading files any user
> may read (a repository checkout with default permissions, so the check file can still be read
> and the cases hard-coded), writing in `/tmp`, seeing the process list, reaching abstract Unix
> sockets, or exploiting a kernel bug. Use a disposable machine, and read the patch at
> `gate_code`.

**One-time setup** (as root; re-run after every restart, the firewall rule is not persistent):

```bash
sudo bash packs/sdlc/scripts/setup-check-user.sh "$(id -un)"
```

It creates the user `magister-check` (no home, no shell, no groups, no sudo), lets your user
run commands *as that user only*, rejects every IP packet that user sends, and in a Codespace
removes other users' access to `/workspaces/.codespaces` (it holds the Codespace's tokens).

**Prove it and run the simulated demo behind it** (same outcomes as without it):

```bash
magister demo sdlc --persona careful --check-user magister-check
magister demo sdlc --persona rubberstamp --check-user magister-check   # still exit 1, no PR
```

**Live** (your key, from `magister.models.yaml` or its environment variable, see
[models](../../docs/models.md); needs `pip install -e ".[live]"`):

```bash
chmod 600 magister.models.yaml
magister demo sdlc --live --provider anthropic --check-user magister-check
```

The run budget defaults to the line's worst case with your model, printed at start (`worst case
for this line: $X`; 14 calls, 0.70 USD for a provider without prices), at most 1 USD.
`--budget-usd` sets another (at most 1); one below the worst case, or a worst case above 1 USD,
is refused unless you pass `--allow-low-budget`.

Before loading any key, the demo proves the boundary: a probe started exactly like a check must
fail to read the engine's environment, a private file and your models file, to write into the
engine's folders and to open any socket. If one of those succeeds, the demo prints why and exits
2: no call is made. A live run always needs the models file to exist and to be readable only by
you (`chmod 600`): the proof must have probed it, and a file others can read fails the proof. The run proves it again at its first station, before every check and right
before it writes the pull request (a failure there refuses the PR), and stores each proof as an
`isolation` artifact; `gate_release` shows a one-line summary. The gates are the same:
`rubberstamp` still cannot open a PR for a failing patch.

Where the firewall rule cannot be installed (a container without `CAP_NET_ADMIN`), the proof
fails on the network and live runs are refused, always: there is no override.

**Devcontainer / Codespace.** Run the setup from the container's lifecycle, for example
`"postStartCommand": "sudo bash packs/sdlc/scripts/setup-check-user.sh $(id -un)"` (after the
packages are installed), and give the container `"runArgs": ["--cap-add=NET_ADMIN"]` so the
firewall rule can be installed. Whether Codespaces honours that capability was not tested when
this was written: the proof will say.

What the boundary does not cover: files any user may read (a repository checkout with default
permissions, so a patch can still read the check file there), world-writable folders like
`/tmp`, the process list, abstract Unix sockets and the shared kernel. Use a disposable machine.

## Reusing the pack from another pack

Import from `magister_sdlc.api` only (its `__all__` is the public surface; the rest is
internal): the schemas (`Ticket`, `Spec`, `Patch`, `FileChange`, `ReviewNote`, `patch_sha256`
and the `MAX_*` limits), the path rules (`check_relpath`, `check_unique`, `resolve_inside`,
`read_regular`, `copy_repo`, `CopyLimits`, `sha256_bytes`, `UnsafePathError`), the check
runner (`CheckSpec`, `Case`, `parse_check`, `run_check`, `MAX_CHECK_FILE_BYTES`), check
isolation (`Boundary`, `ProcessBoundary`, `SeparateUser`, `prove`, `summary`, `Launch`,
`BoundaryError`), the PR text and payload (`sanitise`, `build_pr_payload`), gate context
hashes (`shown_context`) and the line itself (`Workspace`, `make_handlers`). A new check
boundary (a container, for example) implements the `Boundary` Protocol and is passed as
`Workspace.isolation`; it is accepted for live models only if its `prove()` passes, claims
isolation and names its own kind.

## What is not guaranteed (default mode)
**The check is not a sandbox.** The approved code runs as your user with resource limits, a
closed stdin, its own process group and a stripped environment, but it can still read your files,
the engine's environment (`/proc/<ppid>/environ`, so API keys) and the network. A passing check
shows only that the listed inputs produced the expected text; a malicious patch can cheat from
outside the process (read the expected values from the repository, write a fake PR file) and is
stopped only by the person at `gate_code`. The pack therefore **refuses live models** unless the
opt-in boundary above is proven. Run it only where running the approved code is acceptable.
