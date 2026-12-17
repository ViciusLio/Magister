# ADR 0007 — Live LLM adapters, model config and worst-case budget checks

- Status: **Accepted** (2026-12-04) by the Architect, with the changes the
  [evaluation of 2026-12-04](EVALUATION-2026-12-04.md) asked for (see "Amendments"). Proposed
  2026-12-04. A second-model review
  (2026-12-04) found 3 high, 3 medium and 3 low findings; all are fixed on the branch with a
  regression test each (`tests/live/test_review_fixes.py` and the review sections of
  `tests/test_models_config.py`, `tests/test_budget_and_structured.py`), see "Review".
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
  Presets were checked against documentation only, never against the real endpoints: each one
  is **unverified until the user runs `magister models check`** with their own key.
- Both implement the existing `LLMAdapter` protocol (`complete(system, prompt, station_id)`
  returning `LLMResponse`). HTTP goes through **httpx**, an optional dependency behind the new
  `magister[live]` extra. The core (and `magister.live.config`, `magister models list`) imports
  and works without it; building an adapter without httpx raises a clear error.

### 2. Keys: the user's own API keys only
- Keys are API keys the user creates in the provider's console and pays for (or a free tier
  of that API). **Subscription logins ("log in with Claude / ChatGPT", consumer OAuth tokens,
  session cookies) are out of scope and not supported by design**: those credentials are issued
  for the providers' own apps, not as API credentials for third-party software, and whether a
  given use of a subscription is allowed is a question of each provider's terms, which
  Magister does not interpret (amended 2026-12-04: the first version stated, without citing the
  terms, that such use "is against the providers' terms"). No code path accepts them.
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
  (`localhost`, `127.0.0.0/8`, `::1`) for local models. Base URLs must be plain printable ASCII
  without credentials, query, fragment or backslashes, and when httpx is installed they are also
  parsed the way they will be sent: both parsers must agree on scheme, host and port.
- Keys must be 8 to 4096 printable ASCII characters (a pasted smart quote, zero-width space or
  line break is refused without echoing the key). Error texts are redacted **before** they are
  shortened, also catching case changes, keys split by blanks or invisible characters, base64
  forms and a key prefix left at the end of a text; `model_version` is redacted and made
  printable. Station and model-call spans no longer record exception texts.
- An inline key also requires the file to belong to the current user and its folder not to be
  writable by others (unless sticky); the file is opened non-blocking and must be a regular
  file. Errors never echo a misplaced key (unknown field or provider names are not repeated).

### 3. Robust transport
- `timeout_s` (default 60) bounds **a whole attempt** (connect, headers and body), not each
  socket read: a watchdog shuts the socket down when it expires, so a slow drip or slow
  headers cannot hold a call open. `deadline_s` (default 180) bounds the whole call, retry
  sleeps included. (Amended after the review, finding M3.)
- Bounded retries (default 2) with exponential backoff on 429 and 5xx, honouring `Retry-After`
  (seconds or HTTP date) up to `max_retry_wait_s` (default 30 s); a longer requested wait, or
  one that would pass `deadline_s`, fails the call instead of sleeping. Connection failures
  (nothing sent) are retried; timeouts and dropped connections after sending are not.
- The response body is streamed and capped (`max_response_bytes`, default 2 MB, also against
  compressed bodies); parsing is strict (JSON object, expected fields and types, integer token
  counts between 0 and 10^8). `RecursionError`, `OverflowError` and `ValueError` raised while
  parsing hostile input become provider errors, never crashes.
- Any provider problem raises `ProviderError` (a `ModelCallError`, itself a `MagisterError`)
  with a redacted, printable message and `charged_usd`. In a run it becomes an audited
  `station.failed` record (with `charged_usd`) and a failed run: no crash, no unaudited cost.

### 4. Cost and budget (changes the engine; plan mode)
- **Prices live in the user's config**, per model, in USD per 1M input and output tokens. Free
  tiers are written as 0. Magister ships no price table of its own beyond commented examples:
  prices change and depend on the account. Prices must be finite, non-negative numbers.
- **Unknown price is treated conservatively**: if the model has no price, the provider's
  `assume_price` is used; if there is none either, each call is charged
  `max_call_cost_usd` (default 0.05 USD) **per started 1024 output tokens of `max_tokens`**.
  `LLMResponse` gains `cost_basis` (`priced`, `assumed`, `cap`), `usage_reported` and
  `estimate_exceeded`; they are written to `llm.call` (`cost_basis`/`cost_known`,
  `usage_reported: false`, `estimate_exceeded: true`) **only when they carry information**, so
  simulated chains are byte-identical to main.
- **Worst case of one attempt** = input bound × input price + `max_tokens` × output price, where
  the input bound is **one token per UTF-8 byte plus 64** (no tokenizer emits a token for less
  than a byte). For Anthropic the input part is doubled, because a cache write costs at most
  twice the input price. (The first version used bytes / 3 + 16, which token-dense text such as
  CSV digits or JSON punctuation could exceed: finding H2.)
- **What is charged** (finding H3): a clean, parsed 200 is charged from the reported usage,
  never less than reported, even above the worst case (then flagged `estimate_exceeded`); a 200
  with missing or implausible usage (0 input tokens, or 0 output tokens with text) is charged
  the worst case. Every attempt that was **sent** and did not end in a clean, parsed 200 (an
  unusable 200, any other 2xx, 5xx, timeouts, dropped connections, oversized bodies) is
  charged **its worst case**, attempt by attempt, because the provider may have billed it.
  Attempts that were never sent, and 429, other 4xx and redirects (refused before processing),
  are not charged. The engine adds `charged_usd` of a failed call to the run's cost and writes
  an `llm.call_failed` record.
- **BudgetAware** adapters implement `estimate_max_cost_usd`, `remaining_budget_usd` and
  `complete_bounded(..., max_cost_usd)`. Before every call the engine stops the line when
  `spent >= budget` (as before) or `spent + worst > budget`, and it passes what the budget
  still allows, so no retry starts whose worst case would exceed it. **The engine fails
  closed**: in a line with a budget, an adapter that is neither BudgetAware nor declares
  `simulated = True` is refused with a clear station failure. The simulator declares
  `simulated = True`, so its behaviour and chains are unchanged.
- *Amended 2026-12-04 (evaluation, objection 2):* the refusal now happens **at start**, before
  the run's chain exists, and **also when the line has no budget**: `Engine.start` refuses
  (`UnboundedSpendError`) a line with AI stations whose adapter is not simulated and either
  (a) is not BudgetAware, whatever the budget, or (b) is BudgetAware but there is neither a run
  budget (`budget_usd`) nor a provider cap (`remaining_budget_usd()` is `None`). A non-simulated
  adapter can therefore never run without some bound. The call-time check stays as a second
  line of defence and no longer depends on the budget.
- **Per-provider cap** `budget_usd` in the models config, in a ledger shared by every adapter
  the same registry builds for that provider (one process). Each attempt **reserves** its worst
  case atomically before it is sent and settles it afterwards (finding H1: the first version
  checked, then charged, so concurrent runs could all pass the check). A refused reservation
  pulls the Andon with reason `provider_budget_exceeded`; outside the engine
  (`magister models check`) the adapter refuses with `BudgetExceededError`. The stricter of line
  budget and provider cap wins.
- **What "cap" means.** No attempt starts unless its worst case fits in what remains, so the cap
  holds for everything Magister can bound before sending. It is not a guarantee about the
  provider's invoice: a provider that reports usage above the bound (or bills differently) is
  charged as reported, the overrun is recorded as `estimate_exceeded` and blocks every later
  reservation. We therefore no longer call it a "hard" cap; set the provider's own spend limit
  too.
- The ledger is **in memory, per process**. Persisting spend across processes is follow-up
  work.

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
- Pydantic schema, unknown keys refused, provider names `[a-z][a-z0-9_-]{0,31}` (full match),
  finite numbers only. Base URLs may contain `${..._ACCOUNT_ID}` placeholders resolved from the
  environment (Cloudflare's account id), **only in the path**: other names are refused, so a
  config cannot copy an arbitrary environment variable (such as another key) into a URL, and
  values are restricted to `[A-Za-z0-9_-]`.

### 7. CLI
- `magister models list`: providers, kind, model, base URL host, key env var and whether a key
  is present (yes/no), never the key.
- `magister models check [--provider X]`: one tiny real call per provider (max 16 output
  tokens), prints ok/fail, latency, tokens and cost; exit code 1 if any provider fails.
- `magister demo data --live --provider X [--model M] [--models PATH] [--budget-usd B]`: the
  data pack with the same personas and a real adapter. The run's audit chain stays flagged
  `simulated=true` because the people are personas; its `llm.call` records name the real
  provider and model. *Amended 2026-12-04:* a run with real spend must never read as a
  simulation. With [ADR 0008](0008-run-provenance-model-and-people.md) (Proposed) the chain of a
  `--live` run is flagged `simulated: false` and its `run.started` records
  `model_simulated: false`, `people_simulated: true`. `--chaos` is refused with `--live`, the default run budget is 0.25 USD, and
  the simulated manager **never grants extra budget on a live run** (that would be a bot
  spending real money): a budget stop stays stopped.

### 8. Control Room
Hosting a live line in the Control Room needs a server-config switch, per-line provider choice
and a decision on who pays for runs started from a phone. That is a larger change: it is
**follow-up work**, tracked in the roadmap. The Control Room stays simulated-only.

## Review (2026-12-04)
A second model probed gates, chain determinism, key leaks, budgets and hostile responses. What
held: gates and separation of duties, simulated chains byte-identical to main, base URL checks
against non-loopback HTTP, redirects, response caps and Andon release semantics. Fixed:
- H1 check-then-charge race on the provider cap: atomic reservations.
- H2 worst case not an upper bound: one token per byte; usage above it charged and flagged;
  counts above 10^8 refused; Anthropic cache writes charged at twice the input price; "hard"
  wording withdrawn.
- H3 billed failures not charged: worst case per sent attempt that did not end clean,
  `charged_usd` on errors, added to the run and recorded.
- M1 partial key leaks after truncation and in disguised forms: redact first, then shorten.
- M2 a lone surrogate in a response lost the `llm.call` record of a billed call: cleaned first.
- M3 no total deadline: `timeout_s` per attempt as a whole, `deadline_s` per call.
- L1-L3 boundary errors, non-printable error texts, echoed keys, config permissions and
  ownership, full-match names, finite budgets, placeholder scope; informational: fail closed
  for adapters that cannot bound cost; unknown-price cap scales with `max_tokens`.

## What is verified and what is not
All adapter behaviour is tested against a local fake HTTP server on 127.0.0.1 (no real network,
no keys): success, 429 + Retry-After, 5xx, timeout, malformed JSON, oversized body, invalid
structured output with repair, budget pre-check, per-provider cap, missing key, config
permissions, key redaction in the audit DB and logs. No real provider was called while building
this; `magister models check` is how a user verifies a provider with their own key.

## Consequences
- Real runs are possible with a conservative, reservation-based cost ceiling (see "What cap
  means") and without secrets in records.
- The pre-call check can stop a line earlier than past spend alone would (a large `max_tokens`
  on an expensive model needs a matching budget). That is the intended trade-off.
- Audit records of live runs carry two optional fields (`cost_basis`/`cost_known`, `purpose`);
  `magister audit verify` is unaffected (records are canonical JSON).

## Amendments (2026-12-04, from the evaluation)
1. The `simulated` flag on paid runs: ADR 0008 (Proposed) splits it (section 7).
2. No budget and no provider cap with a real model: refused at start (section 4).
3. Subscription-terms statement softened (section 2).
4. Presets marked unverified until `magister models check` passes (section 1, docs/models.md).
5. Open questions below remain open; question 3 depends on ADR 0006 open question 1, and until
   it is answered the Control Room refuses live adapters (ADR 0008, section 6).

## Amendment (2026-12-04, Architect decisions on live hosting and spend)
The Architect answered the open questions below on 2026-12-04. How they are implemented is in
[ADR 0010](0010-control-room-live-lines.md) (Proposed, pending its second-model review).
1. **Who may start a paid run** (question 3, and ADR 0006 open question 1): only principals with
   role **architect** or **manager** may start a run that uses a real (non-simulated) model from
   the Control Room; validators and others cannot; **agents and system tokens never can**. The
   check lives in the engine/room layer, and a refused start is audited, coalesced like the
   existing refusals (`run.start_denied` in the engine's control chain).
2. **Persistent provider ledger** (question 2): the per-provider spend ledger persists across
   restarts in the same SQLite database the Control Room uses, in a new table that is never part
   of the audit chain tables. The reservation/settle semantics of section 4 are preserved.
   Crash-safe: a reservation outstanding at a crash is charged as its worst case on recovery.
   The CLI and the demo keep working with an explicit `--ledger` path or the in-memory default.
   This replaces "The ledger is in memory, per process" in section 4.
3. **Unknown prices** (question 1): calls with no price stay charged at the cap derived from the
   provider's `max_call_cost_usd` and `max_tokens`, as already scaled (`max_call_cost_usd` per
   started 1024 tokens of `max_tokens`, default 0.05 USD), recorded as `cost_basis: cap`. Kept
   as is and documented (docs/models.md).
4. Section 8 (Control Room stays simulated-only) is superseded by ADR 0010: live lines are
   hosted only with an explicit opt-in in the server config; the default stays simulated.

## Open questions for the Architect
1. ~~Is 0.05 USD a sensible default per-call charge for unknown prices?~~ Answered 2026-12-04:
   kept (amendment above, item 3).
2. ~~Should the provider ledger be persisted (and where) before 0.1.0?~~ Answered 2026-12-04:
   yes, in the Control Room's SQLite database (item 2).
3. ~~Control Room live lines: which role may start a paid run?~~ Answered 2026-12-04: architect
   or manager (item 1).
