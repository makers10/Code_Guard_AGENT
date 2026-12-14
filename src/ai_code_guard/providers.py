"""Zero-dependency HTTP clients for Gemini, OpenAI, and Anthropic plus env/secret helpers."""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MAX_ERROR_LEN = 400
_ANTHROPIC_MAX_TOKENS = 2048

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"
        ),
        "[REDACTED PRIVATE KEY]",
    ),
    (re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*"), "Bearer [REDACTED]"),
    (re.compile(r"\bAIza[A-Za-z0-9_\-]{8,}"), "[REDACTED]"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{8,}"), "[REDACTED]"),
    (re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{10,}"), "[REDACTED]"),
    (re.compile(r"\b(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{10,}"), "[REDACTED]"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"), "[REDACTED]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED]"),
    (
        re.compile(
            r"""(?i)(['"]?)\b([A-Z0-9_]*(?:API_?KEY|SECRET_?KEY|ACCESS_?TOKEN|AUTH_?TOKEN|PRIVATE_?KEY|SECRET|PASSWORD))\b\1(\s*[:=]\s*)(['"])(?=\S)([^'"\r\n]{3,}[^\s'"])\4"""
        ),
        r"\1\2\1\3\4[REDACTED]\4",
    ),
    (
        re.compile(
            r"\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD))\s*=\s*([A-Za-z0-9_.\-+/=]{4,})(?=\s|$)"
        ),
        r"\1=[REDACTED]",
    ),
)


@dataclass
class ProviderResponse:
    """Structured result from a single model provider invocation."""

    provider: str
    model: str
    status: str
    content: str
    error: str | None = None


@dataclass(frozen=True)
class _ProviderSpec:
    api_key_env: str
    model_env: str
    default_model: str
    build_request: Callable[[str, str, str], tuple[str, dict[str, str], dict]]
    parse_response: Callable[[dict], str]


def redact_secrets(text: str) -> str:
    """Mask common API keys, bearer tokens, and secret assignments in text."""
    if not text:
        return text
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _scrub_error(message: str, api_key: str = "") -> str:
    """Remove any raw key material and truncate error text for safe reporting."""
    sanitized = message
    if api_key:
        sanitized = sanitized.replace(api_key, "[REDACTED]")
    sanitized = redact_secrets(sanitized).strip()
    if len(sanitized) > _MAX_ERROR_LEN:
        return sanitized[:_MAX_ERROR_LEN] + "..."
    return sanitized


def parse_env_file(env_path: Path) -> dict[str, str]:
    """Parse key=value pairs from a .env file without mutating os.environ."""
    path = Path(env_path)
    if not path.is_file():
        return {}
    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return {}

    parsed: dict[str, str] = {}
    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_RE.match(key):
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        parsed[key] = val
    return parsed


def load_env_file(env_path: Path) -> None:
    """Load key=value pairs from a .env file without overwriting existing os.environ keys."""
    for key, val in parse_env_file(env_path).items():
        os.environ.setdefault(key, val)


def _build_gemini_request(api_key: str, model: str, prompt: str) -> tuple[str, dict[str, str], dict]:
    encoded_model = urllib.parse.quote(model, safe="")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{encoded_model}:generateContent"
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    payload = {"contents": [{"parts": [{"text": prompt}]}]}
    return url, headers, payload


def _parse_gemini_response(data: dict) -> str:
    candidates = data.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("Gemini response missing candidates")
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    parts = content.get("parts") if isinstance(content, dict) else None
    if not isinstance(parts, list):
        raise ValueError("Gemini response missing content parts")
    texts = [
        part["text"]
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ]
    joined = "".join(texts).strip()
    if not joined:
        raise ValueError("Gemini response contained empty text")
    return joined


def _build_openai_request(api_key: str, model: str, prompt: str) -> tuple[str, dict[str, str], dict]:
    url = "https://api.openai.com/v1/chat/completions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }
    return url, headers, payload


def _parse_openai_response(data: dict) -> str:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("OpenAI response missing choices")
    message = choices[0].get("message") if isinstance(choices[0], dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        text = content.strip()
        if text:
            return text
    elif isinstance(content, list):
        texts = [
            block["text"]
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ]
        text = "".join(texts).strip()
        if text:
            return text
    raise ValueError("OpenAI response contained empty content")


def _build_anthropic_request(
    api_key: str, model: str, prompt: str
) -> tuple[str, dict[str, str], dict]:
    url = "https://api.anthropic.com/v1/messages"
    headers = {
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "anthropic-version": "2023-06-01",
    }
    payload = {
        "model": model,
        "max_tokens": _ANTHROPIC_MAX_TOKENS,
        "messages": [{"role": "user", "content": prompt}],
    }
    return url, headers, payload


def _parse_anthropic_response(data: dict) -> str:
    blocks = data.get("content")
    if not isinstance(blocks, list) or not blocks:
        raise ValueError("Anthropic response missing content")
    texts = [
        block["text"]
        for block in blocks
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]
    joined = "".join(texts).strip()
    if not joined:
        raise ValueError("Anthropic response contained empty text")
    return joined


_PROVIDERS: dict[str, _ProviderSpec] = {
    "gemini": _ProviderSpec(
        api_key_env="GEMINI_API_KEY",
        model_env="AI_CODE_GUARD_GEMINI_MODEL",
        default_model="gemini-2.5-flash",
        build_request=_build_gemini_request,
        parse_response=_parse_gemini_response,
    ),
    "openai": _ProviderSpec(
        api_key_env="OPENAI_API_KEY",
        model_env="AI_CODE_GUARD_OPENAI_MODEL",
        default_model="gpt-4o-mini",
        build_request=_build_openai_request,
        parse_response=_parse_openai_response,
    ),
    "anthropic": _ProviderSpec(
        api_key_env="ANTHROPIC_API_KEY",
        model_env="AI_CODE_GUARD_ANTHROPIC_MODEL",
        default_model="claude-3-7-sonnet-latest",
        build_request=_build_anthropic_request,
        parse_response=_parse_anthropic_response,
    ),
}


def _post_json(url: str, headers: dict[str, str], payload: dict, timeout_sec: int) -> dict:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw = resp.read()
    decoded = raw.decode("utf-8", errors="replace")
    parsed = json.loads(decoded)
    if not isinstance(parsed, dict):
        raise ValueError("Provider returned non-object JSON payload")
    return parsed


def _resolve_env(name: str, env_overrides: Mapping[str, str] | None) -> str:
    if name in os.environ:
        return os.environ[name].strip()
    if env_overrides and name in env_overrides:
        return env_overrides[name].strip()
    return ""


def _format_http_error(exc: urllib.error.HTTPError, api_key: str) -> str:
    detail = ""
    if getattr(exc, "fp", None) is not None:
        try:
            err_body = exc.read()
            if err_body:
                detail = err_body.decode("utf-8", errors="replace")
        except (OSError, AttributeError, ValueError, http.client.HTTPException):
            detail = ""
    msg = f"HTTP {exc.code} {exc.reason}".strip()
    if detail:
        msg = f"{msg}: {detail}"
    return _scrub_error(msg, api_key)


def call_provider(
    provider: str,
    prompt: str,
    model: str | None = None,
    timeout_sec: int = 45,
    env_overrides: Mapping[str, str] | None = None,
) -> ProviderResponse:
    """Call a configured LLM provider over HTTPS using stdlib urllib without raising."""
    key = provider.strip().lower()
    spec = _PROVIDERS.get(key)
    if spec is None:
        return ProviderResponse(
            provider=provider,
            model=model or "",
            status="error",
            content="",
            error=f"Unsupported provider: {provider}",
        )

    resolved_model = (
        (model or "").strip()
        or _resolve_env(spec.model_env, env_overrides)
        or spec.default_model
    )
    api_key = _resolve_env(spec.api_key_env, env_overrides)
    if not api_key:
        return ProviderResponse(
            provider=key,
            model=resolved_model,
            status="skipped (missing key)",
            content="",
            error=None,
        )

    url, headers, payload = spec.build_request(api_key, resolved_model, prompt)
    try:
        data = _post_json(url, headers, payload, timeout_sec)
        return ProviderResponse(
            provider=key,
            model=resolved_model,
            status="ok",
            content=spec.parse_response(data),
            error=None,
        )
    except urllib.error.HTTPError as exc:
        return ProviderResponse(
            provider=key,
            model=resolved_model,
            status="error",
            content="",
            error=_format_http_error(exc, api_key),
        )
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        json.JSONDecodeError,
        OSError,
        ValueError,
    ) as exc:
        return ProviderResponse(
            provider=key,
            model=resolved_model,
            status="error",
            content="",
            error=_scrub_error(str(exc) or type(exc).__name__, api_key),
        )
