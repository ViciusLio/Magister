"""`magister demo data`: the Retail sales consolidation story, offline, in one command."""

from __future__ import annotations

import argparse
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from .personas import PERSONAS
from .report import build_report
from .scenario import describe_outcome, facts, run_scenario


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="magister demo data",
        description="Run the Data Factory reference line offline with simulated model and people.",
    )
    parser.add_argument(
        "--persona",
        choices=sorted(PERSONAS),
        default="careful",
        help="the validator at the gates (default: careful)",
    )
    parser.add_argument(
        "--chaos", action="store_true", help="inject a cost spike that pulls the Andon"
    )
    parser.add_argument("--out", type=Path, help="output folder (default: a new temp folder)")
    parser.add_argument("--seed", type=int, default=7, help="seed of the synthetic data")
    args = parser.parse_args(list(argv) if argv is not None else None)

    out_dir: Path = args.out or Path(tempfile.mkdtemp(prefix="magister-demo-data-"))
    try:
        result = run_scenario(
            out_dir, persona=args.persona, chaos=args.chaos, seed=args.seed, out=sys.stdout
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    result.workspace.report.write_text(build_report(result), encoding="utf-8")

    f = facts(result)
    run = result.run
    print()
    print("Outcome")
    print("-------")
    print(describe_outcome(result))
    print(f"  final status    {f['status']} (expected for '{result.persona}': {f['expected']})")
    print(f"  published       {'yes' if f['published'] else 'no'}")
    print(f"  model cost      ${f['cost_usd']:.4f} over {f['llm_calls']} calls")
    audit = f"verified, head {result.audit_head[:16]}" if result.audit_ok else "FAILED"
    print(f"  audit chain     {audit} ({len(result.records)} records)")
    print(f"  report          {result.workspace.report}")
    print(
        f"  verify again    magister audit verify --db {result.workspace.audit_db} --run {run.id}"
    )
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
