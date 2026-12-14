"""Local inspection and optional multi-model cross-check review orchestrator."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

from ai_code_guard.checks import analyze_complexity, run_repo_checks
from ai_code_guard.diff_collector import collect_diff
from ai_code_guard.providers import (
    ProviderResponse,
    call_provider,
    parse_env_file,
    redact_secrets,
)

DEFAULT_MODELS: tuple[str, ...] = ("gemini", "openai", "anthropic")
_MAX_PROMPT_PATCH_CHARS = 60_000
_LOCAL_ONLY_INSTRUCTIONS = (
    "No external model API keys were configured. Use the local inspection facts "
    "(diff, helper matches, complexity signals, and check results) to perform the "
    "review natively in your host editor."
)


@dataclass
class CrossCheckResult:
    """Combined local inspection facts and optional multi-model review responses."""

    inspection: dict
    provider_results: list[ProviderResponse]
    mode: str
    host_instructions: str | None = None


def inspect_changes(
    repo_path: Path,
    target: str = "working",
    files: list[str] | None = None,
    run_checks: bool = True,
    check_cmd: str | None = None,
) -> dict:
    """Collect diff, duplicate-helper matches, complexity signals, and repo check results."""
    resolved_repo = Path(repo_path).resolve()
    bundle = collect_diff(resolved_repo, target=target, files=files)
    signals = analyze_complexity(Path(bundle.repo_path), bundle.files)
    checks = (
        run_repo_checks(Path(bundle.repo_path), check_cmd=check_cmd)
        if run_checks
        else []
    )
    return {
        "repo_path": bundle.repo_path,
        "target": bundle.target,
        "is_git_repo": bundle.is_git_repo,
        "has_head": bundle.has_head,
        "files": [asdict(item) for item in bundle.files],
        "helper_matches": [asdict(match) for match in bundle.helper_matches],
        "complexity_signals": [asdict(sig) for sig in signals],
        "checks": [asdict(chk) for chk in checks],
        "raw_patch": bundle.raw_patch,
    }


def _format_section_lines(items: list[str], empty_label: str) -> str:
    return "\n".join(items) if items else f"- {empty_label}"


def _format_inspection_lines(inspection: dict) -> tuple[list[str], list[str], list[str], list[str]]:
    file_lines = [
        f"- {f.get('path', '')} ({f.get('status', '?')})"
        for f in inspection.get("files", [])
    ]
    helper_lines = [
        f"- `{m.get('symbol', '')}` also exists in `{m.get('existing_file', '')}:{m.get('line', 0)}` "
        f"-> `{m.get('snippet', '')}`"
        for m in inspection.get("helper_matches", [])
    ]
    signal_lines = [
        (
            f"- `{s.get('path', '')}`: delta={s.get('line_delta', 0)}, "
            f"max_fn_lines={s.get('max_function_lines', 0)}, "
            f"max_nesting={s.get('max_nesting', 0)}, "
            f"max_params={s.get('max_params', 0)}, "
            f"dup_lines={s.get('duplicate_lines', 0)}, "
            f"flags={s.get('flags', [])}"
        )
        for s in inspection.get("complexity_signals", [])
    ]
    check_lines = [
        (
            f"- `{c.get('command', '')}`: passed={c.get('passed', False)}, "
            f"exit_code={c.get('exit_code', -1)}, timed_out={c.get('timed_out', False)}"
            + (f"\n  output: {c.get('output', '')}" if c.get("output") else "")
        )
        for c in inspection.get("checks", [])
    ]
    return file_lines, helper_lines, signal_lines, check_lines


def build_review_prompt(
    inspection: dict,
    context_notes: str = "",
    do_redact: bool = False,
) -> str:
    """Build a structured review prompt enforcing Correctness, Complexity, and Verified OK."""
    file_lines, helper_lines, signal_lines, check_lines = _format_inspection_lines(inspection)

    raw_patch = str(inspection.get("raw_patch", "") or "")
    if do_redact:
        raw_patch = redact_secrets(raw_patch)
    if len(raw_patch) > _MAX_PROMPT_PATCH_CHARS:
        raw_patch = raw_patch[:_MAX_PROMPT_PATCH_CHARS] + "\n... [diff truncated]"
    if not raw_patch.strip():
        raw_patch = "(no diff content)"

    sections = [
        "You are an independent senior code reviewer auditing recent AI-assisted code changes.",
        f"Repository: {inspection.get('repo_path', '')} | Target: {inspection.get('target', 'working')}",
        "",
        "### Changed Files",
        _format_section_lines(file_lines, "None"),
        "",
        "### Existing Repo Helper Matches (Potential Reinvented Utilities)",
        _format_section_lines(helper_lines, "None"),
        "",
        "### Deterministic Complexity Signals",
        _format_section_lines(signal_lines, "None"),
        "",
        "### Repository Checks",
        _format_section_lines(check_lines, "Not run / none detected"),
    ]
    if context_notes.strip():
        sections.extend(["", "### Context Notes", context_notes.strip()])

    sections.extend(
        [
            "",
            "### Unified Diff",
            "```diff",
            raw_patch,
            "```",
            "",
            "### Required Review Output Format",
            "Respond using these exact three sections:",
            "1. ## Correctness Issues",
            "   - List concrete bugs, boundary/null/error-handling gaps, broken assumptions, or failing check causes.",
            "2. ## Unnecessary Complexity",
            "   - For EVERY complexity or bloat finding, you MUST provide:",
            "     - **Before**: the current over-complex code",
            "     - **After**: the concrete simpler replacement",
            "     - **Edge-Case Check**: explicit verification that all validation, error handling, and edge cases remain identical",
            "3. ## Verified OK",
            "   - Summarize changed files/logic that are sound, concise, and free of bloat.",
        ]
    )
    prompt = "\n".join(sections)
    return redact_secrets(prompt) if do_redact else prompt


def _parse_model_spec(spec: str) -> tuple[str, str | None]:
    if ":" in spec:
        provider, model = spec.split(":", 1)
        return provider.strip(), model.strip() or None
    return spec.strip(), None


def _fan_out_providers(
    parsed_specs: list[tuple[str, str | None]],
    prompt: str,
    dotenv_overrides: dict[str, str],
) -> list[ProviderResponse]:
    if len(parsed_specs) == 1:
        provider, model_override = parsed_specs[0]
        return [
            call_provider(
                provider,
                prompt,
                model=model_override,
                env_overrides=dotenv_overrides,
            )
        ]
    with ThreadPoolExecutor(max_workers=len(parsed_specs)) as pool:
        return list(
            pool.map(
                lambda spec: call_provider(
                    spec[0],
                    prompt,
                    model=spec[1],
                    env_overrides=dotenv_overrides,
                ),
                parsed_specs,
            )
        )


def cross_check_review(
    repo_path: Path,
    target: str = "working",
    models: list[str] | None = None,
    context_notes: str = "",
    run_checks: bool = True,
    do_redact: bool = True,
) -> CrossCheckResult:
    """Inspect local changes and optionally fan out a redacted review prompt to models."""
    resolved_repo = Path(repo_path).resolve()
    dotenv_overrides = parse_env_file(resolved_repo / ".env")

    inspection = inspect_changes(resolved_repo, target=target, run_checks=run_checks)
    requested = [
        m.strip()
        for m in (models if models is not None else DEFAULT_MODELS)
        if m and m.strip()
    ]
    if not requested:
        return CrossCheckResult(
            inspection=inspection,
            provider_results=[],
            mode="local-only",
            host_instructions=_LOCAL_ONLY_INSTRUCTIONS,
        )

    prompt = build_review_prompt(
        inspection,
        context_notes=context_notes,
        do_redact=do_redact,
    )
    provider_results = _fan_out_providers(
        [_parse_model_spec(item) for item in requested],
        prompt,
        dotenv_overrides,
    )
    mode = "multi-model" if any(res.status == "ok" for res in provider_results) else "local-only"
    return CrossCheckResult(
        inspection=inspection,
        provider_results=provider_results,
        mode=mode,
        host_instructions=_LOCAL_ONLY_INSTRUCTIONS if mode == "local-only" else None,
    )
