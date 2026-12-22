# Guarantees

What the engine enforces, as code and tests rather than prompts. The other half of this page,
what it does **not** do, matters as much: read both before production.

## Enforced today

| Guarantee | How |
|---|---|
| No unreviewed AI output reaches a station that writes or sends | The line is refused at load time if any write or external station depends, directly or transitively, on AI output that no earlier gate reviewed. A gate also stops the line by position |
| Gated output stays unreadable until approved | An artifact from a station that a gate reviews stays `proposed`; nothing can read it before a human approves it |
| Agents working in parallel spend no more, and skip no check | A `parallel` group is opt-in, its members only read, none reads another and no gate is among them; before a step starts one share per member must fit the run budget (all or nothing, reserved), and each call is checked against its own member's share, so concurrent calls never overspend; an Andon or a failing branch stops every branch at its next check; one audit chain in one total order ([ADR 0016](adr/0016-parallel-stations-in-one-run.md), Accepted) |
| A master that dispatches work to agents cannot exceed its bounds, skip people, or hide an influence | Bounds are required and limited (8 workers, 6 rounds, 24 tasks); a plan beyond any of them is refused and fails the run, never trimmed, and a person's edit of a plan is checked the same way; plans wait at a plan gate; workers see only their task and attachments, and talk only through the master, as artifacts of the run; the required end gate shows and binds every message in the bundle's `derived_from` closure, and the steps after it read exactly the worker artifacts the bundle names, by hash ([ADR 0025](adr/0025-orchestrated-lines-master-and-workers.md), Accepted; tool master implemented) |
| A connector writes only what a person approved, byte for byte | `builtin.save` ([ADR 0031](adr/0031-connector-contract.md)) loads only as the last station, after a gate that reviews its source, with or without AI. The approval must carry the hash of the content and of the write (destination, name, bytes); neither the starter nor anyone who edited the text can give it. The engine renders again and reads the approval from the verified chain: if anything differs, nothing is written. It never overwrites, and after a restart it never repeats an unconfirmed write. This covers `builtin.save`, not what a Python handler does by itself. **A file in the folder is not proof**: the SHA-256 in the chain is |
| AI stations cannot act on the world | Agents and inspectors are read only; tools must declare their side effect |
| The line cannot change under a run | Frozen definition, re-validated at start, fingerprint checked while live |
| A human saw what they approved | Decisions bound to `seen_sha256` (required by the Control Room's API, optional in the Python API); artifacts hash-checked on open, decide and read. In the Control Room the gate page also shows what the `write`/`external` steps after the gate will read (followed through the steps in between) and the run's initial data, and binds what it shows expanded with `seen_context_sha256`; what is too large to show is recorded as `unseen_context` ([ADR 0009](adr/0009-gates-bind-what-side-effects-act-on.md), Accepted) |
| Separation of duties | Agents and system accounts cannot decide; the starter cannot approve; an editor cannot approve their own edit |
| A tamper-evident record | SHA-256 chain per run, sealed on close, append-only SQLite triggers, optional HMAC per record |
| Spend cannot silently overrun | Budget checked before each model call, against past spend plus the worst case of the next attempt (real models must bound it, or the engine refuses them under a budget; [ADR 0007](adr/0007-live-llm-adapters.md)); per-provider caps with atomic reservations, persisted across restarts in the Control Room's database (or a `--ledger` file), with calls in flight at a crash charged their worst case (only for processes proven gone); a ledger or audit database locked by another process cannot hide a billed call (it is charged in the run and the closing record is retried); failed attempts the provider may have billed are charged; unknown prices charged conservatively; a budget stop is released only with a finite extra budget; a run with a real model is refused at start if nothing bounds its spend (an adapter that cannot bound a call, or neither a run budget nor a provider cap); a provider cap or worst case that is not a finite number of USD (NaN, infinity, a boolean, above 1e9) counts as no bound. Accounting relies on the usage providers report: an overrun is recorded, not prevented |
| Only managers and architects can start a run that spends real money | Starting a run whose model is not simulated needs the `start_live_run` permission (managers, architects); validators, system and agent principals are refused by the engine, and the refusal is audited (`run.start_denied`, coalesced). The role is checked against the directory of principals when the host configures one (the Control Room does); without one it is what the caller declares. Once started, a run also spends when a validator approves or sends work back and when a manager raises its budget at an Andon release; only a provider cap bounds the total. The Control Room hosts a line with a real model only when its config opts that line in, and needs an explicit `confirm_live` ([ADR 0010](adr/0010-control-room-live-lines.md), Proposed) |
| People can stop the line | Andon for one run or all runs, without waiting for a running station. With saved run state (`persist_runs`, off by default, [ADR 0013](adr/0013-persistent-run-state.md), Accepted) a pulled Andon stays pulled across a restart: the global one is rebuilt from the control chains, and an unverifiable control chain, or a missing or redirected record of the current one, counts as pulled |
| Notifications carry no run content and cannot act on a run | Observer hooks are configured by the host only (a line cannot name a destination); they send a payload fixed in code with ids and a link, never artifact content, model output, notes, reasons or people's names; HTTPS to allow-listed hosts whose every resolved address is public; signed (Standard Webhooks); asynchronous after the record is stored, so a hook can never block, delay, approve or fail a run; every delivery recorded in the control chain (`hook.delivered`, `hook.failed`, `hook.dropped`), and run chains are unchanged ([ADR 0029](adr/0029-observer-hooks.md), Accepted; [Notifications](hooks.md)) |
| A restart neither skips a gate nor repeats a side effect | With saved run state, restore needs the audit key, and a restored run must match its audit chain (signed document, line fingerprint, initial data, chain position, artifact hashes, pending gate, run Andon and budget, spend not lower than recorded) or it ends failed with the reason recorded; a step that was executing at the crash is never run again (`station.interrupted`); a run found between steps waits for a manager; a crash between a record and the next save ends the run, never retried ([ADR 0013](adr/0013-persistent-run-state.md), Accepted) |
| Real spend and real decisions are not labelled as a simulation | The record flag `simulated` is true only when both the model and the people are simulated; otherwise `run.started` states `model_simulated` and `people_simulated`. The model fact follows the adapter, not the caller; a run started with a simulated model refuses a real adapter later, and an answer whose provider contradicts the adapter is refused and charged; a chain that contradicts itself is never read as a rehearsal ([ADR 0008](adr/0008-run-provenance-model-and-people.md), Accepted) |

Each guarantee has regression tests, many written from a second model's attempts to break the
engine (`tests/test_security.py`, `tests/server/`).

## What this does not mean

AI output from a station that no gate reviews is `released` and **can feed read-only stations** (for example an AI inspector). Such output is *advisory*: it can inform people at a gate but never drives a write or a send. A validator approving a downstream artifact has not necessarily seen every AI step behind it, and at a gate they approve what is shown to them. Packs should show, and bind the approval to, what will actually be published.

## Not enforced today

1. **Handlers are trusted code** that run in the engine's process. Untrusted tools must run out of process (planned).
2. **Identity is supplied by the caller** unless you configure a directory of principals. The Control Room authenticates with tokens by default; single sign-on works only through an OIDC-fronting proxy (`identity: {provider: trusted_header}`), and there is no native OIDC yet ([Identity and secrets](security/identity-and-secrets.md), ADR 0021).
3. **Truncation or rewrite of the audit database** is detected only up to the last checkpoint that you anchored outside it. Signed checkpoints (Ed25519) and external anchors exist ([ADR 0022](adr/0022-signed-checkpoints-and-external-anchors.md), Accepted), but they are **opt-in and off by default**: you anchor with `magister audit anchor` and check with `magister audit verify --anchors --public-key`. The Control Room (`magister serve`) and the demos do not anchor yet. A `FileAnchorSink` is beta only and **not evidence** unless it lives where the audit writer cannot rewrite it; the S3 Object Lock and Azure immutable blob adapters are not included yet ([Signed checkpoints and anchors](audit-anchoring.md)).
4. **Run state and the global Andon are in memory unless the host saves them.** Without a run-state store (the Control Room's `persist_runs`, off by default) a restart loses live runs (their audit chains stay, and so does what providers were charged, in the spend ledger). With it, a crash between a record and the next save ends the run as failed rather than resuming it; files in a run's workspace are not covered by the checks; one process per database. The provider ledger is per file: other software or machines using the same key are not counted; set the provider's own spend limit.
5. **Waivers, gate timeouts and error-rate Andon** are designed but not implemented.
6. **Provenance is declared by trusted code.** Whether the people are simulated is declared by the host (the Control Room says real people); whether the model is, by the adapter (`simulated = True`). Chains written before ADR 0008 by the Control Room or `--live` say `simulated: true` although real people decided or real money was spent ([Audit trail](audit.md#provenance-simulated-model-and-people)).
7. **Magister helps you meet AI Act duties; it does not make a deployment compliant by itself.** See [AI Act](ai-act.md).
8. **SDLC pack: running checks on model-written code is not sandboxed by default** ([ADR 0011](adr/0011-sdlc-pack-change-request-to-pr.md), Proposed). An opt-in, proven separate-user boundary exists on Linux ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md), Accepted). See below.
9. **Some guarantees depend on the platform.** Linux is fully supported. On Windows and macOS the SDLC and SDD packs' checks refuse to run (their confinement with process groups and rlimits is proven on Linux only). On Windows the spend ledger does not recover reservations after a crash (they stay counted, so it over-counts, never under-counts). See [Supported platforms](getting-started.md#supported-platforms).
10. **On a demo server separation of duties is shown, not provided.** `magister serve --demo
    --demo-tokens FILE` shows every demo person's token on the page to anyone on the same
    machine, so one presenter can act as anyone. The engine still checks every decision, but
    nothing stops the presenter from pasting another person's token. Every run started on a
    `--demo` server therefore carries `demo: true` in its `run.started` record (inside the hash
    chain) and is shown as a "DEMO run" everywhere: it is a demonstration, never evidence of who
    approved. Its chain still says `people_simulated: false`, because real people clicked;
    the mark is read back from that record when a run is restored after a restart. Demo mode
    also refuses to start on anything but loopback or with an identity provider other than
    tokens. Any signed-in person may also let a demo person decide (simulated), so one person
    can carry a run through every gate. The engine checks that demo person as usual (role,
    separation of duties, edits) and `gate.decided` records `simulated_person: true` and who
    asked; the engine refuses a simulated person unless the run itself was started as a demo
    run with a simulated model, so a run started on an ordinary server, or with a real model,
    never takes one even if the server is restarted with `--demo`
    ([ADR 0020](adr/0020-control-room-visual-views.md), decisions 11-16, Accepted).

## SDLC pack (`magister-sdlc`)

What the `change_request_to_pr` line enforces, independent of the people at its gates:

| Guarantee | How |
|---|---|
| The patch stays in scope | One path rule for ticket, check, patch, sandbox and PR (no `..`, dot or empty segments, absolute paths, symlinks, compiled Python); the patch may touch only files the ticket allows and the approved spec names; every acting step re-validates the approved patch and recomputes its hash, also after a human edit |
| A check cannot pass by exiting early or faking equality | The check file is data, never executed; the code under test runs in a separate process that never receives the expected values; the engine compares and needs the run's nonce, every case and exit 0 |
| The allowed files and the check are the ones that were read | The ticket records hashes of the allowed files and the check file, and nothing else; the check and the PR refuse if one of them changed; stale bytecode is never copied. Other files of the repository (modules the tested code imports, for example) are not bound |
| The PR is the one approved | `gate_release` reviews the exact PR payload and its hash; `open_pr` rebuilds it and refuses any difference, failed checks, or an existing PR file |
| Bounded resources | Ticket, model answers, files, patch, repository copy, output and runtime are limited; the check runs with closed stdin, its own process group, rlimits and a stripped environment |

What it does **not** guarantee:

- **The check is not an isolation boundary.** The approved code runs as the engine's user. It
  can read and write anything that user can (including the original repository and the outbox),
  reach the network the host allows, and read the engine's environment (`/proc/<ppid>/environ`,
  so API keys). Running as root removes the process-count limit; a process that clears its
  environment can outlive the check. The rlimits are tested on Linux.
- **A passing check is not proof of correctness**, and a malicious patch can cheat it from the
  outside (read the expected values from the original repository, write a fake PR file). Only the
  person at `gate_code` stops that: read the code before approving it.
- **Live models are refused** by default (the refusal comes after the first answer, so one
  bounded call may be billed). Run the demo, or a simulated line, only on hosts and
  repositories where running the approved code is acceptable.

### With the opt-in check boundary ([ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md), Accepted, Linux)

| Guarantee | How |
|---|---|
| The check cannot read the engine's keys or private files | It runs as a dedicated unprivileged user (`sudo -n -u`, empty environment): the kernel refuses `/proc/<engine pid>/environ` and files without "other" permission |
| It cannot change the engine's files | It works on a copy it owns; engine folders are not writable by others |
| No network | A per-user firewall rule rejects every IP packet of that user (installed once by the setup script) |
| Nothing survives the run | Forks are refused (per-user process limit), and every process of the check user is killed after the run |
| Nothing above is assumed | A self-test through the same launcher must fail to read the environment, a sentinel and the secret files, to write and to connect, with positive controls; run at `ticket` (before any model call), before every check and right before `open_pr` writes the PR, each stored as an `isolation` artifact. A failure refuses the run (or the PR); without the firewall rule it always fails, there is no override |
| Live models only behind it | Each AI station accepts a real model's answer only next to a passing proof that also probed at least one secret (the models file); a secret readable by others fails the proof |

Not covered: files readable by others (a default repository checkout, so a patch can still read
the check file there and hard-code the cases), world-writable folders such as `/tmp`, the
process list, abstract Unix sockets and kernel bugs: it is a minimal boundary (one OS user and a
firewall rule), not a container or a namespace. The person at `gate_code` is still the only control against a patch that cheats.

The complete list, with reproduced attacks and fixes, is in the [threat model](security/threat-model.md).

## A human can still be careless

A validator can approve without reading. The design answer is defence in depth: bind the
decision to what was shown, keep deterministic checks that do not depend on the person (the data
pack's `reconcile` blocks wrong data even when every gate is approved), and record everything.
`magister demo data --persona rubberstamp` shows this live.
