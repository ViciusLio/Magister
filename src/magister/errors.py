"""Exception hierarchy for Magister."""


class MagisterError(Exception):
    """Base class for all Magister errors."""


class LineDefinitionError(MagisterError):
    """A line definition is invalid or cannot be run."""


class PermissionDenied(MagisterError):
    """The acting principal is not allowed to perform the action."""


class GateViolation(MagisterError):
    """A station tried to consume an artifact that no human has approved."""


class ArtifactIntegrityError(GateViolation):
    """An artifact no longer matches the hash recorded when it was produced."""


class AuditIntegrityError(MagisterError):
    """The audit chain is broken or has been altered."""


class LineStopped(MagisterError):
    """The Andon is pulled: the line (or the run) is stopped."""


class SimulationError(MagisterError):
    """The simulator ran out of scripted behaviour."""


class ModelCallError(MagisterError):
    """A model call failed. `charged_usd` is what the failure was charged, because the provider
    may have billed it (a request that was sent and did not come back clean). The engine adds
    it to the run's cost and records it (ADR 0007)."""

    def __init__(self, message: str, *, charged_usd: float = 0.0) -> None:
        super().__init__(message)
        self.charged_usd = charged_usd


class ModelBudgetExceeded(ModelCallError):
    """The adapter's own budget cap (for example a provider's `budget_usd`) refused the call."""


class UnboundedSpendError(MagisterError):
    """A run with a real (not simulated) model was refused at start because nothing bounds what
    it could spend: the adapter cannot bound the cost of a call, or there is neither a run budget
    nor a provider cap (ADR 0007, amended 2026-12-04)."""
