# Control Room

The Control Room is a small web service where the three human roles work
([ADR 0006](adr/0006-control-room.md), Accepted):

- **Validators** decide at gates: approve, reject with a note, or edit.
- **Managers** watch cost and status, and pull or release the Andon for one run or all runs.
- **Architects** see the installed lines (read only) and can do everything the other roles can.

It is one page with no build step and no external assets, works on a 380 px phone, follows the
system light/dark setting (with a switch) and speaks English and Italian (default from the
browser, switch in the header).

> **Limits of v0, read first.** By default run state lives in the server's memory:
> **restarting the server loses the runs in progress**. Their audit chains are kept in SQLite
> and stay verifiable, and the page lists them as "interrupted". With `persist_runs: true`
> live runs survive a restart (see [Restarts](#restarts-persist_runs), ADR 0013, Accepted; off by default).
> Run the server with a single worker.

## Run it

```bash
pip install -e ".[server,documents]" -e packs/data     # the data pack registers the retail_sales line

# 1. A key for the audit chain's HMAC (at least 32 bytes, readable only by you)
python -c "import secrets; print(secrets.token_hex(32))" > audit.key && chmod 600 audit.key

# 2. One token per person. On a terminal this prints a new random token and its digest;
#    give the token to its owner, put only the digest in the config.
magister serve --hash-token
#    Or hash a token you already have, from standard input (never on the command line):
printf '%s' "$TOKEN" | magister serve --hash-token

# 3. Start (binds 127.0.0.1:8000)
magister serve --config server.yaml --db magister.db
```

Open <http://127.0.0.1:8000> and paste your token.

`server.yaml` (the digests below are of obviously fake example tokens; make your own):

```yaml
principals:
  - id: anna
    role: architect
    token_sha256: "<64 hex characters from magister serve --hash-token>"
  - id: vera
    role: validator
    token_sha256: "<...>"
  - id: hugo                 # a second validator: an edit must be approved by someone else
    role: validator
    token_sha256: "<...>"
  - id: marco
    role: manager
    token_sha256: "<...>"
  - id: nightly-ci           # optional: a system principal may start runs, never decide
    kind: system
    token_sha256: "<...>"
audit_key_file: audit.key    # or set MAGISTER_AUDIT_KEY (not both)
# Optional:
# workspace_dir: ./runs       # where tools write; default a new temporary folder
# lines: [retail_sales]       # only these installed lines
# public_origin: https://magister.example.org   # required with --allow-remote
# session_idle_minutes: 60
# session_max_hours: 12
# max_body_bytes: 262144
# auth_failure_limit: 10
# auth_failure_window_seconds: 300
# max_active_runs: 50                # runs not yet ended, overall
# max_active_runs_per_principal: 10
# demo_pace_ms: 2000                # only with serve --demo: each simulated call really waits
# persist_runs: true                 # keep live runs across restarts (needs workspace_dir)
# identity:                          # default: provider: tokens (the digests above)
#   provider: trusted_header         # SSO through a proxy: docs/security/identity-and-secrets.md
#   header: X-Forwarded-Email
#   trusted_proxies: [127.0.0.1]     # required: the proxy's own address
# connectors:                        # save approved results: docs/save-results.md
#   results: {kind: folder, label: Approved briefs, write: 'D:\Magister\approved', lines: [document_brief]}
```

Quote the digests: YAML would read a digest made only of digits as a number.

### On a phone

Keep the server on `127.0.0.1` and put a TLS-terminating reverse proxy in front of it (Caddy,
nginx, a tunnel with TLS). Then:

```bash
magister serve --config server.yaml --host 0.0.0.0 --allow-remote   # only behind the proxy
```

`--allow-remote` is refused unless the config sets `public_origin: https://...` (the address
the phone uses). Prefer binding `127.0.0.1` even then, with the proxy on the same machine.

Any `public_origin` that is not a loopback address switches on **remote mode**, whatever the
bind address: the origin must be `https://`, `cookie_secure: false` is refused, HSTS is sent,
and the server trusts `X-Forwarded-For`/`X-Forwarded-Proto` from `127.0.0.1` (the proxy).

The proxy must:
- pass the original `Host` (or the server answers 400);
- **overwrite** `X-Forwarded-For` with the address it sees, never append to a value the client
  sent (otherwise a client can choose the address the failure counter uses);
- time out slow or half-sent request bodies and limit connections per client: the server reads
  bodies without a timeout, so a client that sends half a body and waits holds a connection.

nginx:

```nginx
server {
    listen 443 ssl;
    server_name magister.example.org;
    # ssl_certificate ...; ssl_certificate_key ...;
    client_max_body_size 256k;
    client_body_timeout 10s;
    client_header_timeout 10s;
    limit_conn perip 20;          # with: limit_conn_zone $binary_remote_addr zone=perip:10m;
    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;   # overwrite, do not append
        proxy_set_header X-Forwarded-Proto https;
    }
}
```

Caddy (sets `X-Forwarded-For` from the client address itself and ignores client values unless
`trusted_proxies` says otherwise):

```caddyfile
magister.example.org {
    request_body {
        max_size 256KB
    }
    reverse_proxy 127.0.0.1:8000
}
```

## Lines

Lines come from installed packs through the entry point group `magister.lines`: a callable
returning a `magister.hosting.LineSpec` (name, title, description, line definition, whether
the model is simulated, and `build(workspace)` giving one run's handlers, model adapter and
initial data). The data pack registers:

```toml
[project.entry-points."magister.lines"]
retail_sales = "magister_data.hosted:retail_sales"
```

`retail_sales` uses the simulated model and synthetic data. There are no scripted personas: you
decide, so its runs are **not** flagged as a rehearsal: their records say `simulated: false`, and
`run.started` says `model_simulated: true, people_simulated: false`
([ADR 0008](adr/0008-run-provenance-model-and-people.md), Accepted). The page shows a "simulated
model" chip. Unless the config opts a line in to a real model (see [Live lines](#live-lines-real-models)),
the server refuses to start a run whose model adapter is not simulated. The first rules proposal hides an
error (rule R5 drops negative amounts, which are refunds). The simulated agent revises the
rules only if your rejection note at `gate_rules` says the negative rows **are refunds**;
any other note makes the station fail, exactly as in `magister demo data`.

## Live lines (real models)

A line can run on a real, billed model ([ADR 0010](adr/0010-control-room-live-lines.md),
Proposed), but only when the server config says so, line by line. Without `live_lines` nothing
changes: every hosted line uses the simulator and no models config is even read.

```bash
pip install -e ".[server,live]" -e packs/data   # the data pack also registers retail_sales_live
```

```yaml
# server.yaml, in addition to the principals and the audit key
models_config: magister.models.yaml   # relative to this file; default $MAGISTER_MODELS or
                                      # ./magister.models.yaml (see docs/models.md for the file)
live_lines:
  retail_sales_live:                  # an installed line with a live variant
    provider: groq                    # a provider name from the models config
    model: openai/gpt-oss-120b        # optional; default: that provider's model
    budget_usd: 1.75                  # optional; default: the line's worst case with this model
    allow_low_budget: false           # true accepts a budget_usd below that worst case
```

- **Explicit opt-in.** Packs can register a *live variant* of a line (the data pack registers
  `retail_sales_live`); the server hides it unless `live_lines` names it. The key, prices and the
  provider cap (`budget_usd`) stay in the models config; the key comes from the environment
  variable named there, as for `magister models`.
- **Fail closed at startup.** The server does not start if a `live_lines` entry names a line that
  is not installed (or not allowed by `lines`), a line without a live variant, a provider that is
  not configured, a provider whose key is missing or invalid, or a `budget_usd` below the line's
  worst case with that model (unless `allow_low_budget: true`). Without `budget_usd` the run
  budget is that worst case, logged at startup ([Line budgets](models.md#line-budgets)); the
  line's own `budget_usd` is the simulator's. It also needs the `live` extra (httpx).
- **Upgrade note ([ADR 0024](adr/0024-live-run-budget-from-the-lines-worst-case.md)).** A
  `live_lines` entry whose `budget_usd` was below the line's worst case now stops the server at
  startup: raise the budget, remove it (the worst case is used), or set `allow_low_budget: true`.
- **Who may start.** Only a **manager** or an **architect** can start a run with a real model
  (permission `start_live_run`). Validators, system tokens and agent tokens are refused (403); the
  refusal is written to the engine's control chain as `run.start_denied`, coalesced like other
  refusals. Simulated lines are unchanged: anyone registered except agents can start them.
- **Confirmation.** `POST /api/v1/runs` for a live line needs `"confirm_live": true` (exactly
  the JSON value `true`); the page shows provider, model and budget and asks for a second click.
  Request bodies that repeat a JSON key are refused.
- **Truthful labels.** Live runs record `model_simulated: false, people_simulated: false` (so
  `simulated: false`); the API returns `model_provider` and `model_name`; the page shows a "live
  model: real spend" chip with the provider and model, and the run's cost against its budget.
- **Spend.** The engine applies the rules of [Real models](models.md#cost-and-budgets): a worst-case
  check before every call against the run budget and the provider cap, atomic reservations, and
  the Andon (automatic `budget_exceeded` or `provider_budget_exceeded`, or pulled by a manager).
  The provider ledger is stored in the server's database (`--db`), in its own tables, so a
  restart remembers what each provider has spent; a call in flight when the server stopped is
  charged its worst case when it starts again. A database locked by another process cannot make
  a billed call disappear: the call is charged in the run, and the closing audit record is
  retried for 30 seconds. Refusals still pending in the coalescing window are written to the
  audit chain when the server shuts down.
- **Secrets.** No key, key variable or provider URL appears in the API, the page, the audit chain,
  the ledger tables or the logs. `GET /api/v1/models` (managers and architects only) returns, per
  configured provider, its name, model and whether a key is present (`key_present`), nothing else.

Live runs still execute in the request that starts or decides them: a slow provider makes that
request slow (bounded by the provider's `timeout_s` and `deadline_s`).

## Screens

| Screen | Who uses it | What it shows |
|---|---|---|
| Runs | everyone | status, cost against budget, Andon flag, waiting gate, live model and provider; start a run (live lines: managers and architects, after a confirmation) |
| Approvals | validators | the queue of gate requests; for each, the artifacts under review with their content, who produced them, the recorded SHA-256 and the SHA-256 the page computed itself; inspector verdicts and AI output nobody reviewed are labelled **AI-generated, advisory**; Approve, Reject (note required), Edit |
| Run detail | everyone | summary, cost per station and model, audit verification recomputed by the server, the timeline from the audit chain (oldest first, in pages of 200, filterable: gates, Andon, refusals, model calls) |
| Andon | managers, architects | stop one run or all, release (with extra budget after a budget stop), always behind a confirmation step with a reason |
| Lines | architects | the stations of each installed line, gates highlighted (read only) |

Buttons a role cannot use are hidden, but that is only a convenience: the server passes every
action to the engine, which decides.

### Help on the page

Help is a read-only layer over the same data; it never decides anything and never holds the
only copy of a fact (what a tip says is also on the page or in these docs).

- **Tips.** Status badges, gate and station names, roles, the Approve, Reject, Edit, Andon
  and Start buttons, cost bars, the hash "matches" ticks and the AI-generated, simulated and
  DEMO labels each explain, in one or two sentences, what they are, why they matter and what
  to do now. A station also shows the hint its pack writes in its use-case card (`hints`).
  One shared component (`static/tips.js`) serves the console and `/visual`: it opens on
  mouse hover, on keyboard focus (Escape closes it) and on a tap on a touch screen, and
  sets `aria-describedby` while open. Text only, never HTML.
- **Next step.** A strip under the tabs says what to do now, from the state and your role:
  the Andon is pulled; *N gates wait for you* (with a link); *you started this run: someone
  else must decide* (in demo mode, with the names); your role cannot decide; or nothing waits.
- **What is happening** (💬 button, bottom right). A side panel that tells a first-time user,
  in plain words, what the run in front of them is doing (**Now**), whose move it is (**Whose
  move**: you, another person with their name and role, nobody, or the machine), what to do and
  what each button does (Approve, Reject, Edit, Stop, Release, and the live confirmation), and
  why a run stopped. It opens by itself once per step that needs you: a gate you may decide, a
  gate you started and someone else must decide, a stop, the end or failure of a run, the live
  confirmation. It opens by itself only on a screen wide enough to keep it beside the page (1200
  pixels or more); on a narrower screen it would cover the buttons you need, so the 💬 button is
  marked *new* instead and you open it when you want. Close it with × or Escape; the 💬 button
  reopens it. When an AI station fails,
  the panel and the run page say why in plain words (an answer in the wrong form after its
  repair, a provider call that failed, the provider's spending cap) and show the engine's own
  error text from the `station.failed` record, to people with a role only (agent and system
  tokens get the plain reason, never the text). The panel reads the coach
  (`GET /api/v1/visual/runs/{id}/coach`: `step`, `attention`, `actor`, `actors`,
  `failed_station`, `reason`, `reason_raw`); it decides nothing.
- **What this line is about.** The line's story, from its pack's use-case card
  (`magister_usecase.yaml`, [Packs](packs.md#use-case-card-for-the-guided-demo)): the business
  problem, what the AI does and what plain code checks, the people, what is decided at each gate
  and what "done" looks like. It shows under the line picker when you start a run, on the run
  page (the current gate marked), at the top of the gate page ("At this gate you decide: ...")
  and in the panel.
- **Factory floor** (🏭 on the run page, **See the factory floor ↓**). The run drawn as a line of work
  places, one card per station in the line's order: AI agents (🤖), the AI inspector (🔍), plain
  code (⚙️, marked when it writes) and the people at the gates (👤) each look different. A card
  says what the station does (from the pack's `roles` and `gates`), which provider, model and
  tier it ran on (from `model_routing` in `run.started`: `sim-1` is the line's default,
  `sim-1:small` the `small` tier of ADR 0023), what it received and handed over (artifact ids
  with their hash), its calls, tokens and cost, its state (waiting its turn, working, a person
  decides, done, refused, stopped) and the attempt number after a rework. Arrows between cards
  name the hand-offs. The station working now is lit, and the floor refreshes with the page.
  Stations of one parallel group (ADR 0016: `parallel: <group>` on the line's member stations
  and on their `station.started` / `station.finished`) sit side by side and can be lit
  together. The floor reads the group from `parallel.started` (members in line order,
  `max_parallel`) and its result from `parallel.joined` (all finished, one failed and the others
  were cancelled, stopped by the Andon). A lane runs from its `station.started` to its
  `station.finished`, `station.failed` or `station.cancelled`: while open the station is
  working, a cancelled one says why (a sibling failed, or the Andon), and a member that has not
  started yet is queued. Model calls are counted by their `station` field, since branches
  interleave in the chain. A counter says how many AI agents are working now in the run. Lines
  without groups are drawn one station per row, as before.
  A master of an orchestrated line (ADR 0025) shows its waves under its card: one card per worker
  task (kind, task id, model, cost, state), the supervisor's verdict after each wave (written or
  missing, advisory), and the round, task and worker counters against the line's bounds. Worker
  records never count as the master's attempts; their calls count in the master's cost.
  Who decided at a gate is shown to people with a role only. Everything comes from the audit
  chain and the line definition (`GET /api/v1/visual/runs/{id}/floor`); the floor adds no
  engine data and decides nothing.
- **At work now** (🏭 on the Runs page). Across the active runs: how many runs are active, AI
  agents and code steps working, and gates waiting for a person, with one line per run naming
  the station it is at, or each station of a parallel group at work (`GET /api/v1/visual/floor`).
  Inside one run the stations work one after another unless the line groups them, and the card
  says so.
- **First visit.** A three-step introduction appears once (remembered in this browser's
  local storage only) and opens again from the **?** button in the header.

![Next step strip and a tip on a status badge](images/control-room/18-next-step-and-tip.png)

| | |
|---|---|
| ![The starter is told who must decide](images/control-room/21-next-step-starter.png) | ![First-visit introduction, in Italian](images/control-room/22-intro-it.png) |
| ![Approve explains what it does](images/control-room/19-button-tip.png) | ![Why a rubber-stamped run failed, in plain words](images/control-room/20-rubber-stamp-reason.png) |
| ![A tap opens a tip on a phone](images/control-room/23-tip-on-tap-phone.png) | ![DEMO run chip and a station tip in the visual views](images/control-room/24-visual-demo-chip-station-tip.png) |
| ![The live confirmation explained before anything is billed](images/control-room/27-panel-live-confirm.jpg) | ![The manager who started the run is told the validator decides](images/control-room/28-panel-manager-at-gate.jpg) |
| ![The line's story under the line picker](images/control-room/32-story-start-form.jpg) | ![The story on the run page, and what the validator decides at this gate](images/control-room/33-story-run-page-and-panel.jpg) |
| ![The validator is told it is their move and what each button does](images/control-room/29-panel-validator-at-gate.jpg) | ![A failed AI station: the reason in plain words and the engine's error](images/control-room/30-panel-failed-station-error.jpg) |
| ![The factory floor: stations in order, the gate waiting for a person](images/control-room/35-floor-deciding.it.jpg) | ![A rework: attempt 2 after the validator's note](images/control-room/36-floor-rework.it.jpg) |
| ![Two model tiers on one line: sim-1:small for tests and the inspector](images/control-room/37-floor-small-tier-inspector.it.jpg) | ![At work now, across runs](images/control-room/38-at-work-now.it.png) |

## Visual views (`/visual`, read only)

A second page, linked from the tabs as **Guided demo ↗**, shows what the engine recorded as
pictures and plain sentences ([ADR 0020](adr/0020-control-room-visual-views.md), Accepted). It
uses the same sign-in (the session cookie is shared; a token works too), the same language and
theme settings, and never changes a run: decisions and the Andon stay on the main page.

| View | What it shows |
|---|---|
| Guide | the guided demo, the page that opens first: scenarios to choose from, use-case cards, the demo people (in demo mode) and a glossary. See [Guided demo](#guided-demo) |
| Overview | lines available; runs by status; gates waiting for a human, with how long (runs stopped by the Andon are not counted: they cannot be decided until it is released); the Andon (line-wide or per run); model spend today against the budgets of runs started today; for the newest 20 runs, the audit verification recomputed with the key and the head hash; simulated or real model per run (ADR 0008), always in words |
| Live story | the line as a diagram (stations in order, kind, side effect, gates with their reject rule), each station's state written out (done, running, waiting for a human, approved, rejected, failed, stopped, not reached), model calls, tokens and cost per station; a "Now" box with the current step; the narration of every audit record in plain language; the history of each gate (round 1 rejected by vera with her note, round 2 approved by hugo); refreshed every 2 seconds |
| Presenter mode | the story for a projector: large type, high contrast, the current step outlined, the last six events. Button in the header, or the **P** key; **Esc** leaves |
| Audit log | the chain of one run, oldest first, filterable (gates, Andon, model calls, stations, artifacts, refusals, start and end), each record with its sentence, actor, `prev_hash → hash`, and its contents for people with a role; the verification result with the full head hash, whether the chain is sealed and whether it was compared with the head this process holds |
| Costs | spend by station and by model (all runs, or one), the budget burn of a run (spend after each model call against its budget, with a table view), and a table per run. First-pass rate, rework and reconciliation appear when the FinOps module (`magister.finops`) is installed |
| Compare | two runs of the same line side by side: where their paths first differ, what stopped the one that did not complete (a person at a gate, a deterministic check, the Andon, an AI station, an integrity check), both diagrams and gate histories, and cost per station A against B |
| Report | **Download report (HTML)** on the story: one self-contained file (no scripts, no external assets, its own light/dark styles) with the summary, verification and head hash, the line, the gate history, the narration and the cost per station. A hand-out after the demo |

Narration, for example:

> Agent `profile` called model sim-1 (simulated): 154 tokens, $0.0015.
> Gate `gate_rules` is waiting for a validator (1 artifact(s) to review).
> vera rejected at gate `gate_rules` with notes: “the negative rows are refunds”; retry 1/2.
> Andon pulled automatically: budget (spent $0.05 of $0.03).

**Who sees what.** Every view needs an authenticated principal, as the rest of the API.
Record contents and free text (rejection notes, error messages, Andon reasons) are shown only
to **people with a role**; agent and system tokens see the structure (types, actors, states,
hashes, verification) and the page says that the rest is withheld. This rule belongs to these
views; the v1 endpoints above are unchanged.

**Why polling.** The story polls every 2 seconds with `X-Magister-Poll: 1`, so a screen left
open never keeps a session alive; Server-Sent Events cannot send that header. The page redraws
only when the run's records or status change.

**Accessibility.** Keyboard reachable (every station and bar is focusable), no meaning by
colour alone (states and outcomes are written with an icon and a word), charts have a table
view, colours are a validated blue/orange pair for light and dark, presenter mode raises
contrast, `prefers-reduced-motion` and `forced-colors` are respected.

API (all `GET`, same authentication as the rest):

```bash
curl -s -H "$H" $B/visual/overview
curl -s -H "$H" "$B/visual/runs/RUN_ID/story?lang=it"
curl -s -H "$H" "$B/visual/runs/RUN_ID/audit?types=gate.,andon.&offset=0&limit=200"
curl -s -H "$H" "$B/visual/costs?run=RUN_ID"
curl -s -H "$H" "$B/visual/compare?a=RUN_A&b=RUN_B"
curl -s -H "$H" -o report.html "$B/visual/runs/RUN_ID/report?lang=en"
```

For a demo with the simulated data line: start a run and reject `gate_rules` with a note that
says the negative rows are refunds (the careful reviewer), start a second run and approve every
gate (the hasty one), then open **Compare**: the second run is stopped by the deterministic
`reconcile`/`catalogue` check even though a person approved every gate.

### Guided demo

For people who are not developers. Three parts, all read only
([ADR 0020](adr/0020-control-room-visual-views.md), decisions 8-11):

- **Use-case cards.** One per installed pack, from the pack's `magister_usecase.yaml`
  ([Packs](packs.md#use-case-card-for-the-guided-demo)): the business problem, what the agents do,
  where people decide, what is simulated and what to watch for. The story shows the card of the
  run's line.
- **The coach** (in **Live story**, next to the diagram). What is happening now and what to do
  next, for the person looking, from the station and gate kinds, the audit records and the
  configured roles. For example:

  > ▶ Gate `gate_clarify` is waiting for a person to decide on the work of `clarify`.
  > ➜ You started this run, so someone else must decide (separation of duties): the buttons
  > stay off for you. In the demo: open the Control Room in a private window and sign in as
  > hugo (validator) or vera (validator).
  > 💡 Reject with a note to see the agent redo the work (2 of 2 retries left).
  > 📘 Edit the questions to answer them (Q1: start with 'The last 36 months'...). *(the pack's hint)*
  > ℹ Model simulated: no key, no cost. The people deciding are real.

  Every concept (gate, agent, tool, inspector, side effect, separation of duties, Andon, budget,
  audit chain, simulated or real, rework, roles) has a **?** that opens a short explanation and
  a link to its doc. The coach says what the engine *would* accept; the engine still decides.
- **Scenarios.** *Happy path*, *Reject and rework*, *Separation of duties*, *The validator
  rubber-stamps: the check still stops it*, *Andon and budget stop*: each checklist ticks itself from the audit records of the run you follow (the newest
  by default). *Tampered audit detected* runs on the command line on a copy of a demo database
  (`deploy/magister_tamper_demo.py`, then `magister audit verify`), so it is ticked by hand.

- **Check reports.** A deterministic check that writes `{"passed": false, "problems": [{"code",
  "detail"}]}` (or `{"verdict": "fail", "checks": [...]}`) is read by convention. At a gate whose
  work is such a report, and only when a writing step reads it, the coach and the gate page say
  before the click that the step will refuse. A run that a check stopped ends with the reason in
  plain words (counts per kind of problem); the engine's text stays in a "Technical detail"
  toggle, for people only.
- **Before the click.** If you started the run (separation of duties) or edited the work, the
  gate page turns Approve, Reject and Edit off and says why; the Approvals badge counts only the
  gates you can decide. The engine still checks and records every attempt.

**Demo mode** (`magister serve --demo [--demo-tokens FILE]`, loopback only):

| | Without `--demo` | `--demo` | `--demo --demo-tokens FILE` |
|---|---|---|---|
| Banner "DEMO, not for real use" on both pages | no | yes | yes |
| Demo people panel (names, roles, permissions) | no | yes | yes |
| Tokens in the panel | no | no | only tokens whose digest is in the config, people only |
| `demo.started` in the engine's control chain | no | yes | yes (says tokens are shown, never the tokens) |
| Runs marked "DEMO run" (`demo: true` in `run.started`, in every view and the report) | no | yes | yes |

The server refuses `--demo` with a non-loopback bind, `--allow-remote` or a public origin. The
panel answers only a signed-in person whose browser is on the same machine
(`GET /api/v1/visual/demo/personas`, `Cache-Control: no-store`). It adds **no way to act as
someone else**: open `http://localhost:PORT` in a private window and paste that person's token.

A run started on a `--demo` server is a demonstration, never evidence of separation of duties:
the mark is inside its hash chain and stays after a restart. Agent and system tokens never see
Andon reasons, in the visual views or in the Control Room API (ADR 0020, decision 12).

```bash
curl -s -H "$H" "$B/visual/usecases?lang=it"
curl -s -H "$H" "$B/visual/runs/RUN_ID/coach?lang=en"
curl -s -H "$H" "$B/visual/scenarios?run=RUN_ID"
curl -s $B/visual/demo                                  # {"demo": true|false}, no sign-in
```

#### Alone at the keyboard: a simulated second person

The person who starts a run cannot decide it, so a presenter alone needs a second person. In
demo mode only (`--demo`, on this machine, with the token identity provider), a gate you cannot
decide shows **Let vera decide (simulated)**: pick the person and how they decide.

| Behaviour | What the demo person does |
|---|---|
| Careful | Approves only when no check report fails; otherwise rejects with a note made from the report |
| Rubber stamp | Approves everything with "ok": watch the deterministic check still stop an incomplete result |
| Reject with a note | Rejects with your note |

The engine decides as that person, with every check: asking for the run's starter is refused
and recorded. `gate.decided` says `simulated_person: true`, the behaviour and who asked; the run
card, the story and the coach show it. The Guide's *Alone at the keyboard* scenario walks through
it, and opens by itself when you are the only person signed in
([ADR 0020](adr/0020-control-room-visual-views.md), decision 16).

| | |
|---|---|
| ![Let a demo person decide, on a gate you cannot decide](images/control-room/25-alone-let-vera-decide.png) | ![The coach says the person was simulated](images/control-room/26-coach-simulated-person.png) |

### How a decision is bound to what you saw

The page receives each artifact as the exact canonical JSON text the engine hashed. It shows
that text (indented without being parsed, so numbers appear exactly as stored), computes its
SHA-256 in the browser and sends those hashes as `seen_sha256`. If the content changed in the
meantime, or the page and the server disagree, the engine refuses the decision. Hashing needs
a secure context (`https://` or `http://127.0.0.1`); elsewhere the buttons stay disabled.
Invisible and direction-changing characters (bidi overrides, zero-width spaces, control
characters) are shown as visible `\u{XXXX}` codes, with a warning above the content.

Below the artifacts under review, the page lists the steps after the gate that write or send
("After approval, these steps act on the world"), with what each will read **as it exists now**,
shown in full, including what steps placed between the gate and the write step pass along, the
run's initial data (every step can read it), and the inputs that will only be produced after the
approval (nobody can have seen those). It hashes what it shows and sends the hashes of these
expanded artifacts and of the initial data as `seen_context_sha256`; the engine refuses the
decision if any of them changed or is not current. The collapsed context (what the reviewed
artifacts were derived from, possibly a version an edit replaced) is hash-checked but marked
"shown for context only" and never bound. Content over 64 KiB (UTF-8 bytes) is listed with a
visible warning, recorded as `unseen_context` and not bound; if any listed artifact is reported
altered, the buttons stay disabled ([ADR 0009](adr/0009-gates-bind-what-side-effects-act-on.md),
Accepted).

History runs whose chain does not state its provenance (written before ADR 0008) carry a
"flag only: written before ADR 0008, people may be real" chip and are never shown as a
rehearsal.

When an approval saves a file ([Save approved results](save-results.md)), the page also shows
the destination's label, the file name and the whole text. It hashes that text and the object that
describes the write, and sends the result as `seen_writes_sha256`. If the file cannot be prepared,
or the hashes disagree, only the approval is disabled: an edit or a rejection still works.

An **edit** is sent as JSON text and parsed by the server. It becomes a new artifact that
returns to the same gate: the engine refuses an approval by the person who edited it, so a
second validator decides.

## API

JSON under `/api/v1`, OpenAPI at `/api/v1/openapi.json` (the Swagger UI is off: it loads
assets from a CDN). Errors always look like `{"error": {"code": "...", "message": "..."}}`.

```bash
B=http://127.0.0.1:8000/api/v1
H="Authorization: Bearer $TOKEN"
curl -s -H "$H" -X POST -H 'Content-Type: application/json' -d '{"line":"retail_sales"}' $B/runs
curl -s -H "$H" -X POST -H 'Content-Type: application/json' \
  -d '{"line":"retail_sales_live","confirm_live":true}' $B/runs   # managers, architects
curl -s -H "$H" $B/models     # managers, architects: provider, model, key_present
curl -s -H "$H" $B/gates
curl -s -H "$H" $B/runs/RUN_ID/gate          # content + content_sha256; side_effects, acts_on
curl -s -H "$H" -X POST -H 'Content-Type: application/json' \
  -d '{"decision":"approve","note":"ok","seen_sha256":{"profile.report.v1":"<sha256 of content>"}}' \
  $B/runs/RUN_ID/gates/REQUEST_ID/decision
curl -s -H "$H" -X POST -H 'Content-Type: application/json' \
  -d '{"reason":"checking","confirm":true}' $B/runs/RUN_ID/andon
curl -s -H "$H" -X POST -H 'Content-Type: application/json' \
  -d '{"reason":"ok","confirm":true,"extra_budget_usd":0.05}' $B/runs/RUN_ID/andon/release
curl -s -H "$H" $B/runs/RUN_ID/audit/verify
curl -s -H "$H" "$B/runs/RUN_ID?offset=0&limit=200&types=gate.,andon."   # timeline page
curl -s -H "$H" "$B/audit/verify?offset=0&limit=100"                     # every chain, paged
```

Also: `GET /healthz` (public, says only `ok`) and `GET /metrics` (authenticated,
Prometheus text format, aggregate counts only: live runs by status, pending gates, global
Andon).

## Security model

**Authentication** is the server's job; **authorisation** is the engine's.

- Tokens are stored only as SHA-256 digests; a presented token is compared with every digest
  in constant time. Tokens are never logged, echoed, accepted in URLs or put in telemetry.
- The browser exchanges the token once for a session: an HTTP-only, `SameSite=Strict` cookie
  (`Secure` and `__Host-` prefixed over HTTPS) plus a CSRF token that must accompany every
  state-changing request. Scripts can send `Authorization: Bearer` instead.
- State-changing requests from another origin (`Origin`, `Sec-Fetch-Site`) are refused, and
  the `Host` header must be a loopback name or the configured public origin (DNS rebinding).
- Headers: a strict CSP with no inline script or style and `frame-ancestors 'none'`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `nosniff`; no CORS at all;
  `Cache-Control: no-store` on the API; HSTS with `--allow-remote`.
- Bodies are capped (256 KiB by default, chunked too). After 10 failed authentications per
  client address in 5 minutes, further failures get 429 and are no longer logged; a correct
  token is always accepted, so nobody can lock a person out. Authorization schemes other than
  `Bearer` are ignored.
- Cookie sessions are for people only (agents and systems use Bearer tokens), at most five per
  principal; background polling does not keep a session alive.
- Refusals are written by the engine but coalesced: the same refusal by the same principal on
  the same chain is written once a minute, with a count of the repeats, and pending counts are
  written before the run's closing record. Refusals of the global Andon go once to the
  engine's control chain (`control-...`, linked from the Andon page's API as `control_chain`).
- Starts are checked by the engine before a workspace is prepared and capped (50 active runs,
  10 per principal by default). A start with a real model needs a manager or an architect; the
  refusal is recorded in the control chain (`run.start_denied`).
- Persisted runs of earlier processes are shown only after their chain verifies with the key;
  a forged or malformed chain shows as `unreadable`.
- The page inserts every server value as text; a test fails if its code uses `innerHTML`,
  `outerHTML`, `insertAdjacentHTML`, `document.write` or `eval`, and a headless browser test
  renders hostile artifact content and notes.
- The engine gets the configured principals as its `directory` and signs every audit record
  with the HMAC key. Refused decisions and refused Andon actions are written into the run's
  audit chain by the engine (`gate.decision_denied`, `andon.denied`).
- Verification (`/audit/verify`) recomputes the chain from the database with the key; for live
  runs it also compares with the head held in memory, which catches truncation. Runs from an
  earlier process are verified without that anchor (the page says so).

## Restarts (`persist_runs`)

[ADR 0013](adr/0013-persistent-run-state.md) (Accepted; off by default). With `persist_runs: true` (and an
explicit `workspace_dir`, which must stay the same between restarts) the server saves the
state of every run that has not ended in its database (`--db`), next to the audit chain, and
restores it when it starts:

- A run **waiting at a gate** comes back waiting at the same gate request; people decide it as
  before, with the same content hashes.
- A run **stopped by an Andon** stays stopped. A pulled **global Andon stays pulled**: it is
  rebuilt from the control chain, which continues across restarts. If that chain does not
  verify, the server starts with the global Andon pulled.
- A run that was **between two steps** comes back stopped by an automatic Andon (`restarted`):
  a manager releases it to continue. Nothing runs at boot.
- A run whose **step was executing** when the server stopped is **not run again**: it ends as
  `failed`, with `station.interrupted` (which step, its side effect) in its chain. Start a new
  run if needed.
- A run whose chain moved past its last save (a crash in the short window between an audit
  record and the save that follows) also ends as `failed`; it is not retried automatically
  (accepted by the Architect). Start a new run if needed.
- The global Andon is pulled at start if a control chain does not verify, or if the record of
  the current control chain is missing or points at an older chain. A database used before
  without `persist_runs` therefore comes up with the Andon pulled once: a manager releases it.
- Every saved document is signed with the audit key and checked against the run's audit chain
  (line fingerprint, initial data, position in the chain, artifact hashes, pending gate, the run's
  Andon and budget, and spend not lower than the chain records). Nothing is restored without the
  audit key (the Control Room always has one). A run
  whose state fails a check ends as `failed` with the reason in its chain. Restored runs carry a
  `run.restored` record.
- A line must support resuming (`LineSpec.resume`; `retail_sales` and `retail_sales_live` do).
  Runs of other lines, of lines no longer installed or changed, or of a live line no longer
  configured with the same provider and model, end as `failed` at the restart.

Not kept across a restart: browser sessions (people sign in again), rate-limit counters,
refusal counts of the last minute not yet written, and runs started with `persist_runs` off.
The saved state holds the payloads of live runs (removed when a run ends): protect the
database file like the audit key. Do not point two servers at the same database.

Upgrades: saved runs carry a format version and the tables a schema version. A new release
migrates what the previous release saved; a database written by a newer release stops the
server ("upgrade Magister") rather than being misread. `persist_runs: true` will stay valid
when other stores arrive (it will mean SQLite in the audit database).

### Limits (v0)

- Without `persist_runs`, run state and the global Andon are in memory and a restart loses
  them (the audit chain stays). Sessions and rate-limit counters are always in memory.
- Every authenticated principal can read every run, gate and line (live runs included; only
  `/models` is restricted). Any registered human or system principal can start a simulated run
  (agents cannot); a run with a real model needs a manager or an architect (ADR 0010).
- No TLS in the server, no native OIDC/SSO/MFA (single sign-on works through a signing-in
  proxy with `identity: {provider: trusted_header}`, ADR 0021, with its header-spoofing threat:
  see [identity and secrets](security/identity-and-secrets.md)), no token rotation without
  restart.
- Behind a proxy, the auth-failure limit counts per address the proxy reports; with
  `X-Forwarded-For` missing, everyone shares one counter (only failures are affected).
- A client sending half a request body holds a connection until the proxy times it out.
- Runs that ended stay in memory until restart (only active runs are capped).
- Stations run in the thread of the request that triggered them; a slow real model makes that
  request slow.
- The provider spend ledger is cumulative and has no time window or reset command; raise the
  provider's `budget_usd` to allow more. Set the provider's own spend limit too.
- Installed packs are trusted code, like handlers (see
  [the threat model](security/threat-model.md)).
- Telemetry: one span per request with method, route template and status code only. Recent
  FastAPI versions add their own request spans, which include the URL path (run ids, never
  tokens or payloads).
