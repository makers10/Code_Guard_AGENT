"""User registration service."""

from __future__ import annotations

from utils import normalize_email


def register_user(email: str) -> dict[str, str]:
    """Create a user record with a normalized email."""
    return {"email": normalize_email(email), "status": "active"}
