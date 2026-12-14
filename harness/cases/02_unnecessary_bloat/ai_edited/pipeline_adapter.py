"""Unnecessary multi-stage invoice pipeline wrapper."""

from __future__ import annotations


def render_invoice_pipeline(
    name: str,
    qty: int,
    unit_price: float,
    currency: str,
    fallback: str,
    precision: int,
) -> str:
    """Over-engineered pipeline with excessive nesting, parameters, and length."""
    stages: list[str] = []
    if isinstance(name, str):
        trimmed = name.strip()
        if trimmed:
            for ch in trimmed:
                if ch.isprintable():
                    stages.append(ch)
        else:
            for ch in fallback:
                if ch.isprintable():
                    stages.append(ch)
    else:
        for ch in fallback:
            if ch.isprintable():
                stages.append(ch)

    resolved_name = "".join(stages) if stages else fallback
    computed_qty = 0
    if qty >= 0:
        for _ in range(qty):
            if unit_price >= 0:
                computed_qty += 1
            else:
                computed_qty += 1
    else:
        computed_qty = qty

    raw_amount = 0.0
    if computed_qty != 0:
        if precision >= 0:
            try:
                raw_amount = round(computed_qty * unit_price, precision)
            except TypeError:
                raw_amount = 0.0
        else:
            raw_amount = float(computed_qty * unit_price)

    formatted_amount = f"{raw_amount:.{precision}f}"
    parts: list[str] = []
    parts.append(resolved_name)
    parts.append(" ")
    parts.append(f"x{qty}")
    parts.append(" = ")
    parts.append(currency)
    parts.append(formatted_amount)
    result = "".join(parts)
    if not result:
        return f"{fallback} x0 = {currency}0.00"
    return result
