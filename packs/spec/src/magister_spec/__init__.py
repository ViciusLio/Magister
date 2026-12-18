"""Magister Spec pack: from a change request to an approved, testable specification."""

__version__ = "0.1.0b1"

from .checks import OPEN_MARKERS, build_document, check, render_markdown
from .demo import line_definition, run_demo
from .handlers import Workspace, make_handlers

__all__ = [
    "OPEN_MARKERS",
    "Workspace",
    "__version__",
    "build_document",
    "check",
    "line_definition",
    "make_handlers",
    "render_markdown",
    "run_demo",
]
