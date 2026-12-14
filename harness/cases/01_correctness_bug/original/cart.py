"""Shopping cart pricing and audit log helpers."""

from __future__ import annotations


def calculate_total(items: list[dict[str, float]], discount_pct: float = 0.0) -> float:
    """Compute discounted cart total rounded to 2 decimal places."""
    if discount_pct < 0.0 or discount_pct > 100.0:
        raise ValueError("discount_pct must be between 0 and 100")
    subtotal = sum(float(item["price"]) * float(item["qty"]) for item in items)
    return round(subtotal * (1.0 - discount_pct / 100.0), 2)


def append_audit_entry(entry: str, log: list[str] | None = None) -> list[str]:
    """Return an audit log containing the newly appended entry."""
    target = [] if log is None else list(log)
    target.append(entry)
    return target
