"""Command line of the report module."""

import argparse

from .export import render_text

ROWS = [("orders", 12), ("returns", 1)]


def main(argv: list[str] | None = None) -> str:
    parser = argparse.ArgumentParser(prog="report")
    parser.parse_args(argv)
    return render_text(ROWS)
