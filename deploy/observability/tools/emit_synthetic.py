"""Emit a few signals a CLI demo run cannot: Control Room style HTTP spans and a manual Andon.

Used by CI against a real collector. Not a load generator and not part of Magister.
"""

from __future__ import annotations

import time

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, StatusCode

ENDPOINT = "http://127.0.0.1:4318"
res = Resource.create({"service.name": "magister-control-room"})
tp = TracerProvider(resource=res)
tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{ENDPOINT}/v1/traces")))
trace.set_tracer_provider(tp)
mp = MeterProvider(
    resource=res,
    metric_readers=[
        PeriodicExportingMetricReader(
            OTLPMetricExporter(endpoint=f"{ENDPOINT}/v1/metrics"), export_interval_millis=1000
        )
    ],
)
metrics.set_meter_provider(mp)

from magister import telemetry  # noqa: E402  (after the providers, so it binds to them)

tracer = trace.get_tracer("magister.server")
for status in (200, 200, 200, 404, 500):
    with tracer.start_as_current_span(
        f"GET /api/runs", kind=SpanKind.SERVER, attributes={"http.request.method": "GET"}
    ) as span:
        span.set_attribute("http.route", "/api/runs")
        span.set_attribute("http.response.status_code", status)
        if status >= 500:
            span.set_status(StatusCode.ERROR)
        time.sleep(0.01)
with tracer.start_as_current_span("magister.llm.call") as span:
    span.set_attribute("error.type", "ModelCallError")
# a person's free text must never become a metric label
telemetry.andon_pulled.add(1, {"automatic": False, "reason": "stopped because of Mallory Quux"})
telemetry.andon_pulled.add(1, {"automatic": True, "reason": "budget_exceeded"})
time.sleep(2)
tp.force_flush()
mp.force_flush()
tp.shutdown()
mp.shutdown()
