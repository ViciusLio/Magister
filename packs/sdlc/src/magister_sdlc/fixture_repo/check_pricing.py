"""Acceptance checks of SHOP-142.

The SDLC pack reads `CHECK` as data (ast.literal_eval) and never executes this file. The code
under test runs in a separate runner process that receives only the inputs; the engine compares
`str(result)` with `expected`, so the text must match exactly (two decimals). Running this file
yourself (`python check_pricing.py`) is a convenience for developers, not what the line does.
"""

CHECK = {
    "module": "pricing",
    "function": "total_with_discount",
    "argument": "decimal",
    "cases": [
        {"input": "99.99", "expected": "99.99"},
        {"input": "100.00", "expected": "90.00"},  # the reported bug: the threshold is inclusive
        {"input": "150.00", "expected": "135.00"},
        {"input": "100.03", "expected": "90.03"},  # rounding to the cent must stay
    ],
}

if __name__ == "__main__":
    from decimal import Decimal

    from pricing import total_with_discount

    for case in CHECK["cases"]:
        got = str(total_with_discount(Decimal(case["input"])))
        print("PASS" if got == case["expected"] else "FAIL", case["input"], got, case["expected"])
