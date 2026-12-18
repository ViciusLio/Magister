# Real models

By default every Magister line runs on the deterministic simulator: no keys, no cost. This page
shows how to run a line against a real model with **your own API key**, how cost and budgets
work, and what is deliberately not supported. Line budgets in Italian:
[models.it.md](models.it.md). Design and trade-offs: [ADR 0007](adr/0007-live-llm-adapters.md).

> Status: the adapters were built against a local fake HTTP server. Anthropic was first called
> for real on 2026-12-18, and the data demo completes end to end with it
> ([first real-provider test](real-provider-test.md)); every other
> provider is still unverified. Use `magister models check` to verify a provider with your key.

## In five minutes

```bash
pip install -e '.[live]' -e packs/data           # httpx, only needed for real calls
cp magister.models.example.yaml magister.models.yaml   # git-ignored
# uncomment one provider, e.g. groq, then:
export GROQ_API_KEY=...                            # your key, from the provider's console
magister models list                               # key present? (never prints the key)
magister models check --provider groq              # one tiny real call: ok/fail, latency, cost
magister demo data --live --provider groq          # the data line, same personas, real model
```

The config path is `--models PATH`, else `$MAGISTER_MODELS`, else `./magister.models.yaml`.

## Providers

One OpenAI-compatible adapter covers most providers; Anthropic has a native adapter. Each preset
was checked against the provider's documentation on 2026-12-04 (the URL is in
`src/magister/live/presets.py`), **never against the real endpoint**: every row below is
unverified until you run `magister models check --provider NAME` with your own key. Model
catalogues change quickly: override `model` in your config if a default disappears.

All presets: **unverified until `magister models check` passes for you.**

| Preset | Kind | Base URL | Key env var | Default model | Free option |
|---|---|---|---|---|---|
| `openai` | openai | `https://api.openai.com/v1` | `OPENAI_API_KEY` | `gpt-6-luna` | no |
| `anthropic` | anthropic | `https://api.anthropic.com` | `ANTHROPIC_API_KEY` | `claude-haiku-5-5` | no |
| `gemini` | openai | `https://generativelanguage.googleapis.com/v1beta/openai` | `GEMINI_API_KEY` | `gemini-3.8-flash` | free tier (AI Studio key) |
| `groq` | openai | `https://api.groq.com/openai/v1` | `GROQ_API_KEY` | `openai/gpt-oss-120b` | free tier |
| `openrouter` | openai | `https://openrouter.ai/api/v1` | `OPENROUTER_API_KEY` | `openrouter/free` | `:free` models, `openrouter/free` router |
| `mistral` | openai | `https://api.mistral.ai/v1` | `MISTRAL_API_KEY` | `mistral-small-latest` | check Mistral's plans |
| `cloudflare` | openai | `https://api.cloudflare.com/client/v4/accounts/${CLOUDFLARE_ACCOUNT_ID}/ai/v1` | `CLOUDFLARE_API_KEY` | `@cf/meta/llama-3.1-8b-instruct` | daily free allocation |
| `nvidia` | openai | `https://integrate.api.nvidia.com/v1` | `NVIDIA_API_KEY` | `meta/llama-3.1-8b-instruct` | developer credits |
| `cohere` | openai | `https://api.cohere.ai/compatibility/v1` | `CO_API_KEY` | `command-a-plus-05-2026` | trial key |
| `sambanova` | openai | `https://api.sambanova.ai/v1` | `SAMBANOVA_API_KEY` | `MiniMax-M3.1-Flash` | check SambaNova's plans |
| `ollama` | openai | `http://localhost:11434/v1` | none | `gpt-oss:20b` | local |
| `lmstudio` | openai | `http://localhost:1234/v1` | none | none: set `model` | local |

Where the official page did not name the env var (Mistral, NVIDIA, SambaNova), the preset uses
the common convention; set `api_key_env` to whatever you prefer. Any other OpenAI-compatible
server works with `kind: openai` and a `base_url` (HTTPS, or HTTP to a loopback host).

### Getting a free key

- **Groq**: create a key in the GroqCloud console; the free tier is rate-limited.
- **Gemini**: create a key in Google AI Studio. Read the free tier's terms on how your data
  may be used before sending anything real.
- **OpenRouter**: create a key, then use `openrouter/free` or a model with the `:free` suffix.
- **Cloudflare Workers AI**: an API token with Workers AI permission plus your account id.
- **NVIDIA**: sign in on build.nvidia.com and generate an API key (developer credits).
- **Cohere**: a trial key from the dashboard.
- **Ollama / LM Studio**: nothing: install, load a model, run locally.

Free tiers change: check each provider's own page before relying on one.

**To verify (not verified against the endpoint):** on 2026-12-17 the `groq` default became
`openai/gpt-oss-120b`, listed by Groq as a production model at 0.33 / 0.71 USD per 1M tokens
(input / output) on 2026-12-17. Groq shut down
`llama-3.3-70b-versatile` (and `llama-3.1-8b-instant`) on 2026-08-16 for free and developer
tiers and names `openai/gpt-oss-120b` as the replacement
([deprecations](https://console.groq.com/docs/deprecations)). A config that still sets the old
`model` gets an error from Groq: change it.

## The config file

```yaml
version: 1
providers:
  groq:                         # a preset name: base_url, key env and model come from it
    budget_usd: 2.00            # cap for this provider in one process (see Cost and budgets)
    prices:                     # USD per 1M tokens; free tier = 0
      openai/gpt-oss-120b: {input: 0, output: 0}
  anthropic:
    model: claude-sonnet-5-5
    max_tokens: 1024
    prices:
      claude-sonnet-5-5: {input: 2.00, output: 10.00}
```

`magister.models.example.yaml` lists every provider and field. The fields:

| Field | Default | Meaning |
|---|---|---|
| `preset` | the entry's name | which preset to start from |
| `kind`, `base_url` | from the preset | needed for a provider that is not a preset |
| `api_key_env` | from the preset | env var holding the key |
| `api_key` | none | inline key: allowed only if the file is `chmod 600` |
| `model` | preset default | the model id |
| `max_tokens` | 1024 | output cap per call; also the worst case the budget check assumes |
| `max_tokens_field` | preset | `max_tokens` or `max_completion_tokens` (OpenAI) |
| `temperature` | provider default | 0 to 2 |
| `timeout_s` | 60 | limit for one whole attempt (connect, headers and body together) |
| `deadline_s` | 180 | limit for the whole call, retries and their waits included |
| `max_retries`, `max_retry_wait_s` | 2, 30 | retries on 429/5xx and the longest `Retry-After` honoured |
| `max_response_bytes` | 2 000 000 | larger responses are refused |
| `prices` | none | per model, USD per 1M input/output tokens |
| `assume_price` | none | price used for a model with no `prices` entry |
| `max_call_cost_usd` | 0.05 | charged per call, per started 1024 tokens of `max_tokens`, when there is no price at all |
| `budget_usd` | none | cap for this provider (per process) |
| `requires_key` | preset (local: false) | whether a missing key is an error |
| `anthropic_version` | `2023-06-01` | the `anthropic-version` header |

### Keys

Prefer `api_key_env`. The name is looked up in the environment by default; with
`secrets: {provider: file, dir: <folder>}` it is the file of that name in a private folder
instead, as written by Kubernetes secrets, Vault Agent or a CSI driver (see
[identity and secrets](security/identity-and-secrets.md), ADR 0021). If you put an `api_key` inline, Magister refuses to read the file unless
it belongs to you, is not accessible by group or others (`chmod 600 magister.models.yaml`) and
sits in a folder others cannot write to: it fails closed instead of warning. A key must be 8 to
4096 printable ASCII characters; a pasted smart quote, zero-width space or line break makes
`magister models list` show it as `invalid` (the key itself is never shown). Keys are never printed, logged, written to the audit trail, put in exceptions, reports,
telemetry attributes or `repr`, and never sent in a URL. Error texts from providers are redacted.
Building an adapter sets the `httpx` and `httpcore` loggers to WARNING (they would log request
URLs and response headers); Magister logs one line per attempt with the provider and the outcome
only. If a provider echoes your key in an **answer**, it is replaced by `***` before the answer
is recorded or stored (the configured key of that provider, also case-changed, split or
base64-encoded); other secrets in model output are not redacted.

## Cost and budgets

- **Your prices.** Magister ships no price table: prices change and depend on your account. Put
  the prices of the models you use in `prices`, with free tiers at 0.
- **Unknown price is never free.** A model without a price is charged `assume_price` if set,
  otherwise a cap per call: `max_call_cost_usd × ceil(max_tokens / 1024)` (default 0.05 USD per
  started 1024 tokens of `max_tokens`; with `max_tokens: 4096`, 0.20 USD per call). That cap is
  charged whatever the provider reports and is also the call's worst case for the budget check.
  The `llm.call` audit record then says `cost_basis: assumed` or `cap` and `cost_known: false`.
  The Architect confirmed this rule on 2026-12-04 (ADR 0007, amendment).
- **Worst case before every attempt.** Worst case = (UTF-8 bytes of system and prompt + 64) ×
  input price + `max_tokens` × output price (input doubled for Anthropic, where a cache write
  costs up to twice the input price). One token per byte is an upper bound for real tokenizers.
  The engine stops the line (automatic Andon) *before* a call when what has been spent plus
  this worst case would exceed the run's budget, and no retry starts whose worst case would.
  A large `max_tokens` on an expensive model therefore needs a matching budget.
- **What is charged.** A clean answer: the usage the provider reports, never less. If that is
  more than the worst case, it is still charged in full and the record says
  `estimate_exceeded: true`. Missing or implausible usage (0 input tokens, or 0 output tokens
  with text) is charged at the worst case (`usage_reported: false`); counts above 10^8 are
  refused. **Every attempt that was sent and did not come back clean** (an unusable 200, 5xx,
  timeouts, dropped connections, oversized bodies) is charged its worst case, because the
  provider may have billed it; 429, other 4xx and redirects are not. Such charges are added to
  the run's cost and recorded as `llm.call_failed` and in `station.failed` (`charged_usd`).
- **Two budgets, the stricter wins.** The line's `budget_usd` (per run) and the provider's
  `budget_usd` (shared by every run using that provider, in one ledger). Each attempt reserves its
  worst case atomically before it is sent, so concurrent runs cannot overshoot the cap together.
  Hitting it pulls the Andon with reason `provider_budget_exceeded`; raise the cap and restart.
- **A cap, not an invoice guarantee.** No attempt starts unless its worst case fits, but a
  provider that reports more usage than the bound is charged as reported (and the overrun then
  blocks every later call). Magister's accounting is only as good as what the provider reports.
- **Repairs cost money.** When an agent's JSON answer is invalid, a live run asks once more;
  that call is budget-checked and audited as an extra `llm.call` with `purpose: json_repair`.
- `magister demo data --live` uses the line's worst case with your model as its run budget by
  default, printed at start. `--budget-usd` (a positive finite number) sets another; one below
  the worst case is refused (exit 2) unless you pass `--allow-low-budget`. Its simulated manager
  never grants extra budget on a live run.
- **Where the provider ledger lives.** By default in memory: a new process starts from zero.
  With `--ledger PATH` (`magister models --ledger PATH check`, `magister demo data --live --ledger
  PATH`) it is an SQLite file, and the Control Room always uses its own database (`--db`): spend
  then persists across restarts and processes sharing the file
  ([ADR 0010](adr/0010-control-room-live-lines.md), Proposed). Two tables of their own
  (`spend_ledger`, `spend_reservations`), never the audit table. Every reservation is one
  `BEGIN IMMEDIATE` transaction. **Crash-safe**: an attempt still reserved when its process died
  is charged its worst case the next time the file is opened for writing (the provider may have
  billed it). Each writing process holds an advisory lock on `<file>.owners/<id>.lock` (POSIX
  `flock`, released by the kernel when the process dies), so the reservations of a process that
  is still running are never charged twice; `magister models --ledger PATH list` only reads and
  never recovers. Without `flock` (Windows, some network filesystems) nothing is recovered
  automatically and open reservations keep counting against the cap. If the ledger cannot be
  written after an attempt was sent (database locked longer than 30 s), the call fails and is
  charged its worst case in the run (`llm.call_failed`). Amounts keep full precision. The ledger
  can over-count; it can also under-count when a recovered attempt settles later (the settle is
  ignored, so its overrun is not recorded) or when an unreliable `flock` or a removed lock file
  makes a running process look gone. It is cumulative, with no time window: raise `budget_usd`
  to allow more. Spend is kept per provider **name**: renaming a provider in the models config
  starts it from zero (a warning names every provider with recorded spend that is no longer
  configured). `magister models --ledger PATH list` shows what each provider has spent. **Also set a spend limit in the provider's console**; it is the only cap that holds
  for other software and other machines.
- **No run without a bound.** `Engine.start` refuses, before anything is recorded, a line with
  AI stations whose model adapter is not a simulator (`simulated = True`) when the adapter
  cannot bound its cost (it does not implement `BudgetAware`), whatever the budget, or when
  there is neither a run budget (`budget_usd` on the line) nor a provider cap (`budget_usd` in
  the models config). The error is `UnboundedSpendError` and says which bound is missing. A cap
  that is not a finite number of USD up to 1e9 (NaN, infinity, a boolean) counts as no cap.
- The provider name `simulated` is reserved for the simulator: the models config refuses it, and
  the engine refuses a real adapter that calls itself or answers as `simulated`, so real spend
  never looks simulated in the audit.
- **Custom adapters** must therefore implement `BudgetAware` (or be a free simulator declaring
  `simulated = True`). The call-time check stays as a second line of defence.

## Line budgets

Decision: [ADR 0024](adr/0024-live-run-budget-from-the-lines-worst-case.md) (Accepted).

A line's own `budget_usd` (in its YAML file) is the **simulator's demo budget**: a few cents,
tuned so the simulated stories (the `--chaos` cost spike, for example) stop where they should.
It is part of the line's fingerprint and of every recorded chain head, so it stays as it is.

A run with a **real model** needs a budget that covers what the line can spend, or the engine
stops a normal run before it ends (it stops before any call whose worst case does not fit in
what is left). So every live entry point computes the line's **worst case** and uses it as the
default run budget: `magister demo data|pm|spec|sdlc --live`, the Control Room's `live_lines`
when they set no `budget_usd`, and `deploy/` (leave `MAGISTER_DEMO_LIVE_BUDGET_USD` empty). It
is printed at start (`worst case for this line: $X`; the Control Room logs it). An explicit
budget below it is **refused** unless you pass `--allow-low-budget` (Control Room:
`allow_low_budget: true` on that line): the run may then stop at the Andon (exit 3).

worst case = sum over AI stations of runs x asks per run x (1 + JSON repairs) x per-call bound

- **Runs**: once, plus `max_retries` for every later gate that sends a rejection back to the
  station or to an earlier one. Each run asks once (pm: twice, the grounding re-ask), and each
  ask may need one JSON repair. A re-run after an Andon release is not counted: on a live run
  only a real manager releases the Andon, and the release grants the extra budget it needs.
- **Per-call bound**: the adapter's own bound (see *Cost and budgets*) for the largest request
  the pack can send, using the model **each station is routed to** (ADR 0023: its own model and
  `max_tokens`). A `tiers:` section that sends a station to a dearer model raises the worst
  case. Code: `magister.budget` (core) and each pack's `budget.py`.
- **Largest request**: pm and spec take your input, so they use their schema limits (200,000
  and 100,000 characters plus the system message); data always works on its generated exports
  and sdlc on its fixture repository, so they use twice the demo's largest request.

Live default per run, with the default model of three presets at their published prices
(`max_tokens: 2048`) and with a provider without prices (`max_tokens: 1024`, 0.05 USD a call).
Prices, USD per 1M tokens input / output, standard tier, read on 2026-12-17 (they change; check
before you rely on them): `claude-haiku-5-5` 0.10 / 0.50
([Anthropic](https://platform.claude.com/docs/en/about-claude/pricing)), `gpt-6-luna`
0.10 / 0.50 ([OpenAI](https://developers.openai.com/api/docs/pricing)), `gemini-3.8-flash`
1.50 / 7.50 from 2027-01-01, 0.75 / 3.75 until 2026-12-31
([Google](https://aistudio.google.com/docs/pricing)). For comparison, a larger model as the
host's model: `claude-sonnet-5-5` 2 / 10.

| Line | Calls | Largest request (bytes) | Haiku 5.5 | GPT-6 Luna | Gemini 3.8 Flash | No prices | Sonnet 5.5 | YAML (simulator) |
|---|---|---|---|---|---|---|---|---|
| data `retail_sales_consolidation` | 12 | 17,943 | $0.06 | $0.04 | $0.59 | $1.70 | $1.21 | $0.03 |
| spec `change_request_to_spec` | 18 | 101,236 | $0.38 | $0.20 | $3.01 | $0.90 | $7.66 | $0.05 |
| pm `weekly_project_status` | 36 | 202,455 | $1.50 | $0.77 | $11.49 | $1.80 | $29.90 | $0.25 |
| sdlc `change_request_to_pr` | 14 | 12,000 | $0.05 | $0.03 | $0.47 | $0.70 | $0.96 | $0.05 |

What this means:

- **A config with zero prices** (`{input: 0, output: 0}`, a free tier) gives a worst case of
  $0 and a default run budget of $0.0001. That is expected: every call is priced at zero, so
  it always fits. The provider cap and the engine's check before every call still apply.
- These are **bounds, not expected bills**: every gate retry and repair used, one token per
  byte of the largest possible request, every answer as long as `max_tokens`. A normal run
  costs much less. With prices, pm and spec bounds are large because their inputs are yours;
  pass a smaller `--budget-usd` with `--allow-low-budget` if you accept that a long run stops.
- The provider's cap (`budget_usd` in the models config) applies too, shared by every run:
  with the runbook's 1.00 USD cap, pm's 1.80 USD default is stopped by the cap (exit 3).
- `magister demo sdlc --live` keeps its own limit of 1 USD per run (it executes model-written
  code); a worst case above it is refused unless you pass `--allow-low-budget`.
- Each pack's `tests/test_<pack>_line_budget.py` checks the live default against an independent count
  under these reference configs, and that routing a station to a dearer model raises it.

## A model per station

A line can ask for a different model, and a different output limit, per AI station
([ADR 0023](adr/0023-per-station-model-selection.md), Accepted). Both fields are optional; a
line without them runs exactly as before. *[Italiano](models.it.md)*

```yaml
# in the line file
model: small              # optional default for every AI station of the line
stations:
  - id: generate_tests
    kind: agent
    handler: data.generate_tests
    model: small          # a tier of your models config ...
    max_tokens: 512       # ... and at most this many output tokens
  - id: profile
    kind: agent
    handler: data.profile
    model: anthropic/claude-sonnet-5-5   # ... or provider/model
```

```yaml
# in magister.models.yaml: what each tier means on your account
tiers:
  small: groq/openai/gpt-oss-20b     # provider/model
  large: anthropic                   # a provider alone: its configured model
```

- **Who decides.** For each agent or inspector: the station's own `model`, else the line's
  `model`, else the host's (`--provider`/`--model` of a demo, the `live_lines` entry of the
  Control Room). `max_tokens` follows the same order, then the provider's `max_tokens`. A station
  that sets only `max_tokens` keeps the host's model. Tools and gates cannot set either.
- **Budgets use the station's own model.** The worst case checked before each call is that
  station's model price (or its `assume_price`, or the per-call cap) times that station's
  `max_tokens`. Each provider's `budget_usd` cap counts every station that routes to it. A line
  without its own `budget_usd` needs a cap on every provider its stations use, or the run is
  refused before it starts.
- **Unknown names are refused before any run.** Tiers are checked when the models file loads
  (the target provider must be configured). The Control Room refuses to start when a live
  line names a tier or provider the file does not have; a demo and `Engine.start` refuse
  before the first record. A `model` that is not a tier name or `provider/model` is refused
  when the line loads.
- **A models file with no `tiers:` section** predates per-station models: the cost tiers
  `small`, `large` and `default` then run on the host's model (one warning per tier in the log),
  with the station's `max_tokens`; any other tier (`local`, `eu`, ...) is refused, since it may
  say where a model must run. Add a `tiers:` section to choose; from then on every tier a line
  names must be in it.
- **Output limits per model.** A provider entry may set `max_output_tokens: {model: N}`; a
  `max_tokens` above it for that model is refused before the run starts.
- **Restarts.** A restored run whose tiers now resolve to other models is ended, with the
  reason in its chain.
- **What is recorded.** Each `llm.call` names the provider and model that the station actually
  called, and `run.started` records the routing table resolved at start (`model_routing`:
  station → tier, max_tokens, provider, model). The line fingerprint (`line_sha256` in `run.started`) covers the fields, so choosing
  another tier makes another line; what a tier resolves to lives in your models file.
- **In simulation** the simulator records a station that names `small` as `sim-1:small` at its
  usual price, and fails a scripted answer longer than the station's `max_tokens` (in words).
- The data pack's line asks for `small` on `generate_tests` and `inspect`, and sets every AI
  station's `max_tokens`: `profile` 2048, `propose_rules` 4096, `generate_tests` 2048, `inspect`
  1024 (sized after the first real-provider test, [real-provider-test.md](real-provider-test.md)).
  These override the provider's `max_tokens`, so its data row above does not use the 2048 or 1024
  of the reference configs.
  `magister costs recommend` proposes such a change for you as a hypothesis
  ([FinOps](finops.md#recommendations)); it never applies it.
- In Python, hosts pass `ModelRegistry.router(provider, model=...)` where they passed
  `ModelRegistry.adapter(...)`: a router is an adapter (the host's default) that builds one
  adapter per station choice on first use. A real adapter that cannot route is refused when a
  station names a model.

## What a live run records

Same audit chain as a simulated run. Each `llm.call` names the provider, model and the model
version the provider reported, token counts, cost (and its basis), latency and hashes of prompt
and answer. Prompts and answers are not put in telemetry. A provider failure (HTTP error,
timeout, malformed body, oversized answer) becomes an audited `station.failed` and a failed run,
never a crash. A run with a real model is **never** flagged as a simulation
([ADR 0008](adr/0008-run-provenance-model-and-people.md), Accepted): the records of
`magister demo data --live` say `simulated: false`, and `run.started` says
`model_simulated: false, people_simulated: true` (the validators are personas). The HTML report
and `magister audit verify` say the same. Chains written before ADR 0008 by `--live` were flagged
`simulated: true`; see [Audit trail](audit.md#provenance-simulated-model-and-people).

## Who may start a run with a real model

Since [ADR 0010](adr/0010-control-room-live-lines.md) the engine itself refuses to start a run
whose model adapter is not simulated unless `triggered_by` is a **manager** or an **architect**
(permission `start_live_run`), in the Control Room and in the Python API alike. Validators,
humans without a role, system principals and agents are refused with `PermissionDenied`, and
the refusal is written to the engine's control chain as `run.start_denied`. `magister demo data
--live` starts as the architect persona, so it is unaffected.

## Not supported, on purpose

- **Subscription logins.** "Log in with Claude", "log in with ChatGPT", consumer OAuth tokens or
  session cookies are not supported, by design: those credentials are issued for the providers'
  own apps, not as API credentials for third-party software. Whether a given use of a
  subscription is allowed is set by each provider's terms; read them yourself, Magister does not
  interpret them. Use an API key from the provider's developer console.
- **Streaming, tool calling, images**: not needed by the current packs.
- **Live lines in the Control Room by default.** They are hosted only when the server config
  opts a line in (`live_lines`), and only managers and architects may start them: see
  [Control Room, live lines](control-room.md#live-lines-real-models).

## Troubleshooting

| Message | Meaning |
|---|---|
| `environment variable X is not set` | export the key, or check `api_key_env` |
| `readable by group or others` | `chmod 600` the config, or move the key to an env var |
| `plain http is only allowed to a loopback host` | use `https://` |
| `cannot connect` on a corporate network | a proxy that re-signs HTTPS: point `SSL_CERT_FILE` at a PEM bundle that includes your company's root certificate |
| `HTTP 401` / `HTTP 403` | wrong key or no access to that model |
| `HTTP 404` | wrong `base_url` or `model` |
| `HTTP 429 ... after 3 attempts` | rate limit; wait or use a paid tier |
| `Retry-After exceeds max_retry_wait_s` | the provider asked to wait longer than allowed |
| `budget cap reached` | the provider's `budget_usd` is spent (or reserved) in this ledger (this process, or the `--ledger` file / Control Room database) |
| `only a manager or an architect can start a run with a real model` | start the run as a manager or architect (ADR 0010) |
| `timed out (the provider may still bill it)` | an attempt took longer than `timeout_s`; it was charged its worst case |
| `no time left before deadline_s` | retries would pass `deadline_s` |
| `only ${..._ACCOUNT_ID} placeholders are allowed` | base URL placeholders are only for account ids, in the path |
| `the key must be 8 to 4096 printable ASCII characters` | re-copy the key without quotes or spaces |
| `needs: pip install 'magister[live]'` | install the extra from the repository root: `pip install -e ".[live]"` |
