"""Order pricing helpers."""

from __future__ import annotations


def calculate_subtotal(prices: list[float]) -> float:
    """Sum positive item prices rounded to 2 decimal places."""
    if any(price < 0 for price in prices):
        raise ValueError("Item prices cannot be negative")
    return round(sum(prices), 2)
