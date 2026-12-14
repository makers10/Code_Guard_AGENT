"""Order pricing helpers."""

from __future__ import annotations


def calculate_subtotal(prices: list[float]) -> float:
    """Sum positive item prices rounded to 2 decimal places."""
    if any(price < 0 for price in prices):
        raise ValueError("Item prices cannot be negative")
    return round(sum(prices), 2)


def apply_coupon(subtotal: float, percent: float) -> float:
    """Apply a percentage coupon discount to a non-negative subtotal."""
    if subtotal < 0:
        raise ValueError("Subtotal cannot be negative")
    if not 0.0 <= percent <= 100.0:
        raise ValueError("Coupon percent must be between 0 and 100")
    return round(subtotal * (1.0 - percent / 100.0), 2)
