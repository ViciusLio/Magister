# Observability in production: inventory, SLOs, alerts

Italian: [observability-production.it.md](observability-production.it.md). This page turns the
telemetry described in [observability.md](observability.md) into something a team can operate.
Everything it describes ships as code in [`deploy/observability/`](../deploy/observability/README.md).
Line numbers are from `main` at the time of writing and move when the server and engine change.

## 1. What Magister emits today

### Metrics (OpenTelemetry instruments)

Defined in [`src/magister/telemetry.py:12-19`](../src/magister/telemetry.py). The name in the last
column is what Prometheus sees through the collector's exporter (dots become underscores, counters
get `_total`, the unit `USD` is appended). CI checks these names against a real collector.

| Instrument | Attributes | Emitted at | Prometheus name |
|---|---|---|---|
| `magister.runs.started` | `line` | `engine.py:721` | `magister_runs_started_total` |
| `magister.runs.ended` | `line`, `status` (`completed`, `failed`, `rejected`) | `engine.py:1296` | `magister_runs_ended_total` |
| `magister.gate.decisions` | `gate`, `decision` | `engine.py:1039` | `magister_gate_decisions_total` |
| `magister.andon.pulled` | `automatic`, `reason` | `engine.py:1131` (automatic), `:1162` (one run), `:1215` (global) | `magister_andon_pulled_total` |
| `magister.llm.cost` (USD) | `station`, `model` | `engine.py:268`; failed billed calls `:343` with `model="unknown"` | `magister_llm_cost_USD_total` |
| `magister.llm.tokens` | `station`, `model`, `direction` (`in`, `out`) | `engine.py:269-270` | `magister_llm_tokens_total` |

### Control Room `GET /metrics` (Prometheus text, authenticated)

Gauges computed on request, `server/app.py:423-441`. They are not OpenTelemetry. Aggregate counts only.

| Series | Meaning |
|---|---|
| `magister_live_runs{status}` | runs held in memory by this process |
| `magister_pending_gates` | gate requests waiting for a human |
| `magister_global_andon` | 1 while the line-wide Andon is pulled |

### Spans

| Span | Kind | Attributes | Emitted at |
|---|---|---|---|
| `HTTP <method>`, renamed `<method> <route template>` | server | `http.request.method`, `http.route`, `http.response.status_code`; status ERROR when 5xx | `server/middleware.py:216-239` |
| `magister.run.advance` | internal | `magister.run_id`, `magister.line` | `engine.py:730` |
| `magister.station <id>` | internal | `magister.run_id`, `magister.station`, `magister.station.kind`, `magister.attempt` | `engine.py:788` |
| `magister.llm.call` | internal | `magister.station`; on success `gen_ai.system`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`; on failure `error.type` | `engine.py:218`, `:232`, `:253-256` |

No span carries a prompt, an answer, a header, a query string or a key. Exceptions are not recorded on spans
(`record_exception=False`), because their text can quote model output.

### Things to know before building on this

1. **No HTTP, gate-wait or model-call metric exists.** Availability, latency and model-call errors can
   still be measured, because the spans carry the data: the collector turns them into metrics
   (`spanmetrics`). That is why the collector config is part of the SLO design, not an option.
2. **A failed model call is not an ERROR span.** The span status is deliberately not set; the failure is the
   `error.type` attribute (`engine.py:232`). The rules therefore count `error_type!=""`. `gen_ai.system` is
   missing on a failed call, so failures cannot be split by provider today.
3. **`reason` of a manual Andon is free text typed by a person** (`engine.py:1162`, `:1215`). As a metric
   label it is unbounded and can hold names. The collector config collapses it to `manual`.
4. **A global Andon and a one-run Andon carry the same attributes** in `magister.andon.pulled`. The global
   state is only visible in the Control Room gauge `magister_global_andon`, which is why the page reads that.
5. **`/metrics` needs a token**, which `observability.md` does not say. The scrape job needs a bearer token.
6. **`magister.run_id` is on two spans.** It must never become a metric dimension (one series per run).
   The collector config leaves it out on purpose.
7. Telemetry is a monitoring aid, not evidence: the [audit trail](audit.md) is the record.

## 2. Service level objectives

Window: 30 days, rolling. "Error budget" is the share of events allowed to miss the target. Targets are
starting points: the manager of each installation should set them from what the factory is for.

| # | SLO | SLI (what is counted) | Target | Error budget | Enough today? |
|---|---|---|---|---|---|
| 1 | Control Room availability | 1 − (5xx server spans ÷ all server spans) | 99.5% | 0.5% (about 3.6 h of full outage a month) | Yes, with the collector's span metrics |
| 2 | Control Room read latency | share of `GET` requests under 500 ms | 95% | 5% | Yes, same source. Writes (run start, gate decision) can wait on a model and are charted, not held to a target |
| 3 | Gate wait: a human decides | time from gate request to decision, p50 and p95 | p50 ≤ 4 h, p95 ≤ 8 h (a working day); manager to set | 5% of gates over 8 h | **No.** Only a proxy exists (`magister_pending_gates` unchanged for an hour). New metric proposed |
| 4 | Run success | completed ÷ (completed + failed). Rejected and stopped runs are human decisions and do not count | 90% | 10% | Yes (`magister_runs_ended_total`) |
| 5 | Engine-initiated Andon | automatic Andon pulls whose reason is not a budget cap | 0 | none: each one is investigated | Partly: counted, but global vs one-run is not told apart. A manual pull is not an SLO event |
| 6 | Budget refusals | runs stopped by a budget cap ÷ runs started | ≤ 2% | 2% | Partly: stops are counted (`reason=budget_exceeded`, `provider_budget_exceeded`); starts refused for budget before a run exists are not |
| 7 | Audit verification failures | chains that fail `magister audit verify` | **0** | none | **No metric in the app.** `probes/audit_verify_probe.py` makes it measurable now; in-app metric proposed |
| 8 | Spend vs budget burn | projected 30-day spend ÷ monthly budget; hourly pace ÷ even pace | ≤ 100%; pace ≤ 3× | 100% of budget | Yes for the organisation (`magister_llm_cost_USD_total`); the figure itself is set in `rules/budget.yaml`. Per-run burn is not exported |
| 9 | Model-call errors | calls with `error.type` ÷ calls (simulator excluded) | 99% without error | 1% | Yes, from `magister.llm.call` spans |
| 10 | Model-call latency | share of calls under 30 s | 95% | 5% | Yes, same source. The 30 s target is a guess: set it from your provider's real latency |

SLI queries are the recording rules in [`rules/recording.yaml`](../deploy/observability/rules/recording.yaml)
(`magister:http_error_ratio:*`, `magister:http_read_slow_ratio:*`, `magister:llm_error_ratio:*`,
`magister:llm_slow_ratio:*`, `magister:run_failure_ratio:*`, `magister:budget_burn:*`).
Burn-rate alerts use two windows (a long and a short one must both be over): 14.4× over 1 h and 5 min for a fast
burn, 3× over 1 d and 2 h for a slow one, as in the Google SRE workbook.

### Who is told, and how

| Severity | Alerts | Goes to |
|---|---|---|
| **page** | `MagisterAuditVerificationFailed`, `MagisterGlobalAndonPulled` | a person, at any hour. A runbook each |
| notify | every other alert (burns, automatic Andon, budget stops, a gate waiting over 1 h or 8 h, spend, and three that say the monitoring itself went quiet) | a chat channel or a ticket queue |

A lint test fails CI if a third alert is given `severity: page`, or if a paging alert has no runbook. The
global-Andon page does not mean something broke: it asks someone to own the decision to restart.
The "monitoring went quiet" alerts exist because a page that cannot fire is worse than no page.

Runbooks: [audit verification failed](../deploy/observability/runbooks/audit-verification-failed.md),
[global Andon](../deploy/observability/runbooks/global-andon.md).

## 3. Missing metrics: a proposal

Not implemented here. `engine.py` and `server/app.py` are being changed by open work (run-state
persistence and the server), so this page proposes and does not edit them. Each is a small change; the
rules above already name the series so they work the day the metric appears.

| Proposed | Type and attributes | Where | Unlocks |
|---|---|---|---|
| `magister.gate.wait` (s) | histogram; `gate`, `decision` | record at the decision, `engine.py` near `:1039`, from the request's creation time (which `GateRequest` at `engine.py:77` does not hold yet) | SLO 3: real p50 and p95 |
| `magister_gate_oldest_pending_seconds` | gauge in `GET /metrics` | `server/app.py:_metrics` | a gate waiting alert that does not need a window |
| `magister.audit.verification` | counter; `result` (`ok`, `fail`, `error`) plus gauge `magister_audit_verification_failed_chains` | a periodic verifier in the Control Room, `server/` | SLO 7 without the probe |
| `scope` attribute on `magister.andon.pulled` | `run` or `global` | `engine.py:1131`, `:1162`, `:1215` | SLO 5, told apart without the gauge |
| `magister.refusals` | counter; `kind` (`budget`, `provider_cap`, `permission`, `limit`) | where starts and calls are refused | SLO 6 in full |
| `magister.run.budget_used` | histogram of cost ÷ budget at run end; `line` | `_finish`, `engine.py:1296` | per-run burn |
| `gen_ai.system` and `gen_ai.request.model` set on a failed call | span attributes | `engine.py:231-232` | model-call errors by provider |
| `magister.llm.call` duration as a metric | histogram | none needed if the collector stays | only if you run without a collector |
| A reason code instead of free text for manual Andon | attribute | `engine.py:1162`, `:1215` | removes the need for the collector rule |

## 4. Deploying it

1. **Collector.** Run [`otel-collector.yaml`](../deploy/observability/otel-collector.yaml) (contrib distribution,
   same version as `deploy/compose.yaml`) with `MAGISTER_TRACES_ENDPOINT` set. Point the Control Room and CLI
   at it with `OTEL_EXPORTER_OTLP_ENDPOINT`. Metrics appear on `:8889`.
2. **Prometheus.** Scrape the collector, the Control Room `/metrics` (a read-only bearer token), and the probe
   output ([`prometheus-scrape.example.yaml`](../deploy/observability/prometheus-scrape.example.yaml)). Load `rules/*.yaml`.
   **Edit `rules/budget.yaml`**: the 1000 USD there is a placeholder.
3. **Audit probe.** Schedule `probes/audit_verify_probe.py` every 5-15 minutes with the audit database and key
   file, writing to node_exporter's textfile directory.
4. **Alertmanager.** Route `severity="page"` to a pager and `severity="notify"` to chat
   ([`alertmanager-routes.example.yaml`](../deploy/observability/alertmanager-routes.example.yaml)).
   Test the page end to end before relying on it.
5. **Grafana.** Import `dashboards/magister-ops.json` and pick the Prometheus data source.

## 5. What is verified, and what is not

CI ([`observability.yml`](../.github/workflows/observability.yml)) runs: `promtool check rules`; 13 unit tests of the
rules with `promtool test rules` (both pages fire and clear, 4xx do not count against availability, the simulator is
excluded, a decided gate does not alert, and so on); `amtool check-config`; `otelcol-contrib validate`; a **real
collector** that receives a demo run and a synthetic Control Room and must expose the exact series and labels the rules
use, with no free-text label and no run id; the probe against a real demo database, clean, tampered and missing.

Not verified, because CI has no such system: the dashboard in a real Grafana (it is linted as JSON and every query is
checked against known metric names); delivery of a page through a real pager; a scrape of a live Control Room (the
gauge names are checked against its source); behaviour under load. The synthetic HTTP spans mimic what
`TelemetryMiddleware` emits; a first run against a real Control Room may show label differences, and the CI check
exists to make that visible. The SLO targets are proposals, not measurements of any installation.
