"""Shared string and identifier normalization utilities."""

from __future__ import annotations


def normalize_email(raw_email: str) -> str:
    """Trim whitespace and lowercase an email address."""
    cleaned = raw_email.strip().lower()
    if "@" not in cleaned:
        raise ValueError("Invalid email address")
    return cleaned


def slugify_title(title: str) -> str:
    """Convert a title into a lowercase hyphenated slug."""
    words = [part.lower() for part in title.strip().split() if part]
    return "-".join(words)
