"""OpenTelemetry instruments. With only the API installed everything is a no-op."""

from __future__ import annotations

from opentelemetry import metrics, trace

from . import __version__

tracer = trace.get_tracer("magister", __version__)
_meter = metrics.get_meter("magister", __version__)
meter = _meter  # for modules that register their own instruments (hooks: a queue gauge)

runs_started = _meter.create_counter("magister.runs.started", description="Runs started")
runs_ended = _meter.create_counter("magister.runs.ended", description="Runs ended, by status")
gate_decisions = _meter.create_counter(
    "magister.gate.decisions", description="Human gate decisions, by decision"
)
andon_pulled = _meter.create_counter("magister.andon.pulled", description="Andon pulls")
llm_cost = _meter.create_counter("magister.llm.cost", unit="USD", description="Model spend")
llm_tokens = _meter.create_counter("magister.llm.tokens", description="Tokens, by direction")
runs_restored = _meter.create_counter(
    "magister.runs.restored", description="Saved runs at a restart, by outcome (ADR 0013)"
)
parallel_steps = _meter.create_counter(
    "magister.parallel.steps", description="Parallel steps joined, by line and outcome (ADR 0016)"
)
parallel_branches = _meter.create_up_down_counter(
    "magister.parallel.branches", description="Branches of parallel steps running now"
)
parallel_step_seconds = _meter.create_histogram(
    "magister.parallel.step.duration",
    unit="s",
    description="Wall time of a parallel step, from admission to join, by line and outcome",
)
evaluation_attempts = _meter.create_counter(
    "magister.evaluation.attempts",
    description="Attempts checked by an automatic evaluator, by line, station and outcome "
    "(ADR 0027)",
)
orchestration_rounds = _meter.create_counter(
    "magister.orchestration.rounds",
    description="Rounds of orchestrations ended, by line (ADR 0025)",
)
orchestration_tasks = _meter.create_counter(
    "magister.orchestration.tasks",
    description="Worker tasks of orchestrations run, by line, kind and outcome (ADR 0025)",
)
hook_deliveries = _meter.create_counter(
    "magister.hooks.deliveries",
    description="Hook deliveries by hook, event and outcome (delivered, failed, dropped)",
)
hook_attempt_seconds = _meter.create_histogram(
    "magister.hooks.attempt_seconds", unit="s", description="Wall time of one delivery attempt"
)
hook_observer_errors = _meter.create_counter(
    "magister.hooks.observer_errors",
    description="Exceptions caught in the audit-store observer; the record was stored (ADR 0029)",
)
hook_record_errors = _meter.create_counter(
    "magister.hooks.record_errors",
    description="hook.* records that could not be written to the control chain (ADR 0029)",
)
