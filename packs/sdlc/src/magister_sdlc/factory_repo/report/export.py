"""Report rows and their plain-text rendering."""

from collections.abc import Sequence

Row = tuple[str, int]


def render_text(rows: Sequence[Row]) -> str:
    return "\n".join(f"{name}: {count}" for name, count in rows)
