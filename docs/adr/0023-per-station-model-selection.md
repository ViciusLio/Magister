# ADR 0023 — Per-station model selection

- Status: **Accepted** (2026-12-17) by the Architect, with the decisions recorded under
  "Architect decisions" below. Proposed 2026-12-17.
- Date: 2026-12-17
- Depends on: ADR 0002 (adapters, budget Andon, audit), ADR 0007 (live adapters, worst-case
  budget checks, provider caps), ADR 0008 (provenance), ADR 0010 (live lines in the Control
  Room)
- Needs: a second-model review of the engine and router changes before merge (they touch the
  budget check, so AGENTS.md asks for one)

## Context
`magister costs recommend` proposes `cheaper_model_candidate` per station: a station whose
output is approved first time, at a high rate, on an expensive model. Nothing could act on it.
`StationDef` had no model or token field, and a hosted live line received exactly one adapter
(`LineSpec.build_live(workspace, adapter)`), so every AI station of a line called the same
model and reserved the provider-wide `max_tokens` (default 1024) in its worst case, while the
measured answers of the packs are 60 to 490 tokens. The line YAML and `build_live` are the two
interfaces every pack is written against; changing them after the beta tag touches every pack
and every hosted line, so the shape is decided now.

## Decision

### 1. The line names a model and a token limit per AI station
Two optional fields on agent and inspector stations, and the same two on the line as defaults:

```yaml
name: retail_sales_consolidation
model: small            # optional line default
max_tokens: 800         # optional line default
stations:
  - id: generate_tests
    kind: agent
    handler: data.generate_tests
    model: small        # a tier of the models config ...
    max_tokens: 512
  - id: profile
    kind: agent
    handler: data.profile
    model: anthropic/claude-sonnet-5-5   # ... or provider/model
```

- `model` is either a **tier** (a bare name such as `small` or `large`, `[a-z][a-z0-9_-]{0,31}`)
  or `provider/model` (a configured provider and one of its models; the model part is printable
  ASCII and may contain `/`). `max_tokens` is 1 to 200 000, the bound of the models config.
- Tools and gates may not set them: a tool never calls a model, and saying otherwise would be a
  silent no-op. Refused at load.
- The line checks only the **syntax**: a line file knows no models config. Whether a tier or a
  provider exists is checked when a host binds the line to its models config (section 3).

### 2. Resolution order
For each AI station: **station → line default → host**. The host is the CLI provider and
`--model` of a `--live` demo, or the server's `live_lines` binding. `max_tokens` follows the
same order and, when nobody sets it, is the provider's `max_tokens` from the models config, as
today. A station that sets only `max_tokens` keeps the host's model; a station that names a
model and no `max_tokens` gets that provider's configured limit (not a limit the host set for
its own model).

### 3. Tiers live in the models config
```yaml
tiers:
  small: groq/llama-3.1-8b-instant
  large: anthropic            # a provider alone: its configured model
```
The line says *what kind* of model a station needs; the deployment says *which*. Tier names and
targets are validated when the file loads (the provider must be configured). A model a line
names is resolved **before any run**: the Control Room checks every live line at startup
(`ModelRouter.check_line`, a config error stops the server), the data demo checks before it
starts, and `Engine.start` resolves every AI station before the first record, so a run never
starts with a name nothing can serve.

**Backward compatibility of models files** (Architect decisions 1 and A): a models file with
**no `tiers:` section at all** was written before this ADR. In it, only the **cost tiers** the
packs ship (`small`, `large`, `default`) run on the host's model, with one warning per tier in
the log; the station's own `max_tokens` still applies. Any other tier name (`local`, `eu`,
`private`, ...) may say *where* a model must run, so it is **refused** at `check_line` and at
start, with a message naming the fix (`tiers: {local: provider/model}`): a line never runs
silently on another model or in another place than the one it names. As soon as the file has a
`tiers:` section, every tier a line names must be in it. `provider/model` references are always
strict. Without the cost-tier fallback, the data pack's `--live` demo and every existing
`live_lines` deployment of `retail_sales_live` would stop working on upgrade.

**Output limits per model**: a provider entry may set `max_output_tokens: {model: N}`. A
station (or line, or host) `max_tokens` above it for that model is refused when the adapter is
built, which `Engine.start` does for every routed station before the first record.

### 4. One router, many adapters, the guarantees unchanged
- New optional protocol `magister.llm.ModelRouting`: `routed(model=..., max_tokens=...) ->
  LLMAdapter`. `magister.live.ModelRouter` implements it: it holds the host's default adapter
  (built at once, so a missing key fails before any run, as before) and builds the adapter of
  each other choice **on first use**, once per `(provider, model, max_tokens)`, through
  `ModelRegistry.adapter`. All adapters of one provider share that provider's spend ledger, so a
  provider cap counts every station that routes to it. `ModelRegistry.router(...)` builds one.
- **The engine change is one call** in `_MeteredLLM.complete`: `station_adapter(adapter, line,
  station)`. A station with neither field gets `adapter` itself, exactly as before. One with a
  field gets the router's adapter for its choice. Everything after that line is unchanged and
  works on the routed adapter: the Andon check, **the worst case of the call (that adapter's
  model price, or its assumed price or per-call cap, times that station's `max_tokens`)**, the
  provider's remaining cap (that provider's ledger), `complete_bounded`, the failure record and
  the `llm.call` record. No budget rule was rewritten, so none could be weakened.
- **The spend bound at start is per station.** `Engine.start` already refuses a real model with
  no bound on spend (no line budget, no provider cap). It now also checks the adapter of each
  AI station that routes elsewhere: a line without a budget, on a capped host provider, whose
  station names an uncapped provider, is refused before anything is recorded.
- **A real adapter that cannot route is refused** when a station names a model or `max_tokens`:
  the line would otherwise run silently on another model than the one it names. A simulated
  adapter that cannot route (a pack's test fake) may ignore the choice; it costs nothing.
- **No signature changes.** `build_live(workspace, adapter)` is unchanged: hosts pass a router
  where they passed an adapter, and packs hand it to the engine as before. The Control Room's
  check that a live bundle uses the server's adapter (`bundle.llm is adapter`) still holds.

### 5. Fingerprint
`LineDef.fingerprint()` covers the four fields when they are set: another model or another
limit is another line, and the engine's live re-check of the fingerprint covers them. It covers
the **tier name**, not what the tier means in the models file: the routing table in
`run.started` (section 6) is the evidence of what a tier resolved to. When
they are unset they are left out of the hashed data, so every line written before this ADR
keeps its fingerprint, and every chain its bytes (the data pack's six pinned rehearsal chains
are reproduced byte for byte from the line without the fields). What a tier *resolves to* is
deployment configuration, not the line, and is not in the fingerprint (see "Provenance").

### 6. Provenance
`llm.call` already records `provider`, `model` (the model requested) and `model_version` (what
the provider says answered) for every call (`engine.py`, `_append_call`). With routing these are
the routed adapter's, so the chain shows the actual model of each call per station.
`run.started` also records the **routing table** resolved at start (Architect decision 2):
`model_routing: {station: {model_ref, max_tokens, provider, model}}` for each AI station that
names a model or `max_tokens`, so a chain says what `small` meant that day (including a
fallback to the host's model) without the models file. The field is written only when some
station names one: chains of lines without the fields keep their bytes. Under the simulator the
table records the simulator's provider and model (`simulated`, `sim-1:small`), not a real one.

**Restore** (Architect decision B, ADR 0013): when a persisted run is restored, the routing
table is computed again with the host's new adapter and compared with the recorded
`model_routing`. If it differs (a tier now maps to another model or provider), or cannot be
resolved, the run is ended, failed, with that reason in its chain: a restart never moves a
run's calls to another model or place. The simulator honours the field: a station that
names `small` is recorded as `sim-1:small`, at the simulator's usual price, and a scripted
answer longer than the station's `max_tokens` (in words) fails the call, as a real model would
have cut it, so a rehearsal shows a limit set too tight.

### 7. FinOps
`cheaper_model_candidate` now carries a `patch`: the line-file change to try (`stations: [{id,
model: small}]`), marked `status: hypothesis`, `applied: false`, with how to verify it (a shadow
run on past inputs, comparing first-pass approval). The table output prints it under the
advice; the JSON adds the key only to that rule, so other items keep their shape. Magister
applies nothing: a human edits the line file, which changes its fingerprint.

### 8. One pack shows it
In the data line, `generate_tests` (picks from five fixed test kinds) and `inspect` (comments on
results the code computed) ask for `model: small` and `max_tokens: 512`. `profile` and
`propose_rules` keep the host's model.

## Consequences
- Lines can now be cheaper where the work is easy, and the budget check reserves what a station
  can really produce instead of the provider-wide limit: with `max_tokens: 512` instead of 1024,
  a call on a priced model reserves half the output tokens. (A call on an unpriced model is still
  charged one `max_call_cost_usd` per started 1024 tokens, so one unit either way.)
- A line that names tiers needs a models file that maps them to run live with the intended
  models; until then it runs on the host's model (section 3).
- Changing the data line changed its fingerprint and the heads of its rehearsal chains. The new
  heads are pinned; the old ones are still checked against the line without the fields.
- The Control Room's `live_lines` entry still names one provider and model: the line's default.
  Per-line tier overrides in the server config are not part of this ADR.

## Alternatives considered
- **A list of adapters passed to `build_live`, or a new `build_live` signature.** Every pack and
  every host would change, and the pack would choose models, which is the host's decision
  (ADR 0010: provider, key and ledger are the host's choice). Rejected.
- **Model names only, no tiers.** The line would name a vendor's model and become a deployment
  file; a pack could not ship a sensible choice. Tiers let the pack say "small" and the
  deployment decide what small is.
- **Recording the tier in every `llm.call`.** Repeats per call what the routing table in
  `run.started` says once. Rejected.

## Architect decisions (2026-12-17)
1. **Models files without `tiers:`**: keep the fallback of section 3 (tier names run on the
   host's model, one warning per tier); when `tiers:` exists, unknown tiers are refused.
2. **Routing table in `run.started`**: yes (section 6), with a test. Shown in the audit record;
   the Control Room and the visual report show it as part of the record, no dedicated view.
3. **Per-line tier overrides in the Control Room's `live_lines`**: a follow-up, not part of
   this ADR.

After the second-model review (2026-12-17, accepted with changes, no budget bypass found):

- **A. Placement fail-safe**: without `tiers:`, only the cost tiers `small`, `large` and
  `default` fall back to the host's model; any other tier is refused (section 3).
- **B. Restore**: a restored run whose recomputed routing table differs from the recorded one
  is ended with a clear reason (section 6).
- Minor: the fingerprint/routing-table distinction (section 5), `max_output_tokens` per model
  (section 3), the simulator's entries in the routing table (section 6), and the production
  gap below.

## Production gap

- **Area touched**: 7, Model providers ([production readiness](../production-readiness.md)).
- **Closes**: nothing in the checklist by itself. It removes the format question (per-station
  models) before the 0.1 line format is read as frozen, and lets FinOps' main saving be applied.
- **Leaves missing for production**: per-line tier overrides in the Control Room's
  `live_lines` (decision 3, follow-up); a real-provider check of tier targets (they are
  verified only against the local fake server, like the adapters); no failover between tiers;
  the PM and spec packs' live-budget helpers do not count per-station models (their lines name
  none yet).
- **ADR 0019 rules**: rule 1, no store schema changes; `run.started` gains an optional field
  written only when used, so existing chains and readers are unchanged. Rule 2, the line format
  change is additive and optional (old lines keep their fingerprint). Rule 3, public API is
  additive (`ModelRouting`, `ModelRegistry.router`, `tiers:`, `max_output_tokens`), no
  signature changes. Rule 4, secrets are untouched (adapters are still built by the registry).
  Rules 5 and 7 do not apply.
