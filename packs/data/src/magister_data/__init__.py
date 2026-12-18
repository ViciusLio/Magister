"""Magister Data pack: the 'Retail sales consolidation' reference line and its offline demo."""

__version__ = "0.1.0b1"  # the only place the version is written (pyproject reads it)

from .scenario import ScenarioResult, load_line, load_script, run_scenario

__all__ = ["ScenarioResult", "__version__", "load_line", "load_script", "run_scenario"]
