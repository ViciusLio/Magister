# First real-provider test: Anthropic

Until this test, every live adapter had been exercised only against a local fake HTTP server.
This page records the first run against a real provider: what worked, what broke, and what it
cost. The findings are reported, not fixed, where they touch gates, audit, budgets or security
(AGENTS.md).

**Current state.** Runs 1 and 2 stopped at `propose_rules`. After the fixes for findings 2 and
3 (PR #54), run 3 completed end to end: the data demo now runs to publication with a real
provider (see [Run 3](#run-3-after-the-fixes-pr-54)). Still open: findings 1, 4 and 5, and the
proposal to record `stop_reason` (finding 2, Architect's decision).

| | |
|---|---|
| Date | 2026-12-18 |
| Commit tested | `8a907c5` (main before PR #45 merged; PR #45 merged during the test as `0648699`) |
| Platform | Windows 11, Python 3.13 venv, editable install of `.[live]` and `packs/data` |
| Network | corporate network with TLS inspection (see finding 1) |
| Provider / model | `anthropic` preset, `claude-haiku-5-5`, priced at $0.10 / $0.50 per 1M tokens |
| Key | `ANTHROPIC_API_KEY`, set by the owner in their own terminal session; never in a file |
| People at the gates | simulated persona `careful` (the demo's `--live` mode; `people_simulated: true`) |

The model id and price of the `anthropic` preset (`claude-haiku-5-5`, $0.10 / $0.50 for prompts
up to 100K tokens) match Anthropic's current model list. No mismatch with the repository.

## What was run

1. `magister models check --provider anthropic`: **ok**, 1.7 s, 30 input / 4 output tokens,
   $0.000005 (priced), after the TLS workaround of finding 1.
2. `magister demo data --live --provider anthropic` with the provider's `max_tokens: 1024`
   (run 1): **failed** at `propose_rules`, cleanly (finding 2).
3. The same with `max_tokens: 4096` in the models file (run 2): **failed** at `propose_rules`,
   cleanly, for a different reason (finding 3).
4. After the fixes, with the run 1 models file (run 3): **completed**, dataset published
   ([Run 3](#run-3-after-the-fixes-pr-54)).

In both runs `profile` answered (922 and 847 output tokens), its gate opened, the simulated
validator approved, and the run stopped at the next agent station. Nothing was published.

## Cost: reserved vs actual

| Run | Run budget (worst case at 8a907c5) | Worst case on main 0648699 | Actual | Calls |
|---|---|---|---|---|
| check | n/a | n/a | $0.000005 | 1 |
| run 1 (`max_tokens` 1024) | $0.4955 | $0.0480 | $0.002106 | 3 |
| run 2 (`max_tokens` 4096) | $0.5139 | $0.0603 | $0.003480 | 3 |

- The per-call prices recomputed by hand from the reported tokens match the audit records
  (e.g. `profile`: 536 × $0.10/M + 922 × $0.50/M = $0.000515).
- The provider ledger (`--ledger`, SQLite) ends at $0.005591, the exact sum of the three, with no
  open reservation left (`spend_reservations` empty).
- At `8a907c5` the demo assumed a 200 000-character prompt per call, so the reserved worst case
  was about 150 to 235 times the actual spend. On main (PR #45, `MAX_PROMPT_CHARS = 14_000` in
  `packs/data/src/magister_data/budget.py:29`) the same lines compute $0.048 and $0.060, about 15
  to 25 times the actual spend: still a bound, now a realistic one.

## What worked

- **Spend bounds.** Every call was priced from reported usage; the run budget and the provider
  cap were both enforced, and the ledger reconciles exactly.
- **Failure handling.** An invalid model answer became an audited `station.failed` and a failed
  run, never a crash; the json repair call was budget-checked and recorded with
  `purpose: json_repair`.
- **Audit.** `magister audit verify` returns OK on both chains (15 records each) and reports
  `model live, people simulated`. Each `llm.call` names provider, model, reported model version,
  tokens, cost, real latency and prompt/response hashes; no prompt or key appears in the records.
- **Costs view.** `magister costs report --db run1/audit.db` shows the same figures per station.
- **Key handling.** `magister models list` shows only whether the key is present. The key never
  appeared in output, files or records.

## Findings

1. **TLS-inspecting networks fail with a bare "cannot connect".** On a corporate network that
   re-signs HTTPS traffic, every attempt fails with `anthropic: cannot connect after 3
   attempts`. The cause, `CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate
   chain`, is hidden because `httpx.ConnectError` (which includes TLS verification errors) is
   mapped to "cannot connect" and retried (`src/magister/live/adapters.py:474-475`).
   Workaround used: a PEM bundle of `certifi` plus the Windows root and intermediate stores,
   passed with `SSL_CERT_FILE` (honoured because the client uses `trust_env` for non-loopback
   hosts). *Doc gap fixed in this PR* (troubleshooting row in `docs/models.md`). *Code
   suggestion, not done:* report a certificate failure as such, and do not retry it.
2. **Output cut by `max_tokens` is reported as invalid JSON, and the repair cannot succeed.**
   *Partly fixed in PR #54:* every AI station of the data line sets its own `max_tokens`. The
   `stop_reason` proposal is still open.
   In run 1, `propose_rules` used exactly 1024 output tokens twice and failed with `invalid JSON
   (Expecting ',' delimiter)`. `AnthropicAdapter._parse` (`src/magister/live/adapters.py:660`)
   reads the text blocks and usage but not `stop_reason`, so a truncated answer looks like a
   malformed one; the repair call then runs with the same `max_tokens` and is truncated again,
   costing one more call. Suggestions, for the Architect: record `stop_reason` in `llm.call`,
   fail fast with "answer cut at max_tokens" instead of repairing, and document that
   `propose_rules` needs more than 1024 output tokens on this model. `generate_tests` and
   `inspect` are capped at 512 by the line itself
   (`packs/data/src/magister_data/retail_sales.line.yaml:62` and `:68`); they were not reached,
   so whether 512 is enough on a real model is still open.
3. **The `propose_rules` prompt does not name the allowed target columns.** *Fixed in PR #54.* In run 2 the answer
   was complete JSON, but mapped a column to `sale_date`, which the schema validator refuses
   (`unknown target columns`, `packs/data/src/magister_data/schemas.py:56`). The allowed names
   (`CANONICAL_COLUMNS`, `schemas.py:15`) appear neither in `RULES_SYSTEM`
   (`packs/data/src/magister_data/handlers.py:269`) nor in the JSON Schema given to the model
   (checked: `receipt_id` is absent from `RuleSet.model_json_schema()`), and the repair call
   did not converge. The simulated script always uses the right names, so only a real model
   shows this. Suggested fix (pack prompt, not done here): list `CANONICAL_COLUMNS` in
   `RULES_SYSTEM`, or make the mapping values an enum in the schema.
4. **Live demo records carry simulated timestamps.** The data demo builds its engine with
   `clock=SimClock()` (`packs/data/src/magister_data/scenario.py:362`) also on `--live`, so the
   audit records of a run that made real, billed calls are stamped `2026-01-01T09:00:..` while
   their `latency_ms` is real. Reported, not changed (audit): a live run's chain should probably
   use the wall clock, or say that its times are simulated.
5. **The demo chain is unsigned.** The `mac` field of every record is empty: the demo writes a
   hash chain with no HMAC key. Expected for a demo, but worth stating in the run summary next
   to "audit chain verified", so a reader does not take a live demo chain for a signed one.
6. **Small doc and config gaps, fixed in this PR.**
   - `docs/models.md:8`, `docs/evaluate.md:120`, `docs/evaluate.it.md:122`, `docs/faq.md:46`
     said no real provider had been called; they now point here.
   - `magister.models.example.yaml:40-46` set `model: claude-haiku-5-5` but priced only
     `claude-sonnet-5-5`, so a user who uncommented it got the per-call cap instead of the
     price. Haiku's price is now listed.

## Predictions written before the runs, and how they went

- *`models check` (16 output tokens) may return no text, because Haiku 5.5 thinks by default.*
  Wrong: it answered in 4 tokens.
- *Stations capped at 512 to 1024 tokens may be truncated.* Right for `propose_rules` at 1024
  (finding 2). The 512-token stations were not reached in runs 1 and 2; in run 3
  `generate_tests` answered in 897 tokens, so 512 would have cut it too.
- *A configured `temperature` would be refused by Haiku 5.5.* Not tested: no temperature was set.

## Run 3: after the fixes (PR #54)

Same day, same machine, venv, ledger and TLS workaround. Installed from the PR #54 branch
(code at `aa452ce`; the later commits change docs only). Models file of run 1 (provider `max_tokens: 1024`, cap
$0.50), which the line's own per-station limits now override. Persona `careful`, seed 7.

**Completed**: every station done, the dataset published, both human gates approved by the
simulated validator.

| Station | Output tokens | Limit (station `max_tokens`) | Before PR #54 |
|---|---|---|---|
| `profile` | 827 | 2048 | provider's (1024) |
| `propose_rules` | 1922, then 1630 (one `json_repair`) | 4096 | provider's (1024) |
| `generate_tests` | 897 | 2048 | 512 |
| `inspect` | 265 | 1024 | 512 |

- **Column names.** The approved rules mapped every header to a canonical column; no invented
  name (finding 3).
- **One JSON repair at `propose_rules`.** The first answer (1922 tokens, under its limit, so
  not cut off) did not validate, and the repair answer did. The reason is not recorded: the
  audit keeps hashes of prompts and answers, not their text, and the error message that
  triggered the repair is not stored. Recording it, together with `stop_reason`, belongs to the
  proposal under finding 2.
- **Cost.** Reserved (the run's worst case and budget): $0.0606, at most $0.0056 a call.
  Actual: $0.0036 over 5 calls, about 1/17 of the reserve. The ledger went from $0.005591 to
  $0.009165, exactly this run's spend.
- **Audit.** `magister audit verify`: OK, 37 records, head `c6f8cde95951ebb7`,
  `model live, people simulated`. The key appears neither in `audit.db` nor in `report.html`.
  The chain is still unsigned and stamped with simulated times (findings 4 and 5).

## Not done

- The optional Control Room step (`magister serve` with a live line) was not run. It was
  blocked by finding 3 in runs 1 and 2; after run 3 nothing blocks it any more.
- Only Anthropic was tested; every other preset is still unverified.

## Reproducing

Keep the venv, the models file, the ledger and the outputs outside the repository. Set the key
in your own terminal without echoing it, e.g. in PowerShell:

```powershell
$env:ANTHROPIC_API_KEY = [System.Net.NetworkCredential]::new('', (Read-Host -AsSecureString 'Key')).Password
magister models --models <path>\magister.models.yaml --ledger <path>\ledger.sqlite check --provider anthropic
magister demo data --live --provider anthropic --models <path>\magister.models.yaml --ledger <path>\ledger.sqlite --out <path>\run1
magister audit verify --db <path>\run1\audit.db --run retail-careful-live-seed7
magister costs report --db <path>\run1\audit.db
```
