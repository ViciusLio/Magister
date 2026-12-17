"""Offline lint of the observability code: no Prometheus or Grafana needed.

Checks that every Magister metric name used by the rules and the dashboard is one that something
actually produces (the OTel instruments, the collector's span metrics, the Control Room's
/metrics, the audit probe, or a recording rule), that the Control Room gauge names still exist in
its source, and that the dashboard is well-formed JSON with unique panel ids.
Run from the repository root:  python deploy/observability/tools/lint_observability.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
OBS = ROOT / "deploy" / "observability"

# produced by src/magister/telemetry.py through the collector's Prometheus exporter
APP = {
    "magister_runs_started_total",
    "magister_runs_ended_total",
    "magister_runs_restored_total",
    "magister_gate_decisions_total",
    "magister_andon_pulled_total",
    "magister_llm_cost_USD_total",
    "magister_llm_tokens_total",
}
# produced by the collector's spanmetrics connector
SPAN = {
    "magister_span_calls_total",
    "magister_span_duration_milliseconds_bucket",
    "magister_span_duration_milliseconds_count",
    "magister_span_duration_milliseconds_sum",
}
# produced by the Control Room's GET /metrics (src/magister/server/app.py:_metrics)
SERVER = {"magister_live_runs", "magister_pending_gates", "magister_global_andon"}
# produced by deploy/observability/probes/audit_verify_probe.py
PROBE = {
    "magister_audit_verification_failed_chains",
    "magister_audit_verification_chains",
    "magister_audit_verification_last_run_timestamp_seconds",
    "magister_audit_verification_probe_error",
}
NAME = re.compile(r"\bmagister[A-Za-z0-9_:]*")


def exprs_of_rules() -> tuple[set[str], list[str]]:
    recorded: set[str] = set()
    exprs: list[str] = []
    for path in sorted((OBS / "rules").glob("*.yaml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for group in doc["groups"]:
            for rule in group["rules"]:
                exprs.append(rule["expr"])
                if "record" in rule:
                    recorded.add(rule["record"])
    return recorded, exprs


def main() -> int:
    errors: list[str] = []
    recorded, exprs = exprs_of_rules()
    dash = json.loads((OBS / "dashboards" / "magister-ops.json").read_text(encoding="utf-8"))
    ids = [p["id"] for p in dash["panels"]]
    if len(ids) != len(set(ids)):
        errors.append("dashboard: duplicate panel ids")
    for panel in dash["panels"]:
        for target in panel.get("targets", []):
            exprs.append(target["expr"])

    known = APP | SPAN | SERVER | PROBE | recorded
    for expr in exprs:
        for name in NAME.findall(re.sub(r'"[^"]*"', '""', expr)):
            if name not in known:
                errors.append(f"unknown metric {name!r} in: {' '.join(expr.split())[:90]}")

    app_src = (ROOT / "src" / "magister" / "server" / "app.py").read_text(encoding="utf-8")
    for name in SERVER:
        if name not in app_src:
            errors.append(f"Control Room no longer exposes {name} (src/magister/server/app.py)")

    tele = (ROOT / "src" / "magister" / "telemetry.py").read_text(encoding="utf-8")
    for name in APP:
        dotted = name.removesuffix("_total").removesuffix("_USD").replace("_", ".")
        if dotted not in tele:
            errors.append(f"{name}: instrument {dotted!r} not found in telemetry.py")

    for path in [
        "alertmanager-routes.example.yaml",
        "prometheus-scrape.example.yaml",
        "otel-collector.yaml",
    ]:
        yaml.safe_load((OBS / path).read_text(encoding="utf-8"))

    alerts = yaml.safe_load((OBS / "rules" / "alerts.yaml").read_text(encoding="utf-8"))
    paging = sorted(
        r["alert"]
        for g in alerts["groups"]
        for r in g["rules"]
        if r["labels"]["severity"] == "page"
    )
    if paging != ["MagisterAuditVerificationFailed", "MagisterGlobalAndonPulled"]:
        errors.append(f"exactly two alerts may page, got {paging}")
    for g in alerts["groups"]:
        for r in g["rules"]:
            if r["labels"]["severity"] not in ("page", "notify"):
                errors.append(f"{r['alert']}: severity must be page or notify")
            rb = r["annotations"].get("runbook")
            if r["labels"]["severity"] == "page" and (not rb or not (ROOT / rb).is_file()):
                errors.append(f"{r['alert']}: runbook missing ({rb})")

    for e in errors:
        print("FAIL", e)
    print("ok" if not errors else f"{len(errors)} problem(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
