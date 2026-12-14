"""Dual-stage backup, plain-English change log, and unnecessary-edit restore engine."""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

_VALID_PHASES = frozenset({"before", "after", "complete"})
_VALID_STAGES = frozenset({"original", "pre_cleanup"})
_MAX_SLUG_LEN = 32
_PREVIEW_LINES = 8


@dataclass
class BackupRecord:
    """Metadata and artifact paths for a created backup entry."""

    backup_id: str
    backup_dir: str
    changelog_path: str
    patch_path: str
    files: list[str]


@dataclass
class RestoreResult:
    """Summary of files restored or removed during a backup restore."""

    backup_id: str
    restored_files: list[str]
    removed_untracked_files: list[str]
    safety_backup_id: str | None


def _run_git_text(repo_path: Path, args: list[str]) -> subprocess.CompletedProcess[str] | None:
    """Run a git command returning UTF-8 text, or None if git cannot be executed."""
    try:
        return subprocess.run(
            ["git", "-c", "core.quotePath=false", *args],
            cwd=repo_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return None


def _detect_git_state(repo_path: Path) -> tuple[bool, bool]:
    """Return (is_git_repo, has_head) for repo_path."""
    proc = _run_git_text(repo_path, ["rev-parse", "--is-inside-work-tree"])
    if proc is None or proc.returncode != 0 or proc.stdout.strip().lower() != "true":
        return False, False
    head_proc = _run_git_text(repo_path, ["rev-parse", "--verify", "HEAD"])
    return True, head_proc is not None and head_proc.returncode == 0


def _read_git_head_bytes(repo_path: Path, rel_posix: str) -> bytes | None:
    """Read raw bytes of rel_posix from git HEAD, or None if absent."""
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotePath=false", "show", f"HEAD:./{rel_posix}"],
            cwd=repo_path,
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _resolve_repo_file(resolved_repo: Path, raw_path: str) -> str:
    """Resolve raw_path and verify it stays strictly inside resolved_repo."""
    if not raw_path or not raw_path.strip():
        raise ValueError("Empty file path is not allowed")
    candidate = Path(raw_path)
    resolved = candidate.resolve() if candidate.is_absolute() else (resolved_repo / candidate).resolve()
    try:
        rel = resolved.relative_to(resolved_repo).as_posix()
    except ValueError as exc:
        raise ValueError(f"Path resolves outside repository: {raw_path}") from exc
    if not rel or rel == ".":
        raise ValueError(f"Invalid repository file path: {raw_path}")
    return rel


def _normalize_files(resolved_repo: Path, files: list[str]) -> list[str]:
    """Validate and deduplicate file paths relative to resolved_repo."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_path in files:
        rel = _resolve_repo_file(resolved_repo, raw_path)
        if rel not in seen:
            seen.add(rel)
            normalized.append(rel)
    return normalized


def _resolve_backup_root(resolved_repo: Path, backup_dir: Path | None) -> Path:
    """Resolve the backup root directory from argument, env var, or repo default."""
    if backup_dir is not None:
        candidate = Path(backup_dir)
    else:
        env_dir = os.environ.get("AI_CODE_GUARD_BACKUP_DIR", "").strip()
        candidate = Path(env_dir) if env_dir else (resolved_repo / ".review-backups")
    if not candidate.is_absolute():
        return (resolved_repo / candidate).resolve()
    return candidate.resolve()


def _validate_backup_id(backup_id: str) -> str:
    """Ensure backup_id is a single safe directory name without traversal characters."""
    if (
        not backup_id
        or not backup_id.strip()
        or "/" in backup_id
        or "\\" in backup_id
        or ":" in backup_id
        or "\x00" in backup_id
        or backup_id in (".", "..")
        or ".." in backup_id
    ):
        raise ValueError(f"Invalid backup_id: {backup_id!r}")
    return backup_id


def _resolve_entry_dir(backup_root: Path, backup_id: str) -> Path:
    """Resolve backup_id inside backup_root and verify containment."""
    clean_id = _validate_backup_id(backup_id)
    entry_dir = (backup_root / clean_id).resolve()
    try:
        rel = entry_dir.relative_to(backup_root)
    except ValueError as exc:
        raise ValueError(f"backup_id resolves outside backup directory: {backup_id}") from exc
    if rel == Path("."):
        raise ValueError(f"Invalid backup_id: {backup_id!r}")
    return entry_dir


def _slugify(text: str) -> str:
    """Build a short filesystem-safe slug from summary text."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not slug:
        return "backup"
    return slug[:_MAX_SLUG_LEN].strip("-") or "backup"


def _generate_backup_id(backup_root: Path, summary: str) -> str:
    """Generate a unique timestamped backup_id under backup_root."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = f"{stamp}_{_slugify(summary)}"
    candidate = base
    counter = 2
    while (backup_root / candidate).exists():
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


def _write_bytes(dest_root: Path, rel_posix: str, data: bytes) -> None:
    target = dest_root / rel_posix
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def _read_bytes_if_file(path: Path) -> bytes | None:
    if not path.is_file():
        return None
    return path.read_bytes()


def _decode_utf8_text(raw: bytes) -> str | None:
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _build_file_patch_and_stats(
    rel_posix: str,
    orig_bytes: bytes | None,
    after_bytes: bytes | None,
) -> tuple[str, dict[str, object]]:
    """Build unified diff text and line statistics for one file."""
    if orig_bytes is None and after_bytes is None:
        return "", {"status": "absent", "added": 0, "removed": 0, "binary": False}
    if orig_bytes == after_bytes:
        return "", {"status": "unchanged", "added": 0, "removed": 0, "binary": False}

    if orig_bytes is None:
        status = "added"
    elif after_bytes is None:
        status = "removed"
    else:
        status = "modified"

    orig_text = _decode_utf8_text(orig_bytes) if orig_bytes is not None else ""
    after_text = _decode_utf8_text(after_bytes) if after_bytes is not None else ""
    if orig_text is None or after_text is None:
        patch = (
            f"diff --git a/{rel_posix} b/{rel_posix}\n"
            f"Binary files a/{rel_posix} and b/{rel_posix} differ\n"
        )
        return patch, {"status": status, "added": 0, "removed": 0, "binary": True}

    fromfile = "/dev/null" if orig_bytes is None else f"a/{rel_posix}"
    tofile = "/dev/null" if after_bytes is None else f"b/{rel_posix}"
    diff_lines = list(
        difflib.unified_diff(
            orig_text.splitlines(keepends=True),
            after_text.splitlines(keepends=True),
            fromfile=fromfile,
            tofile=tofile,
        )
    )
    if not diff_lines:
        return "", {"status": "unchanged", "added": 0, "removed": 0, "binary": False}

    normalized: list[str] = []
    added = 0
    removed = 0
    for line in diff_lines:
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
        if line.endswith("\n"):
            normalized.append(line)
        else:
            normalized.append(f"{line}\n\\ No newline at end of file\n")

    return "".join(normalized), {
        "status": status,
        "added": added,
        "removed": removed,
        "binary": False,
    }


def _describe_previous_file(entry_dir: Path, file_entry: dict[str, object]) -> str:
    """Format a concise summary of the original baseline for CHANGE_LOG.md."""
    rel = str(file_entry["path"])
    if file_entry.get("newly_added"):
        return f"- `{rel}`: did not exist in original baseline (newly added untracked file)."
    orig_path = entry_dir / "original" / rel
    raw = _read_bytes_if_file(orig_path)
    if raw is None:
        return f"- `{rel}`: snapshot missing (`original/{rel}`)."
    source = str(file_entry.get("original_source", "working"))
    text = _decode_utf8_text(raw)
    if text is None:
        return f"- `{rel}` (`{source}`, `original/{rel}`): binary file ({len(raw)} bytes)."
    lines = text.splitlines()
    preview = " / ".join(line.strip() for line in lines[:_PREVIEW_LINES] if line.strip())
    if len(preview) > 140:
        preview = preview[:137] + "..."
    detail = f" — preview: `{preview}`" if preview else ""
    return f"- `{rel}` (`{source}`, `original/{rel}`, {len(lines)} lines){detail}"


def _write_changelog(
    entry_dir: Path,
    manifest: dict[str, object],
    file_stats: dict[str, dict[str, object]],
) -> Path:
    """Write structured plain-English CHANGE_LOG.md into entry_dir."""
    backup_id = str(manifest["backup_id"])
    timestamp = str(manifest["timestamp"])
    summary = str(manifest["summary"])
    why = str(manifest["why"])
    model_used = str(manifest["model_used"])
    file_entries: list[dict[str, object]] = list(manifest["files"])  # type: ignore[arg-type]

    previous_lines = [_describe_previous_file(entry_dir, item) for item in file_entries]
    if not previous_lines:
        previous_lines = ["- No files recorded."]

    change_lines: list[str] = [summary, ""]
    for item in file_entries:
        rel = str(item["path"])
        stats = file_stats.get(rel, {})
        status = stats.get("status", "unchanged")
        if stats.get("binary"):
            change_lines.append(f"- `{rel}`: {status} (binary file)")
        elif status == "unchanged":
            change_lines.append(f"- `{rel}`: unchanged vs. original")
        else:
            change_lines.append(
                f"- `{rel}`: {status} (+{stats.get('added', 0)} / -{stats.get('removed', 0)} lines)"
            )

    sections = [
        f"# Change Log — {backup_id}",
        "",
        f"- **Timestamp:** {timestamp}",
        f"- **Files:** {', '.join(str(item['path']) for item in file_entries) or '(none)'}",
        "",
        "## Previous Code (`original/`)",
        *previous_lines,
        "",
        "## What Changed",
        *change_lines,
        "",
        "## Why It Changed",
        why,
        "",
        "## Model/Reviewer",
        model_used,
        "",
        "## Restore Command",
        f"```bash\npython -m ai_code_guard restore {backup_id}\n```",
        "",
        f"To restore the pre-cleanup AI draft instead: `python -m ai_code_guard restore {backup_id} --stage pre_cleanup`",
        "",
    ]
    changelog_path = entry_dir / "CHANGE_LOG.md"
    changelog_path.write_text("\n".join(sections), encoding="utf-8")
    return changelog_path


def _sanitize_table_cell(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()


def _append_index(
    backup_root: Path,
    timestamp: str,
    backup_id: str,
    model_used: str,
    files: list[str],
    summary: str,
) -> None:
    """Append a single-line chronological entry to INDEX.md."""
    index_path = backup_root / "INDEX.md"
    backup_root.mkdir(parents=True, exist_ok=True)
    if not index_path.exists():
        header = (
            "# AI Code Guard Backup Index\n\n"
            "| Timestamp | Backup ID | Model | Files | Summary |\n"
            "|---|---|---|---|---|\n"
        )
        index_path.write_text(header, encoding="utf-8")

    row = (
        f"| {_sanitize_table_cell(timestamp)} "
        f"| {_sanitize_table_cell(backup_id)} "
        f"| {_sanitize_table_cell(model_used)} "
        f"| {_sanitize_table_cell(', '.join(files))} "
        f"| {_sanitize_table_cell(summary)} |\n"
    )
    with index_path.open("a", encoding="utf-8") as handle:
        handle.write(row)


def _build_git_head_or_new_entry(
    resolved_repo: Path,
    original_dir: Path,
    rel: str,
    existed_pre_cleanup: bool,
    use_git_head: bool,
) -> dict[str, object]:
    """Snapshot HEAD bytes to original_dir if tracked, else return a newly_added entry."""
    if use_git_head:
        head_bytes = _read_git_head_bytes(resolved_repo, rel)
        if head_bytes is not None:
            _write_bytes(original_dir, rel, head_bytes)
            return {
                "path": rel,
                "newly_added": False,
                "original_source": "git_head",
                "existed_pre_cleanup": existed_pre_cleanup,
            }
    return {
        "path": rel,
        "newly_added": True,
        "original_source": "none",
        "existed_pre_cleanup": existed_pre_cleanup,
    }


def _capture_before_stage(
    resolved_repo: Path,
    entry_dir: Path,
    rel_files: list[str],
    capture_git_head: bool,
) -> list[dict[str, object]]:
    """Capture original/ and pre_cleanup/ snapshots and return manifest file entries."""
    is_git_repo, has_head = _detect_git_state(resolved_repo)
    use_git_head = capture_git_head and is_git_repo and has_head

    original_dir = entry_dir / "original"
    pre_cleanup_dir = entry_dir / "pre_cleanup"
    original_dir.mkdir(parents=True, exist_ok=True)
    pre_cleanup_dir.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, object]] = []
    for rel in rel_files:
        working_bytes = _read_bytes_if_file(resolved_repo / rel)
        existed_pre_cleanup = working_bytes is not None
        if working_bytes is not None:
            _write_bytes(pre_cleanup_dir, rel, working_bytes)

        if use_git_head:
            entries.append(
                _build_git_head_or_new_entry(
                    resolved_repo,
                    original_dir,
                    rel,
                    existed_pre_cleanup=existed_pre_cleanup,
                    use_git_head=True,
                )
            )
        elif working_bytes is not None:
            _write_bytes(original_dir, rel, working_bytes)
            entries.append(
                {
                    "path": rel,
                    "newly_added": False,
                    "original_source": "working",
                    "existed_pre_cleanup": True,
                }
            )
        else:
            entries.append(
                _build_git_head_or_new_entry(
                    resolved_repo,
                    original_dir,
                    rel,
                    existed_pre_cleanup=False,
                    use_git_head=False,
                )
            )
    return entries


def _finalize_after_stage(
    resolved_repo: Path,
    backup_root: Path,
    entry_dir: Path,
    manifest: dict[str, object],
) -> tuple[Path, Path]:
    """Write after/ snapshots, change.patch, CHANGE_LOG.md, and append INDEX.md."""
    after_dir = entry_dir / "after"
    after_dir.mkdir(parents=True, exist_ok=True)

    file_entries: list[dict[str, object]] = list(manifest["files"])  # type: ignore[arg-type]
    patch_chunks: list[str] = []
    file_stats: dict[str, dict[str, object]] = {}

    for item in file_entries:
        rel = str(item["path"])
        after_bytes = _read_bytes_if_file(resolved_repo / rel)
        if after_bytes is not None:
            _write_bytes(after_dir, rel, after_bytes)
            item["after_status"] = "present"
        else:
            item["after_status"] = "reverted_to_original" if item.get("newly_added") else "missing"

        orig_bytes = (
            None
            if item.get("newly_added")
            else _read_bytes_if_file(entry_dir / "original" / rel)
        )
        chunk, stats = _build_file_patch_and_stats(rel, orig_bytes, after_bytes)
        if chunk:
            patch_chunks.append(chunk)
        file_stats[rel] = stats

    patch_path = entry_dir / "change.patch"
    patch_path.write_text("".join(patch_chunks), encoding="utf-8", newline="")

    changelog_path = _write_changelog(entry_dir, manifest, file_stats)
    _append_index(
        backup_root=backup_root,
        timestamp=str(manifest["timestamp"]),
        backup_id=str(manifest["backup_id"]),
        model_used=str(manifest["model_used"]),
        files=[str(item["path"]) for item in file_entries],
        summary=str(manifest["summary"]),
    )
    return changelog_path, patch_path


def _load_manifest(entry_dir: Path) -> dict[str, object]:
    """Load and validate MANIFEST.json from a backup entry directory."""
    manifest_path = entry_dir / "MANIFEST.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Backup manifest not found: {manifest_path}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _complete_after_phase(
    resolved_repo: Path,
    backup_root: Path,
    rel_files: list[str],
    summary: str,
    why: str,
    model_used: str,
    timestamp: str,
    backup_id: str | None,
) -> BackupRecord:
    if backup_id is None:
        raise ValueError("backup_id is required when phase='after'")
    entry_dir = _resolve_entry_dir(backup_root, backup_id)
    if not entry_dir.is_dir():
        raise FileNotFoundError(f"Backup directory not found: {entry_dir}")
    manifest = _load_manifest(entry_dir)
    existing_paths = {str(item["path"]) for item in manifest.get("files", [])}  # type: ignore[union-attr]
    manifest_files: list[dict[str, object]] = list(manifest.get("files", []))  # type: ignore[arg-type]
    missing_paths = [rel for rel in rel_files if rel not in existing_paths]
    if missing_paths:
        use_git_head = False
        if manifest.get("capture_git_head"):
            is_git_repo, has_head = _detect_git_state(resolved_repo)
            use_git_head = is_git_repo and has_head
        original_dir = entry_dir / "original"
        for rel in missing_paths:
            manifest_files.append(
                _build_git_head_or_new_entry(
                    resolved_repo,
                    original_dir,
                    rel,
                    existed_pre_cleanup=False,
                    use_git_head=use_git_head,
                )
            )
    manifest["files"] = manifest_files
    manifest["summary"] = summary
    manifest["why"] = why
    manifest["model_used"] = model_used
    manifest["timestamp"] = timestamp
    manifest["phase"] = "complete"
    changelog_path, patch_path = _finalize_after_stage(
        resolved_repo, backup_root, entry_dir, manifest
    )
    (entry_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return BackupRecord(
        backup_id=str(manifest["backup_id"]),
        backup_dir=str(entry_dir),
        changelog_path=str(changelog_path),
        patch_path=str(patch_path),
        files=[str(item["path"]) for item in manifest_files],
    )


def create_backup_record(
    repo_path: Path,
    files: list[str],
    summary: str,
    why: str,
    model_used: str = "local",
    phase: str = "complete",
    capture_git_head: bool = True,
    backup_id: str | None = None,
    backup_dir: Path | None = None,
) -> BackupRecord:
    """Create or complete a dual-stage backup entry with patch, CHANGE_LOG.md, and INDEX.md."""
    if phase not in _VALID_PHASES:
        raise ValueError(f"Invalid backup phase: {phase!r}")

    resolved_repo = Path(repo_path).resolve()
    rel_files = _normalize_files(resolved_repo, files)
    backup_root = _resolve_backup_root(resolved_repo, backup_dir)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if phase == "after":
        return _complete_after_phase(
            resolved_repo, backup_root, rel_files, summary, why, model_used, timestamp, backup_id
        )

    backup_root.mkdir(parents=True, exist_ok=True)
    if backup_id is not None:
        entry_dir = _resolve_entry_dir(backup_root, backup_id)
        if entry_dir.exists():
            raise ValueError(f"Backup already exists: {backup_id}")
        resolved_id = backup_id
    else:
        resolved_id = _generate_backup_id(backup_root, summary)
        entry_dir = _resolve_entry_dir(backup_root, resolved_id)

    entry_dir.mkdir(parents=True, exist_ok=False)
    manifest_files = _capture_before_stage(
        resolved_repo, entry_dir, rel_files, capture_git_head=capture_git_head
    )
    manifest: dict[str, object] = {
        "backup_id": resolved_id,
        "timestamp": timestamp,
        "summary": summary,
        "why": why,
        "model_used": model_used,
        "phase": phase,
        "capture_git_head": capture_git_head,
        "files": manifest_files,
    }

    changelog_path = entry_dir / "CHANGE_LOG.md"
    patch_path = entry_dir / "change.patch"
    if phase == "complete":
        changelog_path, patch_path = _finalize_after_stage(
            resolved_repo, backup_root, entry_dir, manifest
        )

    (entry_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return BackupRecord(
        backup_id=resolved_id,
        backup_dir=str(entry_dir),
        changelog_path=str(changelog_path),
        patch_path=str(patch_path),
        files=rel_files,
    )


def _apply_restore_entries(
    resolved_repo: Path,
    entry_dir: Path,
    validated_entries: list[tuple[str, dict[str, object]]],
    target_stage: str,
) -> tuple[list[str], list[str]]:
    restored_files: list[str] = []
    removed_untracked_files: list[str] = []
    for rel, item in validated_entries:
        dest = resolved_repo / rel
        if target_stage == "original":
            if item.get("newly_added"):
                if dest.is_file() or dest.is_symlink():
                    dest.unlink()
                    removed_untracked_files.append(rel)
                continue
            src = entry_dir / "original" / rel
            if src.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(src.read_bytes())
                restored_files.append(rel)
        else:
            src = entry_dir / "pre_cleanup" / rel
            if src.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(src.read_bytes())
                restored_files.append(rel)
            elif item.get("existed_pre_cleanup") is False and (
                dest.is_file() or dest.is_symlink()
            ):
                dest.unlink()
                removed_untracked_files.append(rel)
    return restored_files, removed_untracked_files


def restore_backup(
    repo_path: Path,
    backup_id: str,
    target_stage: str = "original",
    safety_backup: bool = True,
    backup_dir: Path | None = None,
) -> RestoreResult:
    """Restore saved files from target_stage and remove unnecessary newly added files."""
    if target_stage not in _VALID_STAGES:
        raise ValueError(f"Invalid target_stage: {target_stage!r}")

    resolved_repo = Path(repo_path).resolve()
    backup_root = _resolve_backup_root(resolved_repo, backup_dir)
    entry_dir = _resolve_entry_dir(backup_root, backup_id)
    if not entry_dir.is_dir():
        raise FileNotFoundError(f"Backup directory not found: {entry_dir}")

    manifest = _load_manifest(entry_dir)
    raw_entries = manifest.get("files", [])
    if not isinstance(raw_entries, list):
        raise ValueError("Invalid MANIFEST.json files list")

    validated_entries: list[tuple[str, dict[str, object]]] = []
    for item in raw_entries:
        if not isinstance(item, dict) or "path" not in item:
            raise ValueError("Invalid entry in MANIFEST.json")
        validated_entries.append((_resolve_repo_file(resolved_repo, str(item["path"])), item))

    safety_backup_id: str | None = None
    if safety_backup:
        existing_on_disk = [
            rel for rel, _ in validated_entries if (resolved_repo / rel).is_file()
        ]
        safety_rec = create_backup_record(
            resolved_repo,
            existing_on_disk,
            summary=f"Safety backup before restoring {backup_id} ({target_stage})",
            why="Preserve current working files prior to backup restore",
            model_used="local",
            phase="complete",
            capture_git_head=False,
            backup_dir=backup_root,
        )
        safety_backup_id = safety_rec.backup_id

    restored_files, removed_untracked_files = _apply_restore_entries(
        resolved_repo, entry_dir, validated_entries, target_stage
    )
    return RestoreResult(
        backup_id=backup_id,
        restored_files=restored_files,
        removed_untracked_files=removed_untracked_files,
        safety_backup_id=safety_backup_id,
    )


def list_backups(repo_path: Path, backup_dir: Path | None = None) -> list[dict]:
    """Return metadata records for all backups under backup_dir (newest first)."""
    resolved_repo = Path(repo_path).resolve()
    backup_root = _resolve_backup_root(resolved_repo, backup_dir)
    if not backup_root.is_dir():
        return []

    records: list[dict] = []
    for child in backup_root.iterdir():
        if not child.is_dir():
            continue
        manifest_path = child / "MANIFEST.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        files = [
            str(item["path"])
            for item in manifest.get("files", [])
            if isinstance(item, dict) and "path" in item
        ]
        records.append(
            {
                "backup_id": str(manifest.get("backup_id", child.name)),
                "timestamp": str(manifest.get("timestamp", "")),
                "summary": str(manifest.get("summary", "")),
                "why": str(manifest.get("why", "")),
                "model_used": str(manifest.get("model_used", "")),
                "phase": str(manifest.get("phase", "")),
                "files": files,
                "backup_dir": str(child),
                "changelog_path": str(child / "CHANGE_LOG.md"),
                "patch_path": str(child / "change.patch"),
                "has_changelog": (child / "CHANGE_LOG.md").is_file(),
                "has_patch": (child / "change.patch").is_file(),
            }
        )

    records.sort(key=lambda r: (r["timestamp"], r["backup_id"]), reverse=True)
    return records
