# ADR 0007 — Live LLM adapters, model config and worst-case budget checks

- Status: **Proposed** (2026-12-04), awaiting Architect approval and a second-model review
  (it touches cost accounting, audit records and the Andon).
- Date: 2026-12-04
- Depends on: ADR 0002 (LLM adapter protocol, budget Andon, audit), ADR 0003 (`--live`),
  ADR 0006 (Control Room)

## Context
Until now the only model behind a line was the deterministic simulator. ADR 0002 promised
model-agnostic adapters (Claude, OpenAI, local) and ADR 0003 a `--live` demo. Running against
real models brings three new risks the simulator never had: **money** (a run can spend real
dollars), **secrets** (API keys can leak into logs, audit records, exceptions and telemetry)
and **untrusted, unreliable output** (real models do not always answer valid JSON).

## Decisions

### 1. Two adapters, many providers
- `OpenAICompatibleAdapter`: one class, configurable `base_url`, key and model, speaking the
  Chat Completions wire format (`POST {base_url}/chat/completions`). It covers OpenAI, Google
  Gemini (OpenAI-compatible endpoint), Groq, OpenRouter (including `:free` models and the
  `openrouter/free` router), Mistral, Cloudflare Workers AI, the NVIDIA API catalogue, Cohere's
  Compatibility API, SambaNova and local Ollama / LM Studio.
- `AnthropicAdapter`: native Messages API (`POST {base_url}/v1/messages`), key in `x-api-key`,
  `anthropic-version` header configurable (default `2023-06-01`).
- Presets (base URL, key env var, default model, doc URL) live in `magister.live.presets`, each
  with the official documentation URL it was checked against on 2026-12-04. Where the official
  page did not state something (for example the env var name), the preset says so in a comment.
- Both implement the existing `LLMAdapter` protocol (`complete(system, prompt, station_id)`
  returning `LLMResponse`). HTTP goes through **httpx**, an optional dependency behind the new
  `magister[live]` extra. The core (and `magister.live.config`, `magister models list`) imports
  and works without it; building an adapter without httpx raises a clear error.

### 2. Keys: the user's own API keys only
- Keys are API keys the user creates in the provider's console and pays for (or a free tier
  of that API). **Subscription logins ("log in with Claude / ChatGPT", consumer OAuth tokens,
  session cookies) are out of scope and will not be supported**: using a consumer subscription
  to drive an automated system is against the providers' terms, and those credentials are not
  meant for third-party software. No code path accepts them.
- Keys are referenced by env var name (`api_key_env: GROQ_API_KEY`). An inline `api_key` is
  allowed for users who insist, but then the config file must not be readable by group or
  others (POSIX mode `& 0o077 == 0`): otherwise loading fails closed with an error that names
  the file and the fix (`chmod 600`), never the key.
- A key is held in a `Secret` object whose `repr`/`str` are `***`. It is never written to logs,
  audit records, exception messages, telemetry attributes, reports or `repr` of any object.
  Every error text built from a provider response is passed through a redactor that removes
  the configured key and common key shapes (`sk-…`, `gsk_…`, `AIza…`, `nvapi-…`, bearer
  tokens). Transport exceptions are converted to `ProviderError` outside the `except` block so
  the httpx exception (which holds the request and its headers) is not chained.
- Keys are never placed in URLs. HTTPS is mandatory, except plain HTTP to a loopback host
  (`localhost`, `127.0.0.0/8`, `::1`) for local models.

### 3. Robust transport
- Timeouts (connect/read/write/pool, configurable), bounded retries (default 2) with
  exponential backoff on 429 and 5xx, honouring `Retry-After` (seconds or HTTP date) up to a
  cap (`max_retry_wait_s`, default 30 s); a longer requested wait fails the call instead of
  sleeping. Timeouts and dropped connections are **not** retried: the provider may have
  processed and billed the request, so the adapter charges the worst-case estimate of that
  call to the provider ledger (see 4) and fails.
- The response body is streamed and capped (`max_response_bytes`, default 2 MB); parsing is
  strict (JSON object, expected fields and types, non-negative integer token counts).
- Any provider problem raises `ProviderError` (a `MagisterError`). In a run, the engine already
  turns a handler exception into an audited `station.failed` record and a failed run: no crash,
  no unaudited failure.

### 4. Cost and budget (changes the engine; plan mode)
- **Prices live in the user's config**, per model, in USD per 1M input and output tokens. Free
  tiers are written as 0. Magister ships no price table of its own beyond commented examples:
  prices change and depend on the account.
- **Unknown price is treated conservatively**: if the model has no price, the provider's
  `assume_price` (input/output per 1M) is used; if there is none either, each call is charged
  the per-call cap `max_call_cost_usd` (default 0.05 USD). `LLMResponse` gains a
  `cost_basis` field (`priced`, `assumed`, `cap`; default `priced`), written to the `llm.call`
  audit record as `cost_basis` and `cost_known` **only when it is not `priced`**, so existing
  simulated chains are unchanged.
- **Worst-case pre-call check.** Adapters may implement two optional methods (protocol
  `BudgetAware`): `estimate_max_cost_usd(system, prompt)` = estimated input tokens × input
  price + `max_tokens` × output price (or the per-call cap), with input tokens estimated
  conservatively as UTF-8 bytes / 3 + 16; and `remaining_budget_usd()` for the provider cap.
  Before every call the engine now stops the line when
  `spent >= budget` (as before) **or** `spent + estimate > budget`, recording the estimate in
  the `andon.pulled` details. The simulator implements neither method, so its behaviour and
  audit chains are unchanged.
- **Per-provider hard cap** `budget_usd` in the models config, tracked in a ledger shared by
  every adapter the same registry builds for that provider (one process). The engine checks it
  with the same worst-case estimate and pulls the Andon with reason
  `provider_budget_exceeded`; the adapter itself refuses too (`BudgetExceededError`) so a call
  outside the engine (`magister models check`) cannot overspend. The stricter of line budget and
  provider cap wins. Releasing a `provider_budget_exceeded` stop does not need extra line
  budget, but the next call stops again until the operator raises the cap and restarts: the cap
  is a config decision, not a runtime one.
- The ledger is **in memory, per process**. Persisting spend across processes is follow-up
  work; the docs tell users to also set the provider's own spend limit.

### 5. Structured output with a bounded repair
- New core helper `magister.structured.complete_structured(llm, system, prompt, parse,
  repairs)`: calls the model, parses with the caller's validator; if it fails and repairs are
  left, it asks once more with the validation error and a truncated copy of the invalid answer
  (placed in a `compose_prompt` section, markers neutralised). Every repair is a normal metered
  call, so it is budget-checked and audited as an extra `llm.call` with `purpose: json_repair`
  (the field is present only on repair calls). When still invalid it raises
  `StructuredOutputError`, which becomes an audited station failure.
- `LLMClient.complete` (what handlers see) gains an optional keyword `purpose`.
- JSON extraction (`extract_json_object`) takes a fenced ```json block, else the first
  balanced object that decodes, on input capped at 1 MB.
- The data pack uses it with `repairs=0` for the simulator (scripts are deterministic, prompts
  unchanged) and `repairs=1` for live runs, where each agent also sends the JSON Schema of its
  answer in the system message.

### 6. Configuration file
- `magister.models.yaml`, path from `--models`, else `MAGISTER_MODELS`, else
  `./magister.models.yaml`. The real file name is git-ignored; the repo ships
  `magister.models.example.yaml` with every provider as a commented template.
- Pydantic schema, unknown keys refused, provider names `[a-z][a-z0-9_-]{0,31}`. Base URLs may
  contain `${NAME}` placeholders resolved from the environment (Cloudflare's account id).

### 7. CLI
- `magister models list`: providers, kind, model, base URL host, key env var and whether a key
  is present (yes/no), never the key.
- `magister models check [--provider X]`: one tiny real call per provider (max 16 output
  tokens), prints ok/fail, latency, tokens and cost; exit code 1 if any provider fails.
- `magister demo data --live --provider X [--model M] [--models PATH] [--budget-usd B]`: the
  data pack with the same personas and a real adapter. The run's audit chain stays flagged
  `simulated=true` because the people are personas; its `llm.call` records name the real
  provider and model. `--chaos` is refused with `--live`, the default run budget is 0.25 USD, and
  the simulated manager **never grants extra budget on a live run** (that would be a bot
  spending real money): a budget stop stays stopped.

### 8. Control Room
Hosting a live line in the Control Room needs a server-config switch, per-line provider choice
and a decision on who pays for runs started from a phone. That is a larger change: it is
**follow-up work**, tracked in the roadmap. The Control Room stays simulated-only.

## What is verified and what is not
All adapter behaviour is tested against a local fake HTTP server on 127.0.0.1 (no real network,
no keys): success, 429 + Retry-After, 5xx, timeout, malformed JSON, oversized body, invalid
structured output with repair, budget pre-check, per-provider cap, missing key, config
permissions, key redaction in the audit DB and logs. No real provider was called while building
this; `magister models check` is how a user verifies a provider with their own key.

## Consequences
- Real runs are possible with a hard, conservative cost ceiling and without secrets in records.
- The pre-call check can stop a line earlier than past spend alone would (a large `max_tokens`
  on an expensive model needs a matching budget). That is the intended trade-off.
- Audit records of live runs carry two optional fields (`cost_basis`/`cost_known`, `purpose`);
  `magister audit verify` is unaffected (records are canonical JSON).

## Open questions for the Architect
1. Is 0.05 USD a sensible default per-call charge for unknown prices?
2. Should the provider ledger be persisted (and where) before 0.1.0?
3. Control Room live lines: which role may start a paid run?
