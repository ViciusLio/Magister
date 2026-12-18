"""Live terminal timeline, fed by every audit record as the engine writes it."""

from __future__ import annotations

from typing import Any, TextIO

from magister import AuditRecord


def _usd(value: Any) -> str:
    return f"${float(value):.4f}"


def _time(rec: AuditRecord) -> str:
    return rec.ts[11:19]


def describe(rec: AuditRecord) -> tuple[str, str]:
    """A short tag and a one-line human description of an audit record."""
    d = rec.data
    t = rec.type
    if t == "run.started":
        budget = _usd(d["budget_usd"]) if d.get("budget_usd") is not None else "none"
        return (
            "RUN",
            f"started by {rec.actor}: line {d['line']} v{d['line_version']}, budget {budget}",
        )
    if t == "station.started":
        return "STATION", f"{d['station']} ({d['kind']}, {d['side_effect']}) attempt {d['attempt']}"
    if t == "station.finished":
        return "", f"{d['station']} done"
    if t == "station.failed":
        what = f"{d.get('error_type', 'error')}: {d['error']}"
        return "FAILED", f"station {d['station']}: {what}"
    if t == "llm.call":
        return "LLM", (
            f"{d['model']} for {d['station']}: {d['tokens_in']} in / {d['tokens_out']} out "
            f"tokens, {_usd(d['cost_usd'])}"
        )
    if t in ("artifact.proposed", "artifact.released"):
        state = "proposed, waits for a human" if t == "artifact.proposed" else "released"
        ai = " [AI]" if d.get("ai_generated") else ""
        return "ARTIFACT", f"{d['artifact']}{ai} {state}  sha256 {d['content_sha256'][:12]}"
    if t == "gate.requested":
        return "GATE", f"{d['gate']} opened: review {', '.join(d['artifacts'])}"
    if t == "gate.decided":
        note = f' "{d["note"]}"' if d.get("note") else ""
        return "DECISION", f"{d['gate']}: {d['decision'].upper()} by {rec.actor}{note}"
    if t == "gate.decision_denied":
        return "DENIED", f"{rec.actor} at {d['gate']}: {d['reason']}"
    if t == "andon.pulled":
        how = "automatically" if d.get("automatic") else f"by {rec.actor}"
        extra = ""
        if "spent_usd" in d:
            extra = f" (spent {_usd(d['spent_usd'])} of {_usd(d['budget_usd'])})"
        return "ANDON", f"pulled {how}: {d['reason']}{extra}"
    if t == "andon.released":
        budget = f"; budget now {_usd(d['budget_usd'])}" if d.get("budget_usd") else ""
        return "ANDON", f"released by {rec.actor}: {d['reason']}{budget}"
    if t == "run.halted":
        return "RUN", f"halted: {d['reason']}"
    if t in ("run.completed", "run.ended"):
        return "RUN", f"{d['status']}: {d['reason']} (cost {_usd(d['cost_usd'])})"
    return t.upper(), ""


class Timeline:
    """Prints records as they arrive and keeps narrative lines for the report."""

    def __init__(self, out: TextIO | None) -> None:
        self._out = out
        self.spent = 0.0

    def _print(self, line: str) -> None:
        if self._out is not None:
            print(line, file=self._out, flush=True)

    def record(self, rec: AuditRecord) -> None:
        tag, text = describe(rec)
        if rec.type == "llm.call":
            self.spent += float(rec.data["cost_usd"])
            text += f" (run total {_usd(self.spent)})"
        indent = "" if tag in ("RUN", "STATION", "GATE", "DECISION", "ANDON") else "    "
        self._print(f"{_time(rec)}  {indent}{tag:<9}{text}" if tag else f"{_time(rec)}      {text}")

    def say(self, who: str, text: str) -> None:
        self._print(f"          {who}: {text}")

    def banner(self, text: str) -> None:
        self._print("")
        self._print(text)
        self._print("-" * min(len(text), 78))
