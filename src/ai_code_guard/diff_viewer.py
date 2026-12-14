"""Editor diff launcher and unified diff fallback for backup inspection."""

from __future__ import annotations

import difflib
import os
import shlex
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ai_code_guard.backup import (
    _load_manifest,
    _read_bytes_if_file,
    _resolve_backup_root,
    _resolve_entry_dir,
    _resolve_repo_file,
)

_EDITOR_CANDIDATES: tuple[str, ...] = ("antigravity", "cursor", "kiro", "code")
_VALID_DIFF_STAGES = frozenset({"original", "pre_cleanup", "after", "working"})


@dataclass
class DiffViewResult:
    """Result of computing a unified diff and optionally launching an editor diff view."""

    launched: bool
    editor: str | None
    command: list[str]
    left_path: str
    right_path: str
    unified_diff: str


def _parse_editor_spec(raw_spec: str) -> list[str]:
    """Split an editor command or path specification into executable and arguments."""
    if Path(raw_spec).is_file():
        return [raw_spec]
    is_windows = os.name == "nt"
    try:
        tokens = shlex.split(raw_spec, posix=not is_windows)
    except ValueError:
        tokens = raw_spec.split()
    if is_windows:
        cleaned: list[str] = []
        for token in tokens:
            if len(token) >= 2 and token[0] == token[-1] and token[0] in ('"', "'"):
                cleaned.append(token[1:-1])
            else:
                cleaned.append(token)
        return [item for item in cleaned if item]
    return [item for item in tokens if item]


def detect_editor_cmd(preferred: str | None = None) -> tuple[str, list[str]] | None:
    """Detect an available diff-capable editor command and return (name, argv_prefix)."""
    override = (preferred or "").strip() or os.environ.get("AI_CODE_GUARD_EDITOR", "").strip()
    if override:
        parts = _parse_editor_spec(override)
        if not parts:
            return None
        exe, *extra_args = parts
        resolved = shutil.which(exe)
        if resolved is None and Path(exe).is_file():
            resolved = str(Path(exe))
        if resolved is None:
            return None
        editor_name = Path(resolved).stem.lower() or Path(exe).stem.lower()
        return editor_name, [resolved, *extra_args]

    for candidate in _EDITOR_CANDIDATES:
        resolved = shutil.which(candidate)
        if resolved:
            return candidate, [resolved]
    return None


def _resolve_diff_path(resolved_repo: Path, raw_path: Path) -> Path:
    """Resolve a diff target path while rejecting null bytes and relative repo escapes."""
    raw_str = str(raw_path)
    if "\x00" in raw_str or not raw_str.strip():
        raise ValueError(f"Invalid diff path: {raw_path!r}")
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return candidate.resolve()
    resolved = (resolved_repo / candidate).resolve()
    try:
        rel = resolved.relative_to(resolved_repo)
    except ValueError as exc:
        raise ValueError(f"Path resolves outside repository: {raw_path}") from exc
    if rel == Path("."):
        raise ValueError(f"Invalid diff file path: {raw_path}")
    return resolved


def _compute_unified_diff(
    left_bytes: bytes | None,
    right_bytes: bytes | None,
    left_label: str,
    right_label: str,
) -> str:
    """Compute a UTF-8 unified diff, skipping binary files cleanly."""
    if left_bytes is None and right_bytes is None:
        return ""
    if left_bytes == right_bytes:
        return ""
    if (left_bytes is not None and b"\x00" in left_bytes) or (
        right_bytes is not None and b"\x00" in right_bytes
    ):
        return f"Binary files {left_label} and {right_label} differ\n"

    left_text = "" if left_bytes is None else left_bytes.decode("utf-8", errors="replace")
    right_text = "" if right_bytes is None else right_bytes.decode("utf-8", errors="replace")
    diff_lines = difflib.unified_diff(
        left_text.splitlines(keepends=True),
        right_text.splitlines(keepends=True),
        fromfile="/dev/null" if left_bytes is None else left_label,
        tofile="/dev/null" if right_bytes is None else right_label,
    )
    normalized = [
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in diff_lines
    ]
    return "".join(normalized)


def _materialize_missing_path(missing_path: Path) -> Path:
    """Create a 0-byte sentinel file so an external editor can diff against a missing side."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="ai-code-guard-empty-"))
    sentinel = tmp_dir / (missing_path.name or "empty.txt")
    sentinel.write_bytes(b"")
    return sentinel


def show_diff_in_editor(
    repo_path: Path,
    left_path: Path,
    right_path: Path,
    editor: str | None = None,
    dry_run: bool = False,
) -> DiffViewResult:
    """Compute unified diff for two files and optionally launch an editor diff view."""
    resolved_repo = Path(repo_path).resolve()
    left_resolved = _resolve_diff_path(resolved_repo, left_path)
    right_resolved = _resolve_diff_path(resolved_repo, right_path)

    left_bytes = _read_bytes_if_file(left_resolved)
    right_bytes = _read_bytes_if_file(right_resolved)
    if left_bytes is None and right_bytes is None:
        raise FileNotFoundError(
            f"Neither diff target exists: {left_resolved}, {right_resolved}"
        )

    unified_diff = _compute_unified_diff(
        left_bytes, right_bytes, str(left_resolved), str(right_resolved)
    )
    detected = detect_editor_cmd(editor)
    if detected is None:
        return DiffViewResult(
            launched=False,
            editor=None,
            command=[],
            left_path=str(left_resolved),
            right_path=str(right_resolved),
            unified_diff=unified_diff,
        )

    editor_name, cmd_prefix = detected
    launch_left = (
        left_resolved
        if (dry_run or left_bytes is not None)
        else _materialize_missing_path(left_resolved)
    )
    launch_right = (
        right_resolved
        if (dry_run or right_bytes is not None)
        else _materialize_missing_path(right_resolved)
    )
    command = [*cmd_prefix, "--diff", str(launch_left), str(launch_right)]

    launched = False
    if not dry_run:
        try:
            subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
            )
            launched = True
        except OSError:
            launched = False

    return DiffViewResult(
        launched=launched,
        editor=editor_name,
        command=command,
        left_path=str(launch_left),
        right_path=str(launch_right),
        unified_diff=unified_diff,
    )


def _stage_file_path(
    resolved_repo: Path,
    entry_dir: Path,
    stage: str,
    rel_posix: str,
) -> Path:
    """Resolve a file path within a backup stage or working repository tree."""
    base_dir = resolved_repo if stage == "working" else (entry_dir / stage).resolve()
    candidate = (base_dir / rel_posix).resolve()
    try:
        candidate.relative_to(base_dir)
    except ValueError as exc:
        raise ValueError(f"Stage path resolves outside {stage}: {rel_posix}") from exc
    return candidate


def show_backup_diff(
    repo_path: Path,
    backup_id: str,
    left_stage: str = "original",
    right_stage: str = "after",
    editor: str | None = None,
    dry_run: bool = False,
    backup_dir: Path | None = None,
) -> list[DiffViewResult]:
    """Compare two backup stages (or working tree) for every file in a backup entry."""
    if left_stage not in _VALID_DIFF_STAGES:
        raise ValueError(f"Invalid left_stage: {left_stage!r}")
    if right_stage not in _VALID_DIFF_STAGES:
        raise ValueError(f"Invalid right_stage: {right_stage!r}")

    resolved_repo = Path(repo_path).resolve()
    backup_root = _resolve_backup_root(resolved_repo, backup_dir)
    entry_dir = _resolve_entry_dir(backup_root, backup_id)
    if not entry_dir.is_dir():
        raise FileNotFoundError(f"Backup directory not found: {entry_dir}")

    manifest = _load_manifest(entry_dir)
    raw_entries = manifest.get("files", [])
    if not isinstance(raw_entries, list):
        raise ValueError("Invalid MANIFEST.json files list")

    results: list[DiffViewResult] = []
    for item in raw_entries:
        if not isinstance(item, dict) or "path" not in item:
            raise ValueError("Invalid entry in MANIFEST.json")
        rel = _resolve_repo_file(resolved_repo, str(item["path"]))
        left_file = _stage_file_path(resolved_repo, entry_dir, left_stage, rel)
        right_file = _stage_file_path(resolved_repo, entry_dir, right_stage, rel)
        if not left_file.is_file() and not right_file.is_file():
            detected = detect_editor_cmd(editor)
            results.append(
                DiffViewResult(
                    launched=False,
                    editor=detected[0] if detected else None,
                    command=[],
                    left_path=str(left_file),
                    right_path=str(right_file),
                    unified_diff="",
                )
            )
            continue
        results.append(
            show_diff_in_editor(
                resolved_repo,
                left_file,
                right_file,
                editor=editor,
                dry_run=dry_run,
            )
        )
    return results
