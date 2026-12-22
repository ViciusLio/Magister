# Observability

Magister uses the OpenTelemetry **API** only. It emits spans and metrics; you choose the SDK and
the backend (Grafana, Datadog, Jaeger, any OTLP collector). Without an SDK configured nothing
is exported and nothing breaks.

## Spans

| Span | Meaning |
|---|---|
| `magister.run.advance` | one stretch of execution of a run (`magister.run_id`, `magister.line`) |
| `magister.station <id>` | one station execution (`magister.station`, `magister.station.kind`) |
| `magister.parallel <group>` | one execution of a parallel step (`magister.parallel.group`, `magister.parallel.branches`); each branch's `magister.station <id>` span is its child ([ADR 0016](adr/0016-parallel-stations-in-one-run.md)) |
| `magister.llm.call` | one model call, with GenAI attributes: `gen_ai.system` (the provider name for real models), `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`. No prompt or answer text, and never a key |

A station that saves through a connector ([ADR 0031](adr/0031-connector-contract.md)) has the usual
`magister.station <id>` span, without the text of an exception, which could hold a path. A failed
write shows in `magister.andon.pulled`; it has no metric of its own yet.

## Metrics

| Metric | Type | Meaning |
|---|---|---|
| `magister.runs.started` | counter | runs started |
| `magister.runs.ended` | counter | runs ended, by status |
| `magister.runs.restored` | counter | saved runs found at a restart, by outcome (`restored`, `ended`; ADR 0013) |
| `magister.gate.decisions` | counter | human decisions, by decision |
| `magister.andon.pulled` | counter | Andon pulls |
| `magister.llm.cost` | counter (USD) | model spend |
| `magister.llm.tokens` | counter | tokens, by direction |
| `magister.parallel.steps` | counter | parallel steps joined, by `line` and `outcome` (ADR 0016) |
| `magister.parallel.branches` | up-down counter | branches of parallel steps running now |
| `magister.parallel.step.duration` | histogram (s) | wall time of a parallel step, from admission to join, by `line` and `outcome` |
| `magister.audit.checkpoints` | counter | audit checkpoints published to an anchor, by `outcome` (`published`, `failed`); ADR 0022 |
| `magister.hooks.deliveries` | counter | notifications, by `hook`, `event` and `outcome` (`delivered`, `failed`, `dropped`); ADR 0029 |
| `magister.hooks.attempt_seconds` | histogram (s) | wall time of one delivery attempt, by `hook` |
| `magister.hooks.queue_depth` | gauge | notifications waiting, by `hook` |
| `magister.hooks.observer_errors` | counter | errors caught in the audit-store observer (the record was stored) |
| `magister.hooks.record_errors` | counter | `hook.*` records that could not be written to the control chain |

## Minimal setup

```bash
pip install opentelemetry-sdk opentelemetry-exporter-otlp-proto-http
```

```python
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
trace.set_tracer_provider(provider)
```

Configure the provider once at start-up, before runs begin. Without writing code,
`opentelemetry-instrument` (package `opentelemetry-distro`) configures the SDK from the
standard `OTEL_*` environment variables.

## Docker Compose demo

`deploy/compose.yaml` runs the Control Room with the SDK configured that way, an OpenTelemetry
Collector and Jaeger: traces at <http://127.0.0.1:16686>, metrics in Prometheus text format at
<http://127.0.0.1:8889/metrics>. See the [demo runbook](demo.md).

Pending: Control Room live lines ([ADR 0010](adr/0010-control-room-live-lines.md), Proposed) add no span or metric yet. Refused real-model starts are in the control chain, ledger recoveries only in the logs; provider spend is visible through `magister.llm.cost`.

Telemetry is a monitoring aid, not evidence: the [audit trail](audit.md) is the record.
