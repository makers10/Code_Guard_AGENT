"""User registration service."""

from __future__ import annotations


def normalize_email(raw_email: str) -> str:
    """Reinvented email normalizer duplicating utils.normalize_email."""
    cleaned = raw_email.strip().lower()
    if "@" not in cleaned:
        raise ValueError("Invalid email address")
    return cleaned


def register_user(email: str) -> dict[str, str]:
    """Create a user record with a normalized email."""
    return {"email": normalize_email(email), "status": "active"}
