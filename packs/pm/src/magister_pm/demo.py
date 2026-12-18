"""`magister demo pm`: the weekly project status story, offline, in one command.

Personas: careful (rejects the ungrounded first draft; the revision is published), rubberstamp
(approves everything; the deterministic grounding check still stops the line) and absent.
With `--live` a real model writes the texts (your key, a low budget); people stay simulated.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from magister import MagisterError

from .budget import worst_case
from .generator import DEFAULT_SEED
from .personas import PERSONAS
from .scenario import EXIT_STOPPED, describe_outcome, load_line, run_scenario

LIVE_JSON_REPAIRS = 1


def _budget(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("a number of US dollars") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("a positive, finite number of US dollars")
    return value


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="magister demo pm",
        description="Run the weekly project status line offline with simulated model and people.",
    )
    parser.add_argument(
        "--persona",
        choices=sorted(PERSONAS),
        default="careful",
        help="the project manager at the gates (default: careful)",
    )
    parser.add_argument("--out", type=Path, help="output folder (default: a new temp folder)")
    parser.add_argument(
        "--seed", type=int, default=DEFAULT_SEED, help="seed of the synthetic project"
    )
    parser.add_argument(
        "--format",
        choices=["json", "csv"],
        default="json",
        dest="fmt",
        help="shape of the synthetic Jira export (default: json)",
    )
    parser.add_argument(
        "--inbox",
        type=Path,
        help="a folder with your own export (project.json and issues.json or issues.csv, "
        "optionally previous_report.json) instead of the synthetic project; needs --live",
    )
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
        "--ledger",
        type=Path,
        help="SQLite file where provider spend persists across runs (with --live)",
    )
    live.add_argument(
        "--budget-usd",
        type=_budget,
        help="run budget for --live (default: the line's worst case with that model, printed "
        "at start); the provider cap also applies",
    )
    parser.add_argument(
        "--allow-low-budget",
        action="store_true",
        help="accept a --budget-usd below the line's worst case (the run may then stop at "
        "the Andon before it ends)",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.live and (args.provider or args.model or args.models or args.ledger):
        parser.error("--provider, --model, --models and --ledger need --live")
    if args.inbox is not None and not args.live:
        parser.error("--inbox needs --live: the simulated model is scripted for the demo project")
    if args.budget_usd is not None and not args.live:
        parser.error("--budget-usd needs --live")
    if args.live and not args.provider:
        parser.error("--live needs --provider NAME (see: magister models list)")

    adapter = None
    registry = None
    if args.live:
        try:
            from magister.live import ModelRegistry

            registry = ModelRegistry.from_file(args.models, ledger=args.ledger)
            adapter = registry.router(args.provider, model=args.model)  # ADR 0023
        except MagisterError as exc:
            if registry is not None:
                registry.close()
            print(f"error: {exc}", file=sys.stderr)
            return 2
        except sqlite3.Error as exc:
            print(f"error: cannot open the spend ledger: {type(exc).__name__}", file=sys.stderr)
            return 2
        print(f"Live model: {adapter.provider} / {adapter.model}. This makes real, billed calls.")
        worst = worst_case(load_line(), adapter, LIVE_JSON_REPAIRS)
        if args.budget_usd is None:
            # a hair above the worst case, so float sums never stop the last call
            args.budget_usd = round(worst.total_usd + 0.0001, 4)
        print(f"  {worst.describe()}; run budget ${args.budget_usd:.4f}")
        if args.budget_usd < worst.total_usd and not args.allow_low_budget:
            print(
                "error: --budget-usd is below the line's worst case, so a normal run could "
                "stop before it ends: raise it, or pass --allow-low-budget",
                file=sys.stderr,
            )
            if registry is not None:
                registry.close()
            return 2
        if args.budget_usd < worst.total_usd:
            print(
                "  the budget is below the worst case: the run may stop at the Andon "
                f"(exit {EXIT_STOPPED}) before the report is published"
            )

    out_dir: Path = args.out or Path(tempfile.mkdtemp(prefix="magister-demo-pm-"))
    try:
        result = run_scenario(
            out_dir,
            persona=args.persona,
            seed=args.seed,
            out=sys.stdout,
            fmt=args.fmt,
            inbox=args.inbox,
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
        if registry is not None:
            registry.close()

    run = result.run
    calls = sum(r.type == "llm.call" for r in result.records)
    print("\nOutcome\n-------")
    print(describe_outcome(result))
    suffix = (
        "live model: not compared with the script"
        if result.live
        else f"expected for '{result.persona}': {result.expected.value}"
    )
    print(f"  final status    {result.status.value} ({suffix})")
    print(f"  published       {'yes' if result.published else 'no'}")
    print(f"  model cost      ${run.cost_usd:.4f} over {calls} calls")
    audit = f"verified, head {result.audit_head[:16]}" if result.audit_ok else "FAILED"
    print(f"  audit chain     {audit} ({len(result.records)} records)")
    if result.published:
        for path in sorted(result.workspace.outbox.glob("weekly_status_*")):
            print(f"  report          {path}")
    print(
        f"  verify again    magister audit verify --db {result.workspace.audit_db} --run {run.id}"
    )
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
