# Magister and Orca: an evidence-based comparison

*[Italiano](orca.it.md)*

Status: analysis, not a decision. Nothing here changes Magister; the ideas at the end need the
Architect's approval, and some need an ADR.

## What was read, and how

| | Orca | Magister |
|---|---|---|
| Repository | [stablyai/orca](https://github.com/stablyai/orca), MIT, TypeScript (Electron desktop app, CLI, mobile app, cloud relay) | this repository, Apache-2.0, Python |
| Commit read | [`3ef7eebe10423b5a7e1d6c41476dbe1c1c35a3ae`](https://github.com/stablyai/orca/tree/3ef7eebe10423b5a7e1d6c41476dbe1c1c35a3ae) (2026-12-17T14:58:19Z, `package.json` version 1.4.214) | `afbeb7f` (`main`, 2026-12-17) |
| Date read | 2026-12-17 | 2026-12-17 |
| Method | shallow clone into a scratch folder outside this repository, read only; no install script, binary or test was run | the code and docs of this repository |

Orca's documentation site is built from the same repository (`docs/site/content/docs/`, served
at orca.dev/docs), so its docs were read at the same commit as its code. Every Orca path below is
relative to that commit. Orca is a large codebase (about 48,000 files); only the paths named here
were read. "Not found in code" means a targeted search at that commit found nothing, not that it
cannot exist elsewhere; "not present" means the project's own docs say it is absent or deferred.

The community repositories were read the same way (commit and date in
[Community plugins](#community-plugins)).

The starting hypothesis, from the orchestrating session: *Orca is a developer tool for running
fleets of coding agents; Magister is a governance layer; they may be complementary.* The checks
below did not refute it. They also found a real overlap (both have "gates", approvals, cost
views and workspace isolation) where the two projects mean different things by the same word.

## What Orca is

A desktop IDE (Electron) for running many coding agents (Claude Code, Codex and about 40 other
CLIs, 42 rows in `docs/site/content/docs/agents/supported.mdx`) in parallel git worktrees, on the local machine, an
SSH host, a paired "Remote Orca Server" or a per-workspace cloud VM
(`docs/site/content/docs/ways-to-run.mdx`). On top of that:

- **Orchestration**: a coordinator agent creates a Run, Tasks with dependencies, and starts
  supervised workers in their own worktrees; workers report back by mail (`worker_done`), ask
  questions, and can be blocked by "decision gates"
  (`docs/site/content/docs/cli/orchestration.mdx`, `src/main/runtime/orchestration/`). The
  feature is marked experimental in the same page.
- **Bots**: long-lived agents with a memory folder that take jobs from chat, Slack, Linear,
  GitHub, webhooks or a schedule, hand code work to workers, and come back with a pull request
  (`docs/site/content/docs/bots/index.mdx`, `src/main/bots/`).
- **Review tooling**: a diff viewer with notes on exact lines sent back to an agent as one batch
  (`docs/site/content/docs/review/annotate-ai-diff.mdx`), commit/push/PR from the app
  (`review/commit-push.mdx`), and local AI/human line attribution (`review/attribution.mdx`).
- **Mobile companion and remote control**: a phone paired to a desktop or server can watch and
  steer agents, send terminal input and read files (`docs/site/content/docs/mobile.mdx`).
- **Usage tracking**: rate-limit and plan usage per provider, estimated cost from a local price
  table (`docs/site/content/docs/agents/usage-tracking.mdx`, `src/main/rate-limits/`).

Its own framing is a developer's personal productivity tool: a bot works "with your access"
(`bots/security.mdx`, first paragraph).

## What Magister is

A domain-agnostic engine for lines of AI agents under human control (`AGENTS.md`): a line is
data (stations and gates, `src/magister/line.py`), the engine enforces that no write or external
step consumes AI output no gate reviewed, decisions are made only by humans with separation of
duties, every run has a hash-chained audit trail, spend is bounded before each call, and anyone
entitled can pull the Andon ([Guarantees](../guarantees.md)). Domain logic lives in packs; the
SDLC pack takes a ticket to a pull request through three human gates
([ADR 0011](../adr/0011-sdlc-pack-change-request-to-pr.md), Proposed).

## Feature table

Cells cite a file, a doc page or an ADR. Orca paths are relative to the commit above; `docs/…`
on the Orca side means `docs/site/content/docs/…`.

| Topic | Orca | Magister |
|---|---|---|
| Unit of work | Worktree + agent session; orchestration Run → Task → Dispatch (`cli/orchestration.mdx`, "Core model") | Run of a frozen line of stations and gates (`src/magister/line.py`, `src/magister/engine.py`) |
| Who plans the work | A coordinator **agent** splits work into tasks at run time (`cli/orchestration.mdx`) | A human **architect** defines the line in advance; agents cannot change it under a run ([Guarantees](../guarantees.md), "The line cannot change under a run") |
| Parallel isolation of agents | Git worktree per worker; optional SSH host, remote server or per-workspace cloud VM (`model/worktrees.mdx`, `ways-to-run.mdx`) | Not present as agent workspaces: agent and inspector stations are read-only and cannot act on the world ([Guarantees](../guarantees.md)); the SDLC pack copies the repo into a temporary folder for its check, which is **not** a sandbox (`packs/sdlc/README.md`, "The check is not a sandbox") |
| What a "gate" is | A coordinator-owned question that blocks a task; resolved by any caller bound to the run, the coordinator included; first resolution wins (`cli/orchestration.mdx` "Decision gates", `src/main/runtime/rpc/methods/orchestration/access/run-access-rules.ts` `gateResolveAccess`) | A line position only a human with the validator role can decide; agents and system principals are refused, the starter cannot approve, an editor cannot approve their own edit (`src/magister/engine.py` `decide`, around line 944) |
| Who resolved a gate is recorded | Not found in code: the `decision_gates` update stores status, resolution and time, no resolver (`src/main/runtime/orchestration/db/decision-gates/decision-gate-store.ts:129`) | Yes, actor and role in the audit chain, bound to the content seen (`seen_sha256`, `src/magister/engine.py:919`; [ADR 0009](../adr/0009-gates-bind-what-side-effects-act-on.md)) |
| Default agent permission | Chat (and so bot) default is Full access (`src/shared/settings/default-native-chat-settings.ts:23`, `nativeChatPermissionMode: 'full-access'`; `bots/security.mdx` "Permissions") | Agents have no write tools; tools declare their side effect, and a write/external station behind unreviewed AI output is refused at load time ([Guarantees](../guarantees.md)) |
| Approving an agent's tool/permission prompt | A person in the UI; optionally the coordinator agent may approve a worker's prompt, off by default (`src/shared/settings/default-global-settings.ts:174`, `orchestrationCoordinatorApprovalsEnabled: false`; `cli/orchestration.mdx`) ; for a bot, "whoever asked it can approve" (`bots/security.mdx`, "Permissions") | Not applicable: stations do not ask for permissions at run time; the line declares them |
| Human decision before push or merge | Push and PR are user actions in the app; force-push only as an explicit separate action (`review/commit-push.mdx`, "Push"). For bots, "merge only when your owner asks" is a rule in the prompt (`src/main/bots/bot-preamble.ts:96`), which the docs list under "Rules the bot is given", not "Enforced by Orca" (`bots/security.mdx`). Engine enforcement before push: not found in code | `open_pr` is an `external` station after `gate_release`; the engine refuses the line if any write/external station consumes unreviewed AI output ([ADR 0011](../adr/0011-sdlc-pack-change-request-to-pr.md), [Guarantees](../guarantees.md)) |
| Feedback to the agent on rework | Line-anchored notes on a diff, sent to a chosen agent as one batch; unresolved notes are resent (`review/annotate-ai-diff.mdx`) | A rejection needs a note; the note is fed to the station named by the gate's `on_reject` as `feedback` (`src/magister/engine.py:1049`, `StationContext.feedback`); free text, not anchored to lines ([Control Room](../control-room.md), "Approvals") |
| Event-triggered runs | Slack, Linear, GitHub, webhooks, schedules (cron, RRULE) (`bots/index.mdx`, `cli/automations.mdx`); webhooks start for anyone with the URL unless a signing secret is set (`bots/security.mdx:80`) | Not present: webhooks deferred ([ADR 0006](../adr/0006-control-room.md), out of scope list); a scheduler would need a manager's identity for live models ([ADR 0010](../adr/0010-control-room-live-lines.md), open decision 2) |
| Who may trigger | Per-bot "Who can ask" list checked by Orca Cloud; requests run with the bot owner's access (`bots/security.mdx`, "Who can ask") | Role-based: `start_live_run` for managers and architects; refusals audited (`run.start_denied`) ([Guarantees](../guarantees.md), [ADR 0010](../adr/0010-control-room-live-lines.md)) |
| Audit trail | Chat history, automation run history, webhook call list, an item event log in SQLite (`bots/security.mdx` "What you can review"; `src/main/bots/bot-items-schema.ts:63`, table `item_events`). Hash chain or signature: not found in code | SHA-256 chain per run, sealed on close, append-only SQLite triggers, optional HMAC (`src/magister/audit.py`, [Audit trail](../audit.md)) |
| Records of who asked | Adds "asked by … via …" to some text the bot writes on others' behalf (`bots/security.mdx`, "Enforced by Orca") | Every record carries actor and role ([Audit trail](../audit.md)) |
| Cost and quota | Shows plan usage, rate limits, an 80% warning chip, estimated spend from a local price table (`agents/usage-tracking.mdx`); can switch Codex to another saved account when a limit is hit (same page). A spend cap that stops an agent: not found in code (`spendLimit` in `src/main/rate-limits/providers/claude/claude-usage-credits.ts` is read from the provider and displayed) | Budget checked before each call against spend plus the worst case of the next attempt; per-provider caps with atomic reservations; budget Andon ([Guarantees](../guarantees.md), `src/magister/engine.py` around line 299) |
| Stopping work | Stop a worker or dispatch; turn bots off; pause automations (`cli/orchestration.mdx`, `bots/security.mdx` "Take access back") | Andon for one run or all runs, by managers/architects, audited ([Control Room](../control-room.md)) |
| Telemetry | Own span tracer writing redacted records to local files (`src/main/observability/tracer.ts`); product telemetry to PostHog, opt-out (`telemetry.mdx`). OpenTelemetry: not found in code | OpenTelemetry traces and metrics (`src/magister/telemetry.py`, [Observability](../observability.md)) |
| Mobile | Native app paired by code; persistent device token; phone can read files, send terminal input, control agents; "not an enterprise read-only or per-repository sandbox" (`mobile.mdx`, "Pairing"); end-to-end encryption with `tweetnacl` key exchange (`src/main/runtime/rpc/server/pairing/e2ee-keypair.ts`) | Web Control Room behind a TLS reverse proxy; same roles and gates as on desktop ([Control Room](../control-room.md), "On a phone") |
| Remote execution | SSH hosts, Remote Orca Server (`orca serve`), per-workspace cloud VM in the user's own cloud account (`ways-to-run.mdx`, `remote-servers.mdx`) | Not present: handlers run in the engine's process; out-of-process handlers planned ([Guarantees](../guarantees.md), "Not enforced today" 1); a separate-user check boundary is proposed in PR #19 (ADR 0014, Proposed, not on `main`) |
| Secrets | OS keychain where available, else `0600` files; MCP command env saved unencrypted (`bots/security.mdx`, "Secrets") | No secrets in the repo; provider keys from the environment, never in responses, logs or the database ([ADR 0010](../adr/0010-control-room-live-lines.md), tests list) |
| Integration protocol for agents | `orca` CLI for agents (`cli/overview.mdx`), ACP client for agents (`src/main/acp/`), MCP servers configured for agents (`agents/mcp-servers.mdx`). Orca itself as an MCP server: not found in code (see community `orca-mcp`) | HTTP API with OpenAPI (`src/magister/server/app.py`, `/api/v1`). MCP: named as a principle (`AGENTS.md`, principle 6), not found in code |
| Regulatory mapping | Not found in docs (searched "AI Act", "EU AI", "Article 14" in Orca's `docs/`) | EU AI Act mapping, flagged for legal review ([AI Act](../ai-act.md)) |
| Domain scope | Software development | Any domain through packs (data, SDLC on `main`; spec, SDD, HR, PM, FinOps in open draft PRs) |

## Where they overlap

- **Both isolate the agent's work from the human's copy.** Orca by git worktree per worker (and
  optionally a VM); Magister by making agents read-only and having tools act on a workspace
  directory. Neither, today, runs model-written code in a real sandbox by default: Orca's local
  worktree runs as the user; Magister's SDLC check says so in its README.
- **Both have "gates" and approvals**, with different meanings (table above). Orca's gate
  serialises a decision in a task graph; Magister's gate is a human-only checkpoint the engine
  enforces by position.
- **Both send review feedback back to the agent.** Orca's is richer (line anchors, batching,
  resolve/re-send); Magister's is bound to the content seen and recorded in the chain.
- **Both show cost.** Orca shows plan usage and rate limits for subscription CLIs; Magister
  enforces spend for API models. Neither covers the other's case.
- **Both care about proof before declaring a process gone.** Orca: "Destroyed requires proof the
  process is gone" (`cli/orchestration.mdx`, "When a worker ends"); Magister: ledger recovery
  only for owners proven gone ([ADR 0010](../adr/0010-control-room-live-lines.md), review R2).

## Where they differ

1. **Who is in charge.** In Orca an agent (coordinator, bot) plans and can resolve gates; humans
   step in when asked or when they choose. In Magister the line is fixed by a human before the
   run, and only humans decide gates.
2. **Enforced versus instructed.** Orca's bot security page separates "Enforced by Orca" from
   "Rules the bot is given" and says plainly that the second list is not a guarantee. The rules
   that matter most for governance (do not merge unasked, draft rather than send, treat outside
   content as data) are in the second list. Magister's equivalent rules are engine checks with
   regression tests. This is the clearest difference, and Orca documents it honestly.
3. **Default posture.** Orca defaults chat and bots to Full access and recommends switching to
   "Ask for approval" for shared bots; Magister defaults to gated (`AGENTS.md`, principle 1).
4. **Record.** Orca keeps useful histories; none found is tamper-evident. Magister's chain is
   built to be verified by a third party.
5. **Identity.** Orca bots act as their owner on GitHub, Linear and Google; requests from
   colleagues run with the owner's access. Magister records each human's own role and refuses by
   role.
6. **Breadth.** Orca lists 42 agents, many hosts, a mobile app and a plugin
   catalogue. Magister is narrow and deep: one engine, a few packs, one Control Room.

## Where they could be complementary

The pattern that fits both designs without bending either: **Orca produces, Magister governs
what gets merged or shipped.**

```
Orca bot / worker ── opens PR ──▶ Magister line (pack) ─────────────────────────────▶ merge or release
 (worktree, any agent)              ingest PR (tool, read-only, marks output as AI-produced)
                                    → spec check against approved spec → [gate_code: human]
                                    → checks → AI review (advisory) → [gate_release: human] → merge (external)
```

- The Orca side stays as it is: parallel workers, line notes during development, its own PR.
- The Magister line starts where the change wants to leave the developer's hands: it fetches the
  pull request read-only, records its head SHA, and **must mark the diff as AI-produced**, so the
  engine requires a human gate before any station that writes or merges. Without that mark the
  diff would enter as tool output and the engine's main guarantee would not apply: this is the
  one design point that needs care, and an ADR.
- Spend: Orca's agents run on subscription plans that Magister's ledger does not see. The line
  can bound only its own calls (inspectors, summaries); the comparison should not claim more.
- Audit: the chain would record who approved which head SHA, with what checks; Orca's own
  histories stay as developer context, not as the record.

## Ideas worth taking

Each idea: the evidence in Orca, why it fits Magister's principles, the smallest version, and
whether it needs an ADR. None is implemented here.

### 1. Line-anchored review notes at a gate

- **Evidence**: `review/annotate-ai-diff.mdx`: notes pinned to lines or ranges of a hunk,
  carried across edits, sent as one batch, unresolved notes resent with the next batch.
- **Fit**: principle 3 (auditable: a note that says *where* is better evidence than free text),
  principle 1 (it makes the human's rejection more useful, without weakening the gate). Magister
  already feeds rejection notes back (`src/magister/engine.py:1049`).
- **Smallest version**: an optional list of anchors on a reject decision, each `{artifact_id,
  path, start_line, end_line, note}`, validated against the artifact the validator saw (same
  `seen_sha256`), stored in the decision's audit record, and passed to the `on_reject` station
  inside `feedback`. The Control Room shows them on diff artifacts of the SDLC pack first.
  Anchors are data the agent reads, never instructions the engine runs.
- **ADR**: yes. It changes the decision record and the audit schema (CLAUDE.md asks for plan
  mode for audit-record changes).

### 2. Event-triggered runs (Slack, Linear, GitHub)

- **Evidence**: `bots/index.mdx`, `cli/automations.mdx`, `bots/security.mdx` ("Who can ask",
  webhooks, signing secret); precheck commands that skip a scheduled run (`cli/automations.mdx`).
- **Fit**: partial. Triggers are useful (a ticket labelled in the tracker starts the SDLC line),
  but Orca's model, where requests run with the owner's access and a webhook URL is enough to
  start, conflicts with principles 1 and 8 and with separation of duties.
- **Smallest version**: a signed webhook (HMAC, required, not optional) that starts **simulated**
  runs of an allow-listed line under a registered `system` principal, with the event payload as
  the run's initial data, treated as untrusted input. Live models stay as today: a system
  principal is refused, so a trigger can only *propose* a run for a manager to start, until the
  Architect decides [ADR 0010](../adr/0010-control-room-live-lines.md) open decision 2.
- **ADR**: yes (new principal flow and an inbound surface; it answers or extends ADR 0010's open
  decision 2).

### 3. Fleet and "needs you" status views

- **Evidence**: `activity.mdx` (one feed of agent events across worktrees; items that need input
  cannot be cleared), "Needs you" and "Waiting" with a reason (`bots/index.mdx`); the
  third-party `orca-viz` shows the task graph and blocking gates read-only.
- **Fit**: principle 4 (observable) and the manager's role. Magister already has most of it: the
  Runs and Approvals screens cover cost, Andon, waiting gates across runs
  ([Control Room](../control-room.md), "Screens").
- **Smallest version**: on the Runs screen, the reason a run is waiting (which gate, since when,
  who can decide), and a line view that highlights where each live run is. Read-only, over
  existing endpoints.
- **ADR**: no, if it only reads what the API already returns; an amendment to ADR 0006 if it
  needs a new endpoint or permission.

### 4. Remote runners

- **Evidence**: `ways-to-run.mdx` (SSH host, Remote Orca Server, per-workspace cloud VM in the
  user's account), `remote-servers.mdx`, `src/main/ephemeral-vm/`.
- **Fit**: the useful part for Magister is **isolation**, not remote convenience. "Handlers are
  trusted code" and "running checks on model-written code is not sandboxed" are listed gaps
  ([Guarantees](../guarantees.md)). A disposable runner per run is one way to close them.
- **Smallest version**: a runner interface for one station kind (the SDLC check) with two
  implementations, local (today) and a disposable container or VM, the runner's identity and
  image digest recorded in the audit chain. Coordinate with PR #19 (ADR 0014, separate-user
  check boundary) rather than duplicate it.
- **ADR**: yes (security boundary, trusted-code assumption).

### 5. An integration path between Orca and Magister

- **Evidence**: the community `orca-mcp` bridge drives Orca from any MCP client with toolsets
  (`status`, `dispatch`, `admin`; all enabled by default, its `lib/toolsets.mjs`), an NDJSON
  audit log with redaction (`lib/audit.mjs`) and HMAC-signed state held by a signer under a
  different user (`lib/store-signer.mjs`). Orca's own CLI is the interface agents use
  (`cli/overview.mdx`).
- **Fit**: principle 6 (open standards, MCP). The direction matters:
  - **Orca → Magister (recommended)**: a pack whose first station ingests a pull request
    read-only, as in [Where they could be complementary](#where-they-could-be-complementary).
    No Orca dependency at all: it reads the forge, not Orca.
  - **Magister as an MCP server for agents (possible, narrow)**: read tools (line definitions,
    run status, approved artifacts) and "propose a run" for simulated lines. **Never** a tool
    that decides a gate, releases the Andon or starts a live run: agents cannot hold those
    permissions (separation of duties).
  - **Orca worker as a Magister station (not now)**: an Orca worker writes files and runs
    commands, often in Full access; Magister's agent stations are read-only by design. It would
    need to be an `external` station behind a gate and inside an isolated runner (idea 4).
- **Smallest version**: the ingest station, in a pack, with the AI-produced mark.
- **ADR**: yes, for how externally produced AI output enters a line (provenance and the
  unreviewed-AI-output rule). An MCP server would be a second ADR.

### Rejected, and why

| Orca feature | Why not for Magister |
|---|---|
| Gates an agent can resolve; coordinator approval of worker prompts | Principle 1 and separation of duties: agents and system principals cannot decide |
| Full access as the default permission | Principle 1 ("a config flag defaults to gated") and principle 8 (least privilege) |
| Governance rules as prompt text ("merge only when asked") | Principle 1: a gate cannot be something a model is asked to respect; Magister enforces it by position. Prompts can add to a gate, never replace it |
| "Whoever asked can approve"; colleagues' requests running with the owner's access | Separation of duties and principle 3: the record must name who decided, with their own role |
| Webhooks that start work for anyone with the URL unless a secret is added | Principle 8: an inbound trigger must be authenticated by default |
| Switching to another saved account when a limit is hit | Would sidestep per-provider caps and the spend ledger (principle 3, budget guarantee) |
| Phone pairing with terminal input and full file access | Principle 8; the Control Room's phone access already works through the same roles and gates. A read-only or approve-only mobile view could be reconsidered later, with seen-content binding |
| Self-edited bot memory and "look around" suggestions | Out of Magister's scope (agents do not keep state across runs); not a conflict, just not a governance feature |

## Community plugins

Read at the commits below on 2026-12-17, read-only. Star counts are not evidence and are not
used here.

| Repository | Commit | What it adds | Enforced or instructed |
|---|---|---|---|
| [i3ustudio37/orca-role-router](https://github.com/i3ustudio37/orca-role-router) (MIT) | `15385c1` | 11 roles (scout, executor, independent reviewers…), review gates before implementation, quota fallback rules, "consent only from the owner's own words" (README) | Instructed: a skill and a `SessionStart` hook that injects a notice into the agent's context (`hooks/session-start.sh`); an offline preview script that does not drive Orca (README) |
| [nvergez/orca-viz](https://github.com/nvergez/orca-viz) (MIT) | `10e1560` | A local web view of Orca's orchestration database: task graph, dispatches, gates, messages | Read-only enforced in code: `DatabaseSync(path, { readOnly: true })` (`src/server/sqlite.ts:26`); reads an undocumented schema that may change between Orca releases (README) |
| [BuildContext/orca-mcp](https://github.com/BuildContext/orca-mcp) (MIT) | `0af74ab` | An MCP server that lets any MCP client run Orca workers in worktrees | Toolsets limit what a client can call, all enabled by default (`lib/toolsets.mjs`); NDJSON audit log with redaction, no hash chain found (`lib/audit.mjs`); HMAC-signed state with the key held by a separate-user signer (`lib/store-signer.mjs`) |
| [bestagentkits/orca-mcp](https://github.com/bestagentkits/orca-mcp) (MIT) | `96abde0` | A project brief for an MCP server over Orca | No code at that commit (`README.md` and `LICENSE` only) |
| "Conflux" | — | Could not be located: a GitHub search for Conflux with Orca, agents or billing found only unrelated projects. The claim that it adds billing guardrails is not verified | — |

What the gaps they fill say: the community adds role separation, review gates, quota fallbacks,
an MCP surface and a run view, which are the governance and visibility gaps the table above
shows. Most of it is instructed, not enforced; orca-viz's read-only mode and orca-mcp's
separate-user signer are the exceptions.

## Limits of this comparison

- Orca changes quickly (the commit read was minutes old); re-check before relying on a cell.
- Only named paths were read. A feature Orca has elsewhere may be missing from the table; the
  "not found in code" cells are the ones most likely to be wrong, and are worded so.
- Nothing was run. Orca's claims about encryption, Orca Cloud's checks of "Who can ask" and
  read-only look-around were checked against code where the code is in the repository
  (`src/main/bots/bot-look-around-policy.ts` enforces a read allow-list at tool calls); Orca
  Cloud's server-side checks are in `cloud/` and were not reviewed.
- Magister features in open draft PRs (#15–#25) are mentioned as such and not counted as
  present.
