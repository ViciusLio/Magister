# Demo runbook

[Italiano](demo.it.md)

A 20 to 25 minute live demo of Magister's two use cases, run from one Docker Compose stack:

1. **Data Factory**: synthetic retail sales exports become a published dataset, with people
   deciding at three gates in the Control Room (data pack, `retail_sales`).
2. **Change request to pull request**: a ticket becomes a PR, with a person approving the
   spec, the code and the release (SDLC pack, `magister demo sdlc`).

Everything runs offline on simulated models by default: no API keys, no cost. A real model is
an option for use case 1 only.

## The stack

`deploy/compose.yaml` starts four containers, all published on `127.0.0.1` only:

| Service | What it is | Address |
|---|---|---|
| `controlroom` | `magister serve` with the data pack's lines; audit database, spend ledger, tokens and audit key in the named volume `magister-data` | <http://127.0.0.1:8000> |
| `controlroom-port` | `socat` in the Control Room's network namespace: forwards the published port to the server (see below) | |
| `otel-collector` | OpenTelemetry Collector (contrib 0.167.0): receives OTLP, sends traces to Jaeger, exposes metrics | <http://127.0.0.1:8889/metrics> |
| `jaeger` | Jaeger 2.23.0 all-in-one, traces in memory | <http://127.0.0.1:16686> |

A fifth service, `cli`, runs only on demand (`docker compose run --rm cli ...`): the same image
with the `magister` command, for the command-line demos and audit checks.

**Why Jaeger rather than Grafana LGTM.** The demo needs one thing from a viewer: open a run's
trace and show the stations and model calls in it. Jaeger does that with one small image that
starts in seconds and needs no login or dashboard provisioning; the Grafana LGTM all-in-one is
several times larger to pull (a risk on conference Wi-Fi) and runs five processes for metrics
and logs the demo only glances at. Metrics are still there: the collector exposes them in
Prometheus text format on port 8889. Swapping Jaeger for LGTM later means changing one exporter
in `deploy/otel-collector.yaml`.

**How the port is published without weakening the bind check.** `magister serve` refuses to
bind anything but a loopback address unless a TLS proxy is configured (`--allow-remote` with an
`https://` public origin). The stack keeps that rule: the server binds `127.0.0.1:8000` inside
its container and `controlroom-port` forwards the container's port 8080 to it; Docker publishes
8080 on the host's `127.0.0.1` only. So the page is reachable from your machine and not from
the network. The server still answers `400` to any `Host` that is not a loopback name, so open
it as `http://127.0.0.1:8000` or `http://localhost:8000` (both are also secure contexts, which
the page needs to hash what you approve). Other containers of the stack can reach port 8080;
they get the same `Host` check. This forwarder is a demo arrangement: for anything shared, put
a TLS proxy in front as [the Control Room page](control-room.md#on-a-phone) says.

**Identities.** At the first start the Control Room creates four demo people, each with a
random token: `anna` (architect), `vera` and `hugo` (validators), `marco` (manager). Tokens and
the audit chain's HMAC key live in the volume (mode 600); the server config holds only SHA-256
digests. To fix your own tokens, copy `deploy/.env.example` to `deploy/.env` (git-ignored) and
fill in `MAGISTER_DEMO_TOKEN_*`. The image itself contains no secret.

**Live models stay off** unless you opt in (ADR 0010): without `MAGISTER_DEMO_LIVE_PROVIDER`
the server config has no `live_lines` and the server hosts only simulated lines. The SDLC pack
refuses live models in any case. The `cli` service never receives a model key: the SDLC checks
run approved code that could read its environment.

## Before the audience arrives (10 minutes, needs the network)

Docker Desktop (Windows, macOS) or Docker Engine with the Compose plugin (Linux). From the
repository root:

```bash
docker compose -f deploy/compose.yaml build             # about 2 minutes the first time
docker compose -f deploy/compose.yaml pull otel-collector jaeger
docker compose -f deploy/compose.yaml up -d
docker compose -f deploy/compose.yaml ps                # controlroom: healthy
docker compose -f deploy/compose.yaml exec controlroom magister-demo tokens
```

To save typing, set `COMPOSE_FILE=deploy/compose.yaml` (PowerShell:
`$env:COMPOSE_FILE = "deploy/compose.yaml"`); the commands below assume it.

Then:

- Open <http://127.0.0.1:8000> and sign in as **anna** (architect).
- Open <http://localhost:8000> in **another browser or a private window** and sign in as
  **vera** (validator). `127.0.0.1` and `localhost` are different origins, so the two sessions
  do not share a cookie.
- Open <http://127.0.0.1:16686> (Jaeger).
- Do a dry run of both command-line demos (below), so the image and folders are warm.
- Optional, live model: see [Use case 1 with a real model](#optional-a-real-model).

## The script

### 0. Opening (2 minutes)

> "Magister runs lines of AI agents the way a factory runs a production line. Agents do the
> work; people hold the cord. Three human roles: the architect defines the line, the validator
> decides at gates, the manager watches cost and can stop everything. Every step is written to
> a hash-chained audit trail. I will show two lines: a data pipeline and a code change."

Show the four containers (`docker compose ps`) and the Lines screen as anna: the stations of
`retail_sales`, with its three gates highlighted.

### 1. Use case 1: the Data Factory (11 minutes)

**The story.** Three branches send daily sales exports with the usual defects (encodings,
date formats, decimal commas, duplicates). Refunds are negative amounts, and they are
legitimate. The agent's first cleaning rules hide a mistake: rule R5 drops every negative row,
which overstates revenue.

**1a. A careful validator (6 minutes).**

1. As anna, on Runs, start a `retail_sales` run. Point at the "simulated model" chip.
2. As vera, open Approvals. At `gate_profile`, show the data-quality report, who produced it,
   and the two SHA-256 values: the one the engine recorded and the one the page computed
   itself. Approve.
3. At `gate_rules`, read the rules aloud and find R5. Reject with a note that says the
   negative rows **are refunds**, for example: *"R5 is wrong: the negative rows are refunds,
   keep them and flag them."* (The simulated agent only revises if the note says so.)
4. The agent proposes revised rules (R5 becomes `flag_refunds`). Approve them.
5. At `gate_publish`, show the inspector's verdict, labelled **AI-generated, advisory**, and the
   list "After approval, these steps act on the world". Approve: the dataset is published.
6. As anna, open the run: cost per station, the timeline from the audit chain, and the audit
   verification the server recomputed. Say: *"the decision is bound to the exact bytes vera
   saw: if the content had changed, the engine would have refused it."*

**1b. A rubberstamp validator, and the check that does not depend on people (3 minutes).**

Start a second `retail_sales` run as anna and, as vera, approve every gate without reading,
R5 included. `reconcile` re-reads the raw exports with the pack's own known schemas, finds the
dropped refunds, and `catalogue` refuses to publish: the run ends `failed`, nothing is
published. The same story in one command, for comparison:

```bash
docker compose run --rm cli demo data --persona careful --out /data/demos/careful
docker compose run --rm cli demo data --persona rubberstamp --out /data/demos/rubberstamp
```

The first ends `completed`; the second `failed` at `catalogue`. Both exit 0: the data demo's
exit code says whether the run ended the way the persona's story expects (see the pack README).

**1c. The audit trail (1 minute).**

```bash
docker compose run --rm cli audit verify --db /data/demos/careful/audit.db --require-sealed
docker compose run --rm cli audit verify --db /data/magister.db --key-file /data/identities/audit.key
```

The first checks the command-line run's chain; the second checks every run of the Control Room
with its HMAC key. Say: *"anyone holding the key can recompute the chain; a changed or deleted
record breaks it."*

**1d. A trace (1 minute).** In Jaeger, pick the service `magister-control-room` (or
`magister-cli` for the command-line runs) and open a trace: `magister.run.advance`, one
`magister.station <id>` span per station, `magister.llm.call` spans with model and token
counts. Say: *"no prompt, answer, token or key ever goes into telemetry. Telemetry is for
monitoring; the audit chain is the record."* Metrics: <http://127.0.0.1:8889/metrics>, lines
starting with `magister_`.

#### Optional: a real model

Only if you prepared it, and only with your own key. Before `up`:

```bash
export GROQ_API_KEY=...                      # PowerShell: $env:GROQ_API_KEY = "..."
MAGISTER_DEMO_LIVE_PROVIDER=groq docker compose up -d   # or set it in deploy/.env
```

The Control Room then also hosts `retail_sales_live`, startable only by a manager or an
architect, after a second click that shows provider, model and budget. It refuses to start at
all if the key is missing. No prices are configured, so every call is charged its cap: the
budget Andon works, and the cost shown is an upper bound, not the invoice. A real model need
not repeat the planted R5 mistake. Set a spend limit in the provider's console too.

### 2. Use case 2: change request to pull request (7 minutes)

**The story.** Ticket `SHOP-142` asks for a change to a small pricing module. The line:

```
ticket ─ spec ─ [gate_spec] ─ patch ─ [gate_code] ─ sandbox_test ─ review ─ change_summary ─ [gate_release] ─ open_pr
```

**2a. Careful (4 minutes).**

```bash
docker compose run --rm cli demo sdlc --persona careful --workdir /data/demos/sdlc-careful
```

Walk the printed log: the spec is approved at `gate_spec`; at `gate_code` the validator rejects
the first patch because it removes rounding to the cent; the agent's second patch passes
`gate_code`; the checks run in a separate process and the engine compares the results; the
AI review is advisory; at `gate_release` the validator approves the exact PR payload and its
hash; `open_pr` rebuilds it and writes `bitbucket_outbox/SHOP-142.pr.json` (a stand-in for
Bitbucket). Run the same command again: the second PR for the same ticket is refused instead
of overwriting the first.

**2b. Rubberstamp (2 minutes).**

```bash
docker compose run --rm cli demo sdlc --persona rubberstamp --workdir /data/demos/sdlc-rubberstamp
```

The validator approves every gate, including the patch that drops rounding. The checks fail,
and `open_pr` refuses a failed check whatever the gates said: no PR, exit code 1. Read the
lines the demo prints under "What stopped it" and "What would not".

**2c. Why in a container (1 minute).** The checks run the approved code as the current user.
They need a POSIX system, which the container provides on any host, and the container keeps
them away from your files and keys (the `cli` service has none). It is still not a sandbox
(ADR 0011), which is why the SDLC pack refuses live models.

### 3. Limits: what to say (3 minutes)

Use [Guarantees](guarantees.md) as the script; say these out loud:

- Gates, hash-bound decisions, the audit chain and the deterministic checks are **enforced by
  code**. A careless person can still approve a wrong thing a check cannot see
  ([A human can still be careless](guarantees.md#a-human-can-still-be-careless)).
- The SDLC check is **not a sandbox**: a malicious patch can cheat from outside the process,
  and only the person at `gate_code` stops that.
- The Control Room keeps run state in memory: restarting the server loses runs in progress
  (their audit chains stay and verify). Tokens are static; no SSO, no TLS of its own.
- The live adapters were tested against a fake server; every provider is unverified until
  `magister models check` passes with your key.
- Pre-alpha (0.0.x). The [EU AI Act page](ai-act.md) maps features to obligations; it is not
  legal advice or a certification, and these use cases have not been assessed under the Act.

### 4. Questions (remaining time)

## If something fails

| Problem | Fallback |
|---|---|
| Docker not installed or not starting | Run from a Python virtual environment (below). Use case 2 needs Linux, macOS or WSL. |
| No network at the venue | Build and pull before (see above). To move the images to another machine: `docker save magister-demo:local otel/opentelemetry-collector-contrib:0.167.0 jaegertracing/jaeger:2.23.0 -o magister-demo.tar`, then `docker load -i magister-demo.tar`. |
| Port 8000, 16686, 8889 or 4318 busy | Set `MAGISTER_PORT`, `JAEGER_PORT`, `METRICS_PORT`, `OTLP_HTTP_PORT` in `deploy/.env`. |
| `400 unexpected Host header` | Open the page as `http://127.0.0.1:PORT` or `http://localhost:PORT`, not by the machine's name or IP. |
| Approve buttons disabled | The page is not in a secure context: same fix as above. |
| Lost the tokens | `docker compose exec controlroom magister-demo tokens`. |
| Jaeger shows nothing | Wait 5 to 10 seconds (batching), refresh, pick the service again. Traces are in memory: restarting `jaeger` clears them. The demo works without it. |
| The live model fails or is slow | Use the simulated `retail_sales` line: the story is the same. |
| Start from scratch | `docker compose down -v` deletes the volume: audit database, ledger, tokens and key. |

**Without Docker** (Python 3.10 or later):

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[server]" -e packs/data -e packs/sdlc
magister demo data --persona careful
magister demo data --persona rubberstamp
magister demo sdlc --persona careful                   # Linux, macOS or WSL only
```

and the Control Room as in [Control Room, Run it](control-room.md#run-it). Traces then need an
SDK of your own ([Observability](observability.md)); with the stack's collector running, any
process on the host can send OTLP/HTTP to `http://127.0.0.1:4318`.

If nothing runs at all, show a `report.html` produced during the rehearsal
(`docker compose cp controlroom:/data/demos/careful/report.html .`): it is self-contained and
opens offline.
