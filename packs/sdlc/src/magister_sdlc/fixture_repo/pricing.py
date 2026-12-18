"""Toy service the demo line fixes.

Ticket SHOP-142: orders of exactly 100.00 EUR get no discount.
"""

from decimal import Decimal

THRESHOLD = Decimal("100.00")
RATE = Decimal("0.10")


def total_with_discount(amount: Decimal) -> Decimal:
    if amount > THRESHOLD:
        return (amount * (1 - RATE)).quantize(Decimal("0.01"))
    return amount
