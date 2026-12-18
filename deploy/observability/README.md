# Observability as code

| Path | What |
|---|---|
| `otel-collector.yaml` | production collector: redaction, span-to-metric RED series, trace sampling, Prometheus endpoint |
| `rules/` | Prometheus recording rules (`recording.yaml`), alerts (`alerts.yaml`), the monthly budget figure (`budget.yaml`, **edit it**) |
| `tests/rules_test.yaml` | `promtool test rules`: unit tests of the rules |
| `dashboards/magister-ops.json` | Grafana dashboard (import; pick your Prometheus data source) |
| `probes/audit_verify_probe.py` | makes "audit verification failures = 0" measurable today |
| `runbooks/` | one page per paging alert |
| `*.example.yaml` | Alertmanager routing (page vs notify) and Prometheus scrape jobs |

Design, inventory and SLOs: [docs/observability-production.md](../../docs/observability-production.md).
CI: `.github/workflows/observability.yml` (promtool, collector `validate`, a live collector run that
checks the metric names the rules depend on, probe tests).
