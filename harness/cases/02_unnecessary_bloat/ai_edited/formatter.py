"""Invoice line formatting utilities."""

from __future__ import annotations

from pipeline_adapter import render_invoice_pipeline


def format_invoice_line(name: str, qty: int, unit_price: float) -> str:
    """Return a formatted invoice line string via the over-engineered pipeline."""
    return render_invoice_pipeline(
        name=name,
        qty=qty,
        unit_price=unit_price,
        currency="$",
        fallback="Unnamed",
        precision=2,
    )
