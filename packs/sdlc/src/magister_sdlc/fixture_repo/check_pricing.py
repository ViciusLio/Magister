"""Acceptance checks of SHOP-142, run by the sandbox tool. Exit code 0 means all pass."""

import sys
from decimal import Decimal

from pricing import total_with_discount

CASES = [
    ("99.99", "99.99"),
    ("100.00", "90.00"),  # the reported bug: the threshold is inclusive
    ("150.00", "135.00"),
    ("100.03", "90.03"),  # rounding to the cent must stay
]

failed = 0
for given, expected in CASES:
    got = total_with_discount(Decimal(given))
    ok = got == Decimal(expected)
    failed += not ok
    print(f"{'PASS' if ok else 'FAIL'} total_with_discount({given}) = {got}, expected {expected}")
sys.exit(1 if failed else 0)
