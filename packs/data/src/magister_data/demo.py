"""`magister demo data`: the Retail sales consolidation story, offline, in one command."""

from __future__ import annotations

import argparse
import math
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from magister import MagisterError

from .personas import PERSONAS
from .report import build_report
from .scenario import describe_outcome, facts, run_scenario

LIVE_BUDGET_USD = 0.25


def _budget(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of US dollars") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("a positive, finite number of US dollars")
    return value


LIVE_JSON_REPAIRS = 1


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
    live = parser.add_argument_group(
        "live model (real API calls with your own key; see docs/models.md)"
    )
    live.add_argument("--live", action="store_true", help="use a real model instead of the script")
    live.add_argument("--provider", help="provider name from the models config (with --live)")
    live.add_argument("--model", help="override the provider's model (with --live)")
    live.add_argument(
        "--models", help="models config (default: $MAGISTER_MODELS or ./magister.models.yaml)"
    )
    live.add_argument(
        "--budget-usd",
        type=_budget,
        default=LIVE_BUDGET_USD,
        help=f"run budget for --live (default {LIVE_BUDGET_USD}); the provider cap also applies",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.live and (args.provider or args.model or args.models):
        parser.error("--provider, --model and --models need --live")
    if args.live and args.chaos:
        parser.error("--chaos simulates a cost spike and cannot be used with --live")
    if args.live and not args.provider:
        parser.error("--live needs --provider NAME (see: magister models list)")

    adapter = None
    if args.live:
        try:
            from magister.live import ModelRegistry

            adapter = ModelRegistry.from_file(args.models).adapter(args.provider, model=args.model)
        except MagisterError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"Live model: {adapter.provider} / {adapter.model}. This makes real, billed calls.")

    out_dir: Path = args.out or Path(tempfile.mkdtemp(prefix="magister-demo-data-"))
    try:
        result = run_scenario(
            out_dir,
            persona=args.persona,
            chaos=args.chaos,
            seed=args.seed,
            out=sys.stdout,
            llm=adapter,
            json_repairs=LIVE_JSON_REPAIRS if adapter is not None else 0,
            budget_usd=args.budget_usd if adapter is not None else None,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if adapter is not None:
            adapter.close()
    result.workspace.report.write_text(build_report(result), encoding="utf-8")

    f = facts(result)
    run = result.run
    print()
    print("Outcome")
    print("-------")
    print(describe_outcome(result))
    if result.live:
        print(f"  final status    {f['status']} (live model: not compared with the script)")
    else:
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
