# First real-provider test: Anthropic

Until this test, every live adapter had been exercised only against a local fake HTTP server.
This page records the first run against a real provider: what worked, what broke, and what it
cost. The findings are reported, not fixed, where they touch gates, audit, budgets or security
(AGENTS.md).

**Current state.** Runs 1 and 2 stopped at `propose_rules`. After the fixes for findings 2 and
3 (PR #54), run 3 completed end to end: the data demo now runs to publication with a real
provider (see [Run 3](#run-3-after-the-fixes-pr-54)). Still open: findings 1, 4 and 5, and the
proposal to record `stop_reason` (finding 2, Architect's decision). The parallel due diligence line also
completed live after an output-limit fix (see [Runs 6 and 7](#runs-6-and-7-parallel-due-diligence-in-the-control-room)).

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

## Run 4: the Control Room, a real person at the gates

Same day, main at `d3f3446` (PR #54 merged), same venv, key and TLS workaround.
`magister serve --config server.yaml --db cr.db --port 8010` (config outside the repository):
two token principals, a manager who starts the run and a validator who decides the gates, both
played by the owner in two browser windows; `audit_key_file`; `live_lines: retail_sales_live`
with provider `anthropic` and model `claude-haiku-5-5`, no `budget_usd` (the worst case applies);
the priced models file of run 1. Not `--demo`.

**Failed** at `propose_rules`, cleanly, after the owner approved `gate_profile`.

- **Why.** The answer validated neither the first time nor after the repair: `source headers
  must be unique and non-empty (case-insensitive)`
  (`packs/data/src/magister_data/schemas.py:59`). Milan's export uses `date`, `sku`, ... and
  Naples' `Date`, `SKU`, ... (`packs/data/src/magister_data/generator.py:37` and `:46`); a
  mapping that lists both spellings is refused, because one header matches every case. The live
  prompt (`RULES_LIVE_SYSTEM`, `packs/data/src/magister_data/handlers.py:278`) names the target
  columns since PR #54 but does not say that source headers match case-insensitively and must be
  listed once. Run 3 passed this station only after a repair whose reason was not recorded;
  this may be the same error. *Finding 7, not fixed here (pack prompt).*
- **The UI does not say why.** The run page shows `end_reason: station 'propose_rules'
  failed`; the coach says only that an AI station failed (`src/magister/server/guide.py:629`)
  and returns `reason_raw: null`, because it fills `reason_raw` only when it set its own
  reason (`guide.py:685`). The validator's error text is visible only in the narration of
  **Live story** under `/visual` (`src/magister/server/story.py:281`). The owner, looking at the
  run page, could not see the reason. *Finding 8: show the `station.failed` error (to readers
  allowed to see payloads) on the run page and in the coach.*
- **What worked.** Login with the two tokens, the live confirmation (provider, model, budget),
  the gate decided by a real person (`gate.decided` by `vera`, note recorded), real wall-clock
  timestamps (unlike the CLI demo, finding 4), a signed chain (64-character `mac` on every
  record; `magister audit verify --db cr.db --key-file audit.key`: OK, 15 records, head
  `72460d56c358ad50`, `model live, people real`), and costs per station on the run page.
- **Cost.** Reserved (run budget, the worst case): $0.0607. Actual: $0.0030 over 3 calls
  (`profile` 926 output tokens; `propose_rules` 2002, then 1699 for the repair).
- **Startup log.** `docs/control-room.md:187` says the worst case is logged at startup, but
  `magister serve` printed only `line retail_sales_live is hosted with a real model ...`: the
  line with the worst case is a `log.info` (`src/magister/server/app.py:740`) that the CLI does
  not show. *Finding 9 (doc or logging).*
- **Port clash.** Another Magister server was already listening on 127.0.0.1:8000, so the first
  login attempts reached that server, which answered "invalid token" (ours had not started
  yet). `--port 8010` solved it. Worth a troubleshooting line: "invalid token" can mean that
  another server is answering on that port.

## Run 5: the Control Room again, with the header fix

Same server, config and people as run 4, restarted on the PR #56 branch (`5ab60e3`: the live
`propose_rules` prompt says source headers match case-insensitively).

**Completed**: every station done and the dataset published, with all three gates
(`gate_profile`, `gate_rules`, `gate_publish`) approved by a real person (`vera`).

| Station | Output tokens | Calls |
|---|---|---|
| `profile` | 895 | 1 |
| `propose_rules` | 2086 | 1 (no repair) |
| `generate_tests` | 804 | 1 |
| `inspect` | 350 | 1 |

- **Finding 7 fixed in practice.** `propose_rules` validated on the first answer, with no
  repair call (run 3 needed one, run 4 failed after one).
- **Cost.** Reserved (run budget, the worst case): $0.0608. Actual: $0.0025 over 4 calls,
  about 1/24 of the reserve.
- **Audit.** `magister audit verify --db cr.db --key-file audit.key`: OK, 36 records, head
  `ed7cf95922d5f9d6`, `model live, people real`; signed, wall-clock timestamps.
- **Still open.** Findings 8 and 9 (the run page and the coach do not explain a failure; the
  worst case is not shown at startup) and the plain-language guidance a first-time user needs
  to follow a run are being worked on separately.

## Runs 6 and 7: parallel due diligence in the Control Room

`vendor_due_diligence_live` (packs/dd, ADR 0016) on main `1d7f01a`, the same server and people
as run 4 with `server.dd.yaml`: tiers `large` = `claude-sonnet-5-5` ($2 / $10) for the legal and
financial reviewers, `small` = `claude-haiku-5-5` for the technical reviewer and `cross_check`.
No `budget_usd` in `live_lines`, so the run budget is the line's worst case.

- **Worst case: $5.33, not the $2.78 in the DD docs.** The docs left out the ×2 input bound the
  engine applies to Anthropic (`AnthropicAdapter.input_multiplier`, cache writes); a
  `budget_usd: 3.00` was refused at startup. Within the owner's $7. *Docs fixed in PR #63.*
- **Run 6: failed at `technical_review`.** The three reviewers started in the same second and
  answered within 2 s of each other. Legal and financial (Sonnet) finished; `technical_review`
  (Haiku) used its full 1500 output tokens on the ask and again on the JSON repair, and stopped
  with `invalid structured answer after 1 repair(s): Review: summary: Field required`. Same
  cause as finding 2 (thinking counts against `max_tokens`; `stop_reason` is not read). Cost
  $0.0317; audit OK, 24 records.
- **Fix (PR #63):** `technical_review` 1500 → 4096 and `cross_check` 800 → 2048 output tokens;
  the worst case moves to $5.3336.
- **Run 7: completed.** Every station done and the report filed, both gates decided by a real
  person (`hugo`). `technical_review` answered in 1982 tokens and `cross_check` in 1884, both above
  the old limits, so the fix was needed. `check_citations` passed.

| Station | Model | Output tokens | Cost |
|---|---|---|---|
| `legal_review` | claude-sonnet-5-5 | 963 | $0.0126 |
| `financial_review` | claude-sonnet-5-5 | 1508 | $0.0179 |
| `technical_review` | claude-haiku-5-5 | 1982 | $0.0011 |
| `cross_check` | claude-haiku-5-5 | 1884 | $0.0014 |

- **Cost.** Reserved: $5.3337. Actual: $0.0329 over 4 calls, about 1/160 of the reserve.
- **Parallel bounds recorded.** `run.started` carries `station_bounds` (legal 0.6538, financial
  0.6541, technical 0.0152, cross_check 0.0102 per call, two calls each) and the per-station
  model routing, as ADR 0016 requires for a live parallel run.
- **Audit.** `magister audit verify --db cr.db --key-file audit.key`: OK, 39 records, head
  `3aefbb2b867298e4`, `model live, people real`.
- **The gate_reviews loop was not exercised.** At `gate_reviews` the person wrote the prepared
  rejection note but chose *approve*, so the group did not run again. A live rejection of a
  parallel group is still untested.
- **Finding 10 (display).** The startup line and `GET /lines` name only the provider's default
  model (`claude-haiku-5-5`) for this line, though two of its stations run on Sonnet; the
  per-station models show only in the run's costs and in `run.started`.

## Not done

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
