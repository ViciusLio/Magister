# Demo runbook

[Italiano](demo.it.md)

A presenter's script for a 26-minute live session, plus questions. It shows:

1. **how Magister works**: agents run a line, people decide at gates, everything is recorded;
2. **how easily it is configured**: one YAML file for a model, one for the server;
3. **its potential**: budgets and the Andon, hash-bound approvals, a verifiable audit trail,
   OpenTelemetry;
4. **the range of use cases**: see [Use cases](use-cases.md);
5. **use cases that run for real**: the data line and the spec line on a real model with your
   own key, and the SDLC line (simulated on `main`, with a slot for a real run).

There are two paths and you need both:

| Path | Runs | Where |
|---|---|---|
| **Windows (local)** | Use case 1 (data line), simulated and with a real model; the Control Room; the spend ledger and audit verify | your laptop, Python virtual environment, no Docker |
| **Codespace** | Use case 2 (SDLC line, needs Linux); traces in Jaeger | GitHub's cloud, from `.devcontainer/devcontainer.json` |

Each step below says what to **show**, what to **say**, what to **expect**, and what to do
**if it fails**. Commands marked *tested* were run on Windows 11 with PowerShell 5.1 while this
page was written. Commands marked *CI* are run on every pull request by GitHub Actions
(Linux). Commands marked *not run* need a real API key, which was not available; they follow
[Real models](models.md), whose adapters are tested against a fake server only.

## 5-minute setup (Windows, PowerShell)

Python 3.10 or later and git. From an empty folder:

```powershell
git clone https://github.com/ViciusLio/Magister
cd Magister
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[server,live]" -e packs/data -e packs/pm -e packs/sdlc -e packs/spec
magister demo
```

*Tested.* The last line prints `installed demos: data, pm, sdlc, spec`. If `Activate.ps1` is blocked,
run `Set-ExecutionPolicy -Scope Process RemoteSigned` first (this window only).

First run, simulated (no key; about 10-20 seconds on a laptop, the first time longer):

```powershell
magister demo data --out demo\careful
```

*Tested.* Expect, at the end:

```
  final status    completed (expected for 'careful': completed)
  published       yes
  model cost      $0.0110 over 5 calls
  audit chain     verified, head 6fb0873b9ac974f6 (42 records)
```

A real model: copy the example config, keep one provider, put the key in the environment.

```powershell
Copy-Item magister.models.example.yaml magister.models.yaml   # git-ignored
notepad magister.models.yaml
```

For this demo, make the providers section read exactly:

```yaml
version: 1
providers:
  groq:
    api_key_env: GROQ_API_KEY
    model: openai/gpt-oss-120b
    budget_usd: 1.00   # cap for this provider in the ledger
    # No prices on purpose: each call is charged its cap (0.05 USD per started 1024 tokens of
    # the station's max_tokens: 0.05 to 0.20 USD a call on the data line), an upper bound
    # and never zero, so the budget stop in segment 3 can fire.
    # The example's "{input: 0, output: 0}" is right for a free tier but makes every worst
    # case zero.
```

```powershell
$env:GROQ_API_KEY = "<your key>"   # this window only; never in a file you commit
magister models list               # key present? never prints the key
magister models check --provider groq
```

*`models list` tested* (without a key it says `no` in the key column). *`models check` not
run with a key*: without one it prints `FAIL  groq ... environment variable GROQ_API_KEY is
not set`; with a valid key it should print `ok`, the latency and the cost of one tiny call.

Free tiers exist for Groq, Gemini, OpenRouter and others (see [Real models](models.md#getting-a-free-key));
set a spend limit in the provider's console as well.

## Before the audience arrives (20 minutes)

**Windows, Control Room.** One script writes the server config with four demo people and an
audit key, and prints their tokens:

```powershell
$env:MAGISTER_DEMO_DATA = "$PWD\demo-data"
python deploy\magister_demo.py config
python deploy\magister_demo.py tokens
magister serve --demo --demo-tokens demo-data\identities\tokens.json --config demo-data\config\server.yaml --db demo-data\magister.db
```

*Tested.* `tokens` prints one line per person (`anna` architect, `vera` and `hugo` validators,
`marco` manager). Tokens and the HMAC key are in `demo-data\identities`; the config holds only
SHA-256 digests. Keep this window open: the server runs in it. It prints `DEMO MODE, not for
real use`.

- Open <http://127.0.0.1:8000/visual#/guide> and paste anna's token. This is the **guided
  demo**: a red banner says *DEMO, not for real use*, and the **Demo people** panel lists each
  person, their role, what they can do and their token, with a Copy button.
- Copy vera's token. Open <http://localhost:8000> in a private window and paste it. (`127.0.0.1`
  and `localhost` are different origins, so the two sessions do not share a cookie.)

**What demo mode is, and is not.** `--demo` adds the banner and the people panel; it adds no way
to act as someone else: every action still needs that person's own token. The server refuses
`--demo` unless it is bound to loopback without `--allow-remote` or a public origin, shows
tokens only to a signed-in person whose browser runs on the same machine, shows only tokens
whose digest is in the config, and writes `demo.started` to the audit trail
([ADR 0020](adr/0020-control-room-visual-views.md)). Never use it with real people's tokens.
Without `--demo-tokens` the panel lists people and roles and says how to print the tokens;
without `--demo` there is no banner and no panel, and the guide still works.

For the real-model segment in the Control Room, stop the server (Ctrl+C), then:

```powershell
$env:GROQ_API_KEY = "<your key>"
$env:MAGISTER_DEMO_LIVE_PROVIDER = "groq"
# run budget: the line's worst case, 1.70 USD here (MAGISTER_DEMO_LIVE_BUDGET_USD to set another);
# provider cap 1.00 (MAGISTER_DEMO_PROVIDER_CAP_USD)
python deploy\magister_demo.py config      # now says: Live models: ON for retail_sales_live
magister serve --config demo-data\config\server.yaml --db demo-data\magister.db
```

The server refuses to start if the key is missing. Without `MAGISTER_DEMO_LIVE_PROVIDER`, the
config has no `live_lines` and the server hosts only simulated lines (ADR 0010). *Tested with a
local provider that cannot be reached* (no key available): the config, the start and the
budget stop behave as described below; the validator's refusal is covered by the server's
tests; *nothing was run against a real provider*.

**Codespace.** On GitHub: **Code → Codespaces → Create codespace on main** (or on the branch
you demo). The container installs everything (about 3 minutes). Then, in its terminal:

```bash
docker compose -f deploy/compose.yaml up -d otel-collector jaeger
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf \
       OTEL_TRACES_EXPORTER=otlp OTEL_METRICS_EXPORTER=otlp OTEL_LOGS_EXPORTER=none \
       OTEL_SERVICE_NAME=magister-cli
opentelemetry-instrument magister demo sdlc --persona careful --workdir /tmp/rehearsal
```

*CI* runs the same commands on Linux. Open the **Ports** tab, open port 16686 (Jaeger) in the
browser and check that the service `magister-cli` is listed. Do one rehearsal of both SDLC
personas, then use fresh `--workdir` folders on stage.

The Codespace has no model key unless you add one as a Codespaces secret. The SDLC demo needs
none, and it should not see one: its checks run code that can read the environment. Run it as
shown below, with `env -i`, if you added a secret.

## The guided mode in one minute

The **Guide** tab (`/visual#/guide`, also *Guided demo ↗* on the Control Room page) is made for
people who are not developers:

- **Choose what to show**: six scenarios, each one guarantee. *Happy path*, *Reject and
  rework*, *Separation of duties*, *The validator rubber-stamps: the check still stops it*,
  *Andon and budget stop* tick their checklist by themselves
  from the audit trail of the run you follow; *Tampered audit detected* is a command-line
  exercise on a copy of a database, ticked by hand.
- **The use cases**: one card per installed pack, in plain words: the business problem, what
  the agents do, where people decide, what is simulated, and what to watch for. Packs ship the
  text in `magister_usecase.yaml` ([Packs](packs.md#use-case-card-for-the-guided-demo)).
- **Live story → Guide**: next to the line diagram, a coach says what is happening now and what
  to do next, for the person who is looking. For example: *"Gate `gate_profile` is waiting for
  a person to decide on the work of `profile`. You started this run, so someone else must decide
  (separation of duties)... sign in as hugo (validator) or vera (validator)."*, or the tip *"Reject with a note to see the agent redo the work (2 of 2 retries
  left)."*
- Every word with a **?** (gate, Andon, budget, audit chain, simulated or real, roles...) opens
  a two-line explanation with a link to its page. Press **P** for presenter mode.

The guide only reads: it says what the engine would accept or refuse, and the engine still
decides.

## The script (26 minutes)

| Time | Segment | Path |
|---|---|---|
| 0:00 | 1. How it works | Windows |
| 0:03 | 2. Use case 1, simulated: careful vs rubberstamp, the audit | Windows |
| 0:10 | 3. Use case 1 with a real model: budget, ledger, audit | Windows |
| 0:15 | 4. FinOps: what the work cost, and what was thrown away | Windows |
| 0:18 | 5. Use case 2: ticket to PR, and a trace | Codespace |
| 0:23 | 6. A third line (spec), the range of use cases, the limits | Windows, [Use cases](use-cases.md) |
| 0:26 | Questions | |

### 1. How it works (3 minutes)

**Show** the Guide tab: the card *Daily sales consolidation*. Read its problem aloud, then
open anna's Lines screen: the stations of `retail_sales`, the three gates highlighted.

**Say**: "Magister runs lines of AI agents like a factory runs a production line. Agents
produce; people hold the cord. Three human roles: the architect defines the line, the
validator decides at gates, the manager watches cost and can stop everything (the Andon).
The engine refuses a line where unreviewed AI output could reach a step that writes or
sends. Every step goes into a hash-chained audit trail."

**Say** (configuration): "Everything you will see is configured by two small YAML files: the
models file, one block per provider with its key variable, prices and a cap; and the server
file, people with token digests, an audit key, and which lines may use a real model."
Show `demo-data\config\server.yaml` and `magister.models.yaml` for a few seconds.

### 2. Use case 1, simulated (7 minutes)

**The story**: three branches send daily sales exports with the usual defects. Refunds are
negative amounts and are legitimate. The agent's first cleaning rules hide a mistake: rule R5
drops every negative row, which overstates revenue.

0. **Show** (anna, Guide tab): choose the scenario **Reject and rework**. Its checklist is
   empty for now.
1. **Show** (anna): Runs → start `retail_sales`. Point at the "simulated model" chip. Then
   open the run in **Live story** and press **P**: this is the screen the audience follows.
   The guide says the gate is waiting and that anna, who started the run, cannot approve it
   (separation of duties). *Optional*: open the gate as anna in the Control Room: Approve,
   Reject and Edit are off and the page says why, before anyone clicks. The engine would refuse
   an attempt anyway, and record it.
2. **Show** (vera): Approvals → `gate_profile`. The data-quality report, who produced it, and
   two SHA-256 values: recorded by the engine, computed by the page. Approve.
   **Say**: "the approval is bound to these exact bytes; if they change, the engine refuses it."
3. **Show** (vera): `gate_rules`. Find R5. Reject with a note that says the negative rows
   **are refunds**: *"R5 is wrong: the negative rows are refunds, keep them and flag them."*
   **Expect**: revised rules (R5 becomes `flag_refunds`). Approve.
   *If it fails* (the station fails): the simulated agent revises only when the note contains
   "are refunds"; start a new run.
4. **Show** (vera): `gate_publish`: the inspector's verdict labelled **AI-generated, advisory**,
   and "After approval, these steps act on the world". Approve. **Expect**: `completed`.
5. **Show** the rubberstamp story in a terminal:

   ```powershell
   magister demo data --persona rubberstamp --out demo\rubberstamp
   ```

   *Tested.* **Expect**: `final status    failed (expected for 'rubberstamp': failed)`,
   `published       no`. **Say**: "every gate was approved without reading. `reconcile`, a
   deterministic check against the pack's known export schemas, found the dropped refunds and
   `catalogue` refused to publish. Defence in depth that does not depend on people, within
   what those schemas can check."
6. **Show** the audit check:

   ```powershell
   magister audit verify --db demo\careful\audit.db --require-sealed
   magister audit verify --db demo-data\magister.db --key-file demo-data\identities\audit.key
   ```

   *Tested.* **Expect**: `OK    retail-careful-seed7  42 records ...` and one `OK` line per
   Control Room run (`model simulated, people real`). **Say**: "anyone with the key can
   recompute the chain; changing or deleting a record breaks it."
7. **Show** it breaking (scenario *Tampered audit detected*), on a **copy**: the Control Room's
   database is never touched.

   ```powershell
   python deploy\magister_tamper_demo.py demo\careful\audit.db demo\tampered.db
   magister audit verify --db demo\tampered.db
   ```

   *Tested.* **Expect**: `Tampered copy: run retail-careful-seed7, record 9: approval at
   gate_profile changed to a rejection`, then `FAIL  retail-careful-seed7  record 9
   (gate.decided) was altered` and exit code 2. **Say**: "someone rewrote history: an
   approval became a rejection. The fingerprints no longer match, and verification says
   which record."

### 3. Use case 1 with a real model (5 minutes)

Pick **one** of the two variants; the command line is faster and does not depend on the
server.

**Command line** (*budget stop tested with an unreachable local provider; the real call not
run*):

The key variable must be set even for this step: the provider is built, and refuses a missing
key, before the budget check runs. No call is made, so a placeholder is enough (without it the
command stops with `error: provider groq: environment variable GROQ_API_KEY is not set`, exit 2).

```powershell
$env:GROQ_API_KEY = "placeholder-not-a-real-key"   # only for this stop; use the real key for the run below
magister demo data --live --provider groq --budget-usd 0.01 --allow-low-budget --ledger demo\spend.db --out demo\live-stop
```

**Expect** (no prices configured, so each call's worst case is its cap, at least 0.05 USD, more than
the whole budget, and the engine stops before the first call):

```
09:00:05  ANDON    pulled automatically: budget_exceeded (spent $0.0000 of $0.0100)
09:00:06  RUN      halted: budget_exceeded
          marco.manager: budget stop on a live run ... the simulated manager does not grant more.
  model cost      $0.0000 over 0 calls
```

**Say**: "the engine checks the worst case of the next call before sending it. Nothing was
sent, nothing was spent, and the stop is in the audit trail." Then the real run:

```powershell
magister demo data --live --provider groq --budget-usd 1.75 --ledger demo\spend.db --out demo\live
magister models --ledger demo\spend.db list
magister audit verify --db demo\live\audit.db
```

**Expect** (*not run*): a timeline whose model-call lines name the provider and model, with
their cost; a final status that may differ from the simulated story ("Real models do not
follow the planted story, so the outcome is not compared"); `models list` showing `spent $...`
for the provider; `OK ... model live, people simulated`. **Say**: "the provider ledger survives
across runs and processes; its cap holds for every run that uses this provider with the same
ledger file. The provider's own spend limit is the only cap that holds everywhere."

**Control Room** (*not run with a real provider*): anna starts `retail_sales_live`; the page
shows provider, model and budget and asks for a second click. With the 0.25 USD budget and
calls charged at their cap, the budget Andon may stop the run part-way: that is the manager's
moment. The guide says *"The budget stop fired"* and ticks the optional step of the scenario
*Andon and budget stop*; with simulated lines, show that scenario with marco pulling and
releasing the Andon by hand. Sign in as marco, open Andon, release the run with a reason and a small extra budget.
vera cannot start it (the engine refuses validators: HTTP 403, recorded as
`run.start_denied`). Decide at the gates as in segment 2. Spend: `magister models --ledger demo-data\magister.db list`.

**If it fails**: HTTP 401/403 means a wrong key or no access to the model; 429 means a rate
limit; a slow provider makes the page slow (`timeout_s` bounds it). Go back to the simulated
line: the story is the same.

### 4. FinOps: what the work cost, and what was thrown away (3 minutes)

`magister costs` reads the audit trail, verifies every run first, and reports cost against what
the line delivered ([FinOps](finops.md)). Add one more simulated run in which the validator sends
work back, then compare:

```powershell
magister demo data --persona hasty --out demo\hasty
magister costs report --db demo\careful\audit.db --db demo\hasty\audit.db --by station
magister costs report --db demo\careful\audit.db --db demo\hasty\audit.db --by line
magister costs recommend --db demo\careful\audit.db --db demo\hasty\audit.db
magister costs report --db demo-data\magister.db --key-file demo-data\identities\audit.key --by run
```

*Tested* (report format `/2`, two fresh runs). **Expect**: `2 verified run(s)` and a row per
station; for `retail_sales_consolidation/propose_rules`, `rework_usd` `0.00311` of `spend_usd`
`0.00992` (the rejected rules and their redo). In the `--by line` report the TOTAL row reads
`delivered_outputs` `1` and `cost_per_output_usd` `0.01825`: the careful run delivered, the
hasty run delivered nothing, so all its spend counts as `no_output_usd`. `recommend` lists
`fix_process_first` (on `profile`) and `low_delivery` under "Recommendations", and
`high_rework` on `propose_rules` (`rework_share=0.3135`) under "Signals with too little
evidence", each with its evidence and thresholds. The last command reads the Control Room's
database with its key; a run still waiting at a gate is listed as `OPEN` (numbers so far).

**Say**: "the cost of a line is not its model bill, it is what you paid per result that left
the line, and what you paid for work that was thrown away. Every number comes from a verified
chain; an altered chain contributes nothing and makes the command exit 2. Simulated runs show
the method, not prices. The recommendations are advice with their evidence: a person decides,
Magister applies nothing."

### 5. Use case 2: ticket to pull request (5 minutes, Codespace)

**The story**: ticket `SHOP-142` asks for a change to a small pricing module.

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
```

```bash
env -i PATH="$PATH" HOME="$HOME" OTEL_SERVICE_NAME=magister-cli OTEL_TRACES_EXPORTER=otlp \
  OTEL_METRICS_EXPORTER=otlp OTEL_LOGS_EXPORTER=none OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf \
  OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 \
  opentelemetry-instrument magister demo sdlc --persona careful --workdir /tmp/sdlc-careful
```

(`env -i` starts it with an empty environment: no Codespaces secret can reach the checks.)

*CI.* **Expect**:

```
· giulia approves at gate_spec
· giulia rejects at gate_code: The patch removes rounding to the cent; keep the quantize.
· giulia approves at gate_code
· giulia approves at gate_release
run run-...: completed, cost $0.006120
PR opened: /tmp/sdlc-careful/bitbucket_outbox
  SHOP-142: Orders of exactly 100.00 EUR get no discount  (magister/shop-142 -> main)
audit chain verified
```

**Say**: "the validator rejected the first patch because it dropped rounding to the cent. The
checks ran in a separate process and the engine compared the results, so a patch cannot pass
by exiting early or faking equality. At `gate_release` the validator approved the exact PR
payload and its hash; `open_pr` rebuilt it and would refuse any difference." Show
`/tmp/sdlc-careful/bitbucket_outbox/SHOP-142.pr.json` (a stand-in for Bitbucket).

Then the rubberstamp persona (same command, `--persona rubberstamp --workdir /tmp/sdlc-rs`).
**Expect**: `failed`, `No PR opened.`, `station open_pr refused: refused: acceptance checks
failed; no PR is opened`, exit code 1, and the demo's own lines "What stopped it" and "What
would not". Read the last two aloud: they are the honest limit of this line.

**Show** the trace: Jaeger (port 16686) → service `magister-cli` → the latest trace:
`magister.run.advance`, one `magister.station <id>` span per station, `magister.llm.call` with
model and token counts. **Say**: "no prompt, answer, token or key goes into telemetry; the
audit chain is the record."

> **Slot: SDLC with a real model.** By default the SDLC pack refuses real models,
> because its check runs model-written code as your user ([ADR 0011](adr/0011-sdlc-pack-change-request-to-pr.md)).
> [ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md) (Accepted 2026-12-17, merged in
> PR #19) adds an opt-in for Linux.
>
> **Say it plainly: this is a minimal isolation boundary.** The checks run as a separate,
> unprivileged OS user (`magister-check`) with a firewall rule that drops its network. It is
> **not a container, a namespace or a VM**. It keeps the checked code away from your keys,
> your private files and the network. It does **not** stop the code from reading files any
> user may read (so a patch can still read the check file in the checkout and hard-code the
> cases), from writing in `/tmp`, seeing the process list or reaching abstract Unix sockets,
> or from exploiting a kernel bug. Show the list under "What this guarantees, and what it does
> not" in [ADR 0014](adr/0014-sdlc-check-isolation-separate-user.md#what-this-guarantees-and-what-it-does-not) and in
> [the SDLC pack README](../packs/sdlc/README.md#run-it-with-a-real-model-linux-opt-in).
>
> ```bash
> sudo bash packs/sdlc/scripts/setup-check-user.sh "$(id -un)"   # the devcontainer runs it at start
> magister demo sdlc --persona careful --check-user magister-check
> magister demo sdlc --persona rubberstamp --check-user magister-check   # still exit 1, no PR
> chmod 600 magister.models.yaml
> magister demo sdlc --live --provider anthropic --check-user magister-check   # budget 0.05 USD
> ```
>
> **Expect**: before any key is loaded, the demo proves the boundary. A probe started like a
> check must fail to read the engine's environment, a private file and the models file, to
> write into the engine's folders and to open any socket. If any of those succeeds, the demo
> says why and exits 2 with no model call. The run proves the boundary again at its first
> station, before every check, and **again right before `open_pr` writes the pull request**.
> A failure there refuses the PR. Each proof is stored as an `isolation` artifact, and
> `gate_release` shows a summary.
>
> **Without the firewall rule the live run is always refused: there is no override.** The rule
> needs the `NET_ADMIN` capability, which the devcontainer requests. Whether Codespaces honours
> it has **not been tested**. If it does not, the proof fails on the network probes, the
> refusal is recorded as `station.failed`, and this segment falls back to the simulated SDLC
> run above. The rule does not survive a restart: run the setup again.

**If it fails**: on Windows and macOS the SDLC demo stops with `check runs need a Linux host`: use the
Codespace. A second run in the same `--workdir` is refused on purpose ("a PR for SHOP-142 is
already in the outbox"; the demo also prints the earlier PR's path): use a new folder.

### 6. A third line, the range of use cases, and the limits (3 minutes)

**Show** the spec line ([spec pack README](../packs/spec/README.md)): a change request becomes a
spec with numbered requirements and Given/When/Then criteria; a deterministic check refuses to
publish an incomplete one. No model-written code is executed, so it runs on a real model on
Windows today.

```powershell
magister demo spec --workdir demo\spec
magister demo spec --persona rubberstamp --workdir demo\spec-rs
magister demo spec --live --provider groq --workdir demo\spec-live   # not run; budget = worst case, 0.90 USD here
```

*First two tested.* **Expect**: `final status   completed`, the spec published to
`demo\spec\outbox\SHOP-311.spec.md`, `model cost     $0.0177 over 4 calls`. The rubberstamp
run exits 1 and prints its own "What stopped it" (the deterministic checks in `publish`) and
"What would not" (a complete but wrong spec). The live run uses the same models config as
segment 3; it was not run here (no key).

**Show** the same lesson in the Control Room (scenario *The validator rubber-stamps*): start
`change_request_spec` as marco, then approve every gate as vera with the note "ok". At
`gate_spec` the page warns before the click: *"the `consistency` report shows N problem(s)… if
you approve, `publish` will refuse"*. Approve anyway: the run ends with *"Not published: the
`consistency` check found 4 unanswered questions, 1 requirement without a criterion and 2 TODOs
left in the text. Approving without fixing them does not get past the deterministic check."*
The engine's own text stays under "Technical detail".

**Alone?** Start the run yourself and, at each gate, press **Let vera decide (simulated)** with
*Rubber stamp*: the engine decides as vera, the record says she was simulated, and the check
still stops the run. With *Careful* she rejects at `gate_spec` with the report's problems as the
note. The Guide's *Alone at the keyboard* scenario follows along.

**Exit codes** of `magister demo data`, `pm` and `spec`: 0 published, or (simulated data and
pm runs) the persona's story ended as scripted; 1 failed or rejected, or the audit chain failed
verification; 2 the live model could not be set up; 3 the Andon stopped the run (budget,
provider cap or a person), nothing published. Simulated demos exit 0 when the persona's
scripted outcome happened; spec and sdlc treat rubber-stamp as 1. With `--live` and no
`--budget-usd`, the budget is the line's worst case, printed at start (`worst case for this
line: $X`). For pm that is $1.80 with the unpriced config above, more than its 1.00 cap: pm
live needs a cap of at least 1.80 USD, or a priced config; otherwise the cap stops it (exit 3)
by design.


**Show** [Use cases](use-cases.md): the line shape of each, what is real today, what is being
built in this beta, what is planned. The PM pack (weekly status grounded in a Jira-like
export) is on `main`: `magister demo pm`. So are two more, for a longer slot:

> **SDD pack** (Codespace or Linux): `magister demo sdd --persona careful`, then
> `--persona rubberstamp` (publish refuses). **HR pack** (propose-only, synthetic candidates,
> any OS): `magister demo hr`, or `magister demo hr --lang it` for the Italian story. **DD pack**
> (three agents in parallel, any OS): `magister demo dd` prints the three reviewers as
> overlapping lanes; `magister demo dd --chaos` stops all three at the budget Andon mid-step.
> In the Control Room (`vendor_due_diligence`), the technical review's citation check fails
> at `gate_reviews`: send the reviews back (the suggested note, or a simulated careful person)
> and all three run again. To *see* three cards lit at once, pace the simulator: set
> `demo_pace_ms: 2000` in the server config of `magister serve --demo`, or
> `MAGISTER_DEMO_PACE_MS=2000` for the container demo, and open the Reparto in a second tab
> before you start the run. Each simulated call then really waits 2 seconds; the audit records
> do not change. It is off by default and has no effect outside demo mode.

**Say** (from [Guarantees](guarantees.md)):

- Gates, hash-bound decisions, budgets, the audit chain and the deterministic checks are
  enforced by code. A careless person can still approve something no check can see.
- The SDLC check is not a sandbox; only the person at `gate_code` stops a malicious patch.
- The Control Room keeps run state in memory: a restart loses runs in progress (their audit
  chains stay). Static tokens; no SSO; no TLS of its own.
- The live adapters were tested against a fake server; each provider is unverified until
  `magister models check` passes with your key.
- Beta. The [AI Act page](ai-act.md) maps features to obligations; it is not legal advice,
  and these use cases have not been assessed under the Act.

## If something fails

| Problem | Recovery |
|---|---|
| No network at the venue | Everything simulated runs offline once installed. The real-model and Codespace segments need the network: skip to the simulated story and show the rehearsal's `report.html` files (self-contained, open offline). |
| `Activate.ps1` cannot be loaded | `Set-ExecutionPolicy -Scope Process RemoteSigned`, then activate again. |
| `--demo` refused | Demo mode runs only on loopback: drop `--host` and `--allow-remote`, and remove `public_origin` from the config. `no token in the demo tokens file matches` means the tokens file is not the one the config was written from: run `python deploy\magister_demo.py config` again, or leave out `--demo-tokens`. |
| Port 8000 busy | `magister serve` stops with `port 8000 is in use ...`: use `magister serve ... --port 8001`, and open `http://127.0.0.1:8001`. |
| `400 unexpected Host header`, or approve buttons disabled | Open the page as `http://127.0.0.1:PORT` or `http://localhost:PORT`: the server accepts only loopback names, and the page needs a secure context to hash. |
| Token refused | Print them again: `python deploy\magister_demo.py tokens` (same `MAGISTER_DEMO_DATA`). If you hash your own token in Windows PowerShell 5.1, do not pipe it into `magister serve --hash-token`: PowerShell adds a byte-order mark and the digest is wrong. Run `magister serve --hash-token` on its own (it prints a new token and its digest). |
| `--out` refused | It must be new, empty or an earlier demo folder: pick a new name. |
| Real model fails or is slow | Use the simulated line; the story is the same. |
| Codespace not ready | Run use case 2 from a Linux machine, or WSL, after the same `pip install`. Or show the CI log of the `demo-stack` job, which runs both SDLC personas on every pull request. |
| Jaeger shows nothing | Wait 10 seconds (batching), refresh, pick the service again. The demo works without it. |
| Start from scratch (Windows) | Stop the server and delete `demo-data\` and `demo\`: tokens, audit key, audit database and ledger go with them. |

## Optional: the Docker stack

> **A demo image, not a production image.** `deploy/Dockerfile` and `deploy/compose.yaml`
> exist to run this demo on a laptop or in CI: demo identities generated at first start, a
> port forwarder, no TLS, no image signing or SBOM, no release process. Do not use them to
> serve real users.

For people who have Docker (it is not needed for this demo): `deploy/compose.yaml` runs the
Control Room, an OpenTelemetry Collector and Jaeger with one command, with the command-line
demos in the same image. CI builds it and runs both use cases in it on every pull request.

```bash
docker compose -f deploy/compose.yaml up --build -d
docker compose -f deploy/compose.yaml exec controlroom magister-demo tokens
docker compose -f deploy/compose.yaml run --rm cli demo sdlc --workdir /data/demos/sdlc-1
```

Every port is published on `127.0.0.1` only. The server binds `127.0.0.1` inside its container
(it refuses any other address without a TLS proxy), and a `socat` forwarder in the same network
namespace carries the published port to it; the server's `Host` check still applies. Tokens and
the audit key are created in the named volume at the first start; optional settings are in
`deploy/.env.example` (copy to the git-ignored `deploy/.env`). Live models stay off unless
`MAGISTER_DEMO_LIVE_PROVIDER` is set, and the key comes only from your shell. The `cli` service
receives no model key. Jaeger was chosen over Grafana LGTM because it is one small image that
starts in seconds and the demo only needs to open a trace; metrics are exposed by the collector
in Prometheus text format on port 8889.
