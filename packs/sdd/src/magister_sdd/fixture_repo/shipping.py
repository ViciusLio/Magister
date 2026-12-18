"""Toy checkout service the SDD demo line extends.

Request SHOP-7: free shipping from 50.00 EUR. Today every order pays the flat fee.
"""

from decimal import Decimal

FLAT_FEE = Decimal("4.90")


def shipping_fee(total: Decimal) -> Decimal:
    return FLAT_FEE
