"""Check what a real collector exposes against what the rules and the dashboard rely on.

python check_scrape.py http://127.0.0.1:8889/metrics
"""

from __future__ import annotations

import re
import sys
import urllib.request

REQUIRED = [
    # (series name, label that must appear on at least one sample)
    ("magister_runs_started_total", None),
    ("magister_runs_ended_total", 'status="completed"'),
    ("magister_gate_decisions_total", 'decision="approve"'),
    ("magister_andon_pulled_total", 'reason="manual"'),
    ("magister_andon_pulled_total", 'reason="budget_exceeded"'),
    ("magister_llm_cost_USD_total", None),
    ("magister_llm_tokens_total", 'direction="in"'),
    ("magister_span_calls_total", 'span_name="magister.llm.call"'),
    ("magister_span_calls_total", 'service_name="magister-control-room"'),
    ("magister_span_calls_total", 'span_kind="SPAN_KIND_SERVER"'),
    ("magister_span_calls_total", 'status_code="STATUS_CODE_ERROR"'),
    ("magister_span_calls_total", 'http_response_status_code="500"'),
    ("magister_span_calls_total", 'error_type="ModelCallError"'),
    ("magister_span_calls_total", 'http_request_method="GET"'),
    ("magister_span_duration_milliseconds_bucket", 'le="500"'),
    ("magister_span_duration_milliseconds_bucket", 'le="30000"'),
    ("magister_span_duration_milliseconds_count", 'span_name="magister.llm.call"'),
]
FORBIDDEN = ["Mallory", "Quux", "magister_run_id", "run_id="]


def main(url: str) -> int:
    text = urllib.request.urlopen(url, timeout=10).read().decode()  # noqa: S310
    lines = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    bad = 0
    for name, label in REQUIRED:
        hit = any(ln.startswith(name + "{") and (label is None or label in ln) for ln in lines)
        print(("ok   " if hit else "MISS ") + name + (f" {label}" if label else ""))
        bad += not hit
    for word in FORBIDDEN:
        if word in text:
            print(f"LEAK {word!r} is in the exposed metrics")
            bad += 1
    if bad:
        print("\nseries the collector exposes:")
        for name in sorted({re.split(r"[{ ]", ln, maxsplit=1)[0] for ln in lines}):
            print("  ", name)
        print("\nsample lines:")
        for ln in lines[:60]:
            print("  ", ln[:240])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
