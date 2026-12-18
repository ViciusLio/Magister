"""Acceptance checks of SHOP-7, written by the architect.

The SDD pack reads `CHECK` as data (ast.literal_eval) and never executes this file. Every case
names the acceptance criteria it is evidence for (`verifies`), so the line can show which
criteria have a check and which pass. The code under test runs in a separate process that gets
only the inputs; the engine compares `str(result)` with `expected`.
"""

CHECK = {
    "module": "shipping",
    "function": "shipping_fee",
    "argument": "decimal",
    "cases": [
        {"input": "49.99", "expected": "4.90", "verifies": ["REQ-1.AC-1"]},
        {"input": "50.00", "expected": "0.00", "verifies": ["REQ-1.AC-2"]},
        {"input": "120.00", "expected": "0.00", "verifies": ["REQ-1.AC-2"]},
        {"input": "0.00", "expected": "0.00", "verifies": ["REQ-2.AC-1"]},
    ],
}
