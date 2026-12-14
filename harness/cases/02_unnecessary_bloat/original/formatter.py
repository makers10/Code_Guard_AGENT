"""Invoice line formatting utilities."""

from __future__ import annotations


def format_invoice_line(name: str, qty: int, unit_price: float) -> str:
    """Return a formatted invoice line string."""
    clean_name = name.strip() or "Unnamed"
    line_total = round(qty * unit_price, 2)
    return f"{clean_name} x{qty} = ${line_total:.2f}"
