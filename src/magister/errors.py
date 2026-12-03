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
