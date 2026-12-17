# ADR 0014 — SDLC checks behind a proven separate-user boundary on Linux

- Status: **Accepted** (Architect, 2026-12-17), after the second-model adversarial review
  (Sonnet, 2026-12-17) that security-related changes need (AGENTS.md). Decisions below.
- Date: 2026-12-17
- Depends on: ADR 0007 (live adapters, budget), ADR 0011 (SDLC pack, Proposed), ADR 0012
  (implementation language and process boundaries, Proposed, branch
  `docs/adr-0012-language`; its migration step 1 is "isolated runner for the SDLC check only")
- Number: written as 0013 and renumbered to 0014 on 2026-12-17, because ADR 0013 is the
  persistent run state ADR (PR #18).

## Context
ADR 0011 refuses live models in the SDLC pack because `sandbox_test` runs model-written code
as the engine's user. That code can read the engine's environment through
`/proc/<ppid>/environ` (provider keys), and read and write everything the engine's user can
(the original repository, the outbox, a models file with inline keys), and use the network.
Running the engine inside a GitHub Codespace or a devcontainer does not change this: same
user, same keys. The goal of the beta is a working demo with real models, so the pack needs a
real boundary, not a disposable machine.

ADR 0012 proposes a container per handler in the long run. A container needs a runtime the
engine can drive: on this project's development hosts there is none (no Docker on the
Architect's Windows PC), and a Codespace already *is* a container in which nested containers
need privileges. The smallest boundary the Linux kernel enforces without new software is
**another user id**.

## Decision
**A minimal boundary, said plainly.** This is one separate, unprivileged OS user plus a
firewall rule. It is **not a container, not a namespace, not a virtual machine**: the check
shares the kernel, the filesystem view, the process list and `/tmp` with the engine. It stops
the check from reading the engine's keys and private files, writing to the engine's folders,
using the network and outliving the run. It does not stop what "What this does not guarantee"
lists below.

1. **Opt-in, Linux only.** `Workspace.isolation = SeparateUser(user="magister-check")` (or
   `magister demo sdlc --check-user magister-check`). Default: `None`, which is ADR 0011's
   behaviour unchanged (checks as the engine's user, live models refused). The line definition
   and its fingerprint do not change; simulated demos produce the same outcomes.
2. **The check runs as a dedicated unprivileged OS user.** The engine starts the same runner
   (`_runner.py`, standard library only) through
   `sudo -n -u magister-check -- /usr/bin/env -i PATH=… LC_ALL=… MAGISTER_SDLC_CHECK=<nonce>
   <base python> -I -S -B runner.py --isolated STAGE`:
   - another uid: the kernel refuses `/proc/<engine pid>/environ` and `/proc/<pid>/mem` across
     users (ptrace access mode), and every engine file without "other" permission;
   - an empty environment (only the three variables above);
   - the request arrives on stdin (then replaced by `/dev/null`), the report leaves on a
     duplicate of stdout, the code's own output goes to stderr; all three are files the engine
     opened, so the check user needs no access to the engine's folders;
   - the repository copy is staged read-only (`0755`/`0644` inside a `0711` folder) and the
     check user copies it into a `0700` folder **it owns**, and runs there;
   - the rlimits of ADR 0011 are now per-uid meaningful: `RLIMIT_NPROC=0` stops every fork,
     because the uid already has a process;
   - after every run, in success and timeout alike, the engine runs
     `runner.py --cleanup` as the check user: `kill(-1, SIGKILL)` (every process of that user,
     daemons that left the process group included) and removal of its work folders. Isolated
     check runs are serialised in the engine process, because this cleanup is per user.
   The engine refuses a check user that is root or its own user before launching anything.
3. **No network for the check user**, installed once by root: an `iptables` and `ip6tables`
   `OUTPUT` rule rejecting every packet whose owner is the check user (loopback included).
   Where the rule cannot be installed (a container without `CAP_NET_ADMIN`), the proof fails
   and the run is refused, with the failed network probes recorded in `station.failed`. There
   is no operator override (decision b).
4. **One-time setup** (`packs/sdlc/scripts/setup-check-user.sh ENGINE_USER`, run as root,
   idempotent, re-run after every restart because the firewall rule is not persistent):
   creates the system user (no home, no shell, no supplementary groups), a sudoers drop-in that
   lets the engine's user run commands **as the check user only** (never as root), the firewall
   rule, and in a Codespace removes "other" access to `/workspaces/.codespaces` (it holds the
   Codespace's tokens).
5. **Nothing is assumed: the engine proves the boundary, and fails closed.** `prove()`
   launches the same runner through the same launcher in probe mode (no repository code is
   ever present in that process) and the probe tries to:
   - read `/proc/<engine pid>/environ`, a random sentinel the engine wrote `0600` into a
     `0700` folder, and each configured secret path (the models file of a live run, the
     Codespace's token folder);
   - create a file in an engine folder others may read (`0755`) and in a private one;
   - open TCP to the engine's IPv4 and IPv6 loopback listeners, send UDP to its loopback
     socket, open TCP to a public address, and connect to container-runtime sockets
     (`/var/run/docker.sock` and similar) if they exist.
   The engine then checks its own side: nothing reached its listeners, no file appeared, the
   probe ran under the configured uid (not root, not the engine's), shares no group with the
   engine or a privileged group (`root`, `sudo`, `wheel`, `admin`, `docker`, `lxd`, `adm`), had
   only the three allowed variables, and had the process limit applied. Positive controls (the
   engine can read its sentinel and open the listeners) make a failure meaningful. Any doubt
   (no user, no sudo, a password prompt, a timeout, a missing report, one allowed probe) fails
   the proof, and the reasons are listed.
6. **When it is proven, and where it is recorded.** `ticket` (the first station, before any
   model call) proves the boundary and refuses the run if the proof fails; `sandbox_test`
   proves it again immediately before every check run; `open_pr` proves it once more right
   before it writes the pull request, and refuses the PR if it fails (decision c). Each proof
   is stored as an `isolation`
   artifact of that station, so its content hash is in the audit chain
   (`artifact.released`); a failed proof is a `station.failed` record whose error lists the
   failed probes. `change_summary` shows a one-line summary to the person at `gate_release`.
   The demo also proves the boundary before it loads any key and exits 2 if it fails.
7. **Live models need the proof.** Each AI station accepts a non-simulated answer only if the
   input it reads carries a passing `separate_user` proof (`ticket` for `spec` and `patch`,
   `sandbox_test` for `review`); otherwise it refuses exactly as ADR 0011 decision 7 does.
   Gates, separation of duties, budget and every refusal of `open_pr` are unchanged: a
   rubberstamp validator still cannot open a PR for a failing patch.
8. **The live demo** (`magister demo sdlc --live --provider NAME --check-user magister-check`)
   uses the user's own key from `magister.models.yaml` (ADR 0007), a run budget of 0.05 USD by
   default (`--budget-usd`, at most 1), and refuses `--live` without `--check-user`.
9. **The boundary is a Protocol, not a type the security check names** (production-readiness
   review, ADR 0019). `magister_sdlc.isolation.Boundary` declares `kind`, `isolating`,
   `does_not_stop`, `secret_paths`, `launch(request, repo, timeout_s)` and `prove()`.
   `Workspace.isolation` accepts any implementation; the live-model check accepts a real
   model's answer only next to a proof where `passed` and `isolating` are true and `boundary`
   equals the configured boundary's `kind`, and `prove()` re-checks those fields around the
   implementation's own self-test. `SeparateUser` is one implementation, through
   `ProcessBoundary` (a command-prefix boundary that also gives the probe-based proof).
   **What a future boundary needs.** The probe-based proof refuses a check process that runs
   as root or as the engine's uid (`isolation.py`, `_judge_probe`), because the same uid can
   read the engine's `/proc/<pid>/environ`. So a `bwrap` or `podman` prefix that keeps the
   engine's uid **cannot** reuse `ProcessBoundary` and pass. A future boundary must either run
   the check under a **distinct uid** (then the probe-based proof applies unchanged), or use a
   **user namespace** (a rootless container, `bwrap --unshare-user`), in which case it brings
   its own fail-closed `prove()` that shows, from the engine's side, that the namespace hides
   the engine's processes, files and network. Either way, the stations and the live-model
   check need no edit. The Protocol does not declare a "distinct uid" property for now
   (decision e). Every proof records the boundary's `does_not_stop` list. Whoever writes a boundary is
   trusted: the pack cannot verify that `isolating: True` is honest, only that the proof says so.
10. **A public API for other packs.** `magister_sdlc.api` (`__all__`) lists what other packs
   may reuse (schemas, path rules, the check runner, the Boundary Protocol, the PR payload
   builder, `shown_context`); the rest of the package is internal.

## What this guarantees, and what it does not
Guaranteed when the proof passes, on the host and at the moment it ran:
- the check process cannot read the engine's environment (provider keys in environment
  variables), files the engine's user keeps private (`0600`/`0700`, including a `0600` models
  file), or the configured secret paths;
- it cannot create or change files in the engine's folders (the original repository, the
  outbox, the audit database) unless they are writable by others;
- it cannot send IP packets (a host where the firewall rule is missing never passes the proof);
- it cannot fork, and none of its processes survives the run.

Residual risks, honestly:
- **Files readable by others stay readable.** A repository checkout with default permissions,
  `/etc`, world-readable files in the user's home (a `0644` `~/.netrc`, a models file the user
  left `0644` that was not passed to the proof): the check user can read them. The proof only
  covers the paths it is given. The demo runs on a `0700` copy of its repository.
- **World-writable places stay writable**: `/tmp`, `/var/tmp`, `/dev/shm`. The engine never
  reads from them by a predictable name; the cleanup removes the check user's work folders but
  not other files it left there.
- **Abstract Unix sockets and the kernel.** A user id is not a namespace: the check can see the
  process list (command lines, not environments), connect to abstract-namespace Unix sockets
  (no permissions apply to them, and the firewall rule does not cover Unix sockets), and use any
  kernel interface an unprivileged user can, so a kernel bug is a way out. A Codespace or CI
  runner is disposable, which limits the damage; a shared server is not.
- **The engine's user can run anything as the check user**, by design. It must already be
  trusted; it also cannot become root through this rule. On Codespaces and GitHub runners
  the engine's user has unrestricted `sudo` anyway, so the boundary protects the engine *from
  the check*, not the host from the engine.
- **One engine per check user.** The cleanup kills every process of that user; two engines
  sharing it would kill each other's checks. Runs are serialised inside one engine process
  only.
- **The proof is a point in time.** It runs at the start of the run, before every check and
  right before the PR; an administrator who weakens the boundary *during* a check is not
  detected by that check.
- **What the check proves does not change**: ADR 0011's limits on "correct" stand. A patch can
  still hard-code the cases, and it can still read the check file if the original repository is
  readable by others; only the person at `gate_code` stops that. The boundary removes the
  *key theft and host tampering* path, not the *cheating* path.
- **Untested on hosts other than GitHub's Ubuntu runners** at the time of writing. The setup
  needs `useradd`, `sudo` and `iptables`; a Codespace container may lack `CAP_NET_ADMIN`
  (the proof then fails on the network and live runs are refused there). The proof, not this
  text, decides on each host.
- **Not available on Kubernetes as it stands.** A pod usually has no `sudo`, no second user
  created at runtime and no `CAP_NET_ADMIN`; `SeparateUser` then fails its proof and live runs
  are refused. A hosted line on Kubernetes needs another `Boundary` (a separate pod or
  sandboxed container per check, gVisor via a RuntimeClass, network policy instead of
  `iptables`), behind the same Protocol and the same fail-closed proof.

## Alternatives considered
- **A container per check** (ADR 0012's long-run boundary): stronger (own mount, PID and
  network namespaces, an image with nothing but the runner) but needs a container runtime the
  engine can drive; Docker's group is root-equivalent, nested containers in a Codespace need
  privileges, and the Architect's host has no Docker. Kept as the next profile behind the same
  `prove()` contract.
- **bubblewrap / `unshare` user namespaces**: no daemon, and a private mount and PID namespace
  would also hide `/tmp`, the process list and other users' readable files. Not chosen as the
  first step because Ubuntu 23.10+ restricts unprivileged user namespaces by AppArmor policy
  and container hosts often forbid them, so it would work on fewer of the target hosts; when it
  is available it is a stronger layer and can be added inside the same launcher, proven by the
  same probe.
- **gVisor or a micro-VM** (Firecracker, Kata): the strongest isolation from the kernel, but
  needs installation and privileges that a Codespace does not give. A later profile for a
  hosted line that runs hostile code.
- **Landlock and seccomp inside the runner**: unprivileged and useful as extra layers (Landlock
  can deny file access, and TCP on kernels ≥ 6.7), but they do not by themselves hide
  `/proc/<pid>/environ` from the same uid and depend on the kernel version. Possible layers on
  top of this boundary, not instead of it.
- **Run the engine in the Codespace and trust it**: rejected (Context): the same user holds the
  keys.
- **Move the keys out of the engine (a model gateway process)**: helps every pack, but does
  not stop host tampering; ADR 0012 lists it as an alternative.

## Consequences
- The SDLC pack can run with a real model on a Linux host where the one-time setup was done and
  the proof passes; elsewhere it behaves exactly as before.
- New CI job `sdlc-isolation` (GitHub's Ubuntu runner): runs the setup, the boundary tests
  (which fail instead of skipping there), the isolated demo with both personas, and checks that
  a readable models file refuses the live demo before any call.
- Threat model item 12 and `docs/guarantees.md` describe both modes.
- The station name `sandbox_test` is still historical (ADR 0011); with the boundary it is
  closer to a sandbox, but the rename question stays the Architect's.
- AI Act classification of this pack is still not assessed (ADR 0011).

## Decisions (Architect, 2026-12-17)
The open questions of the first draft were decided by the Architect, confirmed by the owner, on
2026-12-17:

a. **A separate OS user is enough isolation for the beta live demo.** The ADR, the pack README
   and the demo documentation must say plainly that it is a minimal boundary, not a container
   or a namespace, and list what it does not stop (see "A minimal boundary, said plainly" and
   "What this does not guarantee"). A namespace, container or VM profile remains the next step
   (Alternatives).
b. **No network override.** The first draft's `allow_network` / `--allow-check-network` is
   removed: without the firewall rule the proof fails, the live run is always refused, and the
   refusal (the failed network probes) is recorded as `station.failed`.
c. **Prove again right before the pull request.** `open_pr` runs the proof immediately before
   writing the PR, stores it as an `isolation` artifact (hash in the chain) and refuses the PR,
   recorded as `station.failed`, if it fails.

After the second-model review (Sonnet), the Architect decided on 2026-12-17:

d. **Every live run must probe at least one secret.** Not only the demo: the live-model check
   accepts a real model's answer only next to a proof whose `secrets_probed` list is not
   empty (at least one configured `secret_paths` entry exists and was probed; the demo passes
   the models file). A secret file readable by others (or a secret folder others may enter)
   fails the proof on its mode alone, whatever the probe saw; the check user's own access is
   what the probe tests.
e. **Point 9 reworded, not extended.** The first wording claimed that a same-uid `bwrap` or
   container boundary could be added through `ProcessBoundary`; that is false (see point 9).
   Point 9 now says what a future boundary needs (a distinct uid or a user namespace with its
   own proof). No `distinct_uid` member is added to the Protocol now.
f. **This ADR is Accepted** (Architect, 2026-12-17).
