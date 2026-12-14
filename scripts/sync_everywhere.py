"""Cross-tool always-on skill, rule, and MCP sync installer for ai-code-guard."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SKILL_DIR = REPO_ROOT / "skill"
SRC_DIR = REPO_ROOT / "src"

START_MARKER = "<!-- ai-code-guard:start -->"
END_MARKER = "<!-- ai-code-guard:end -->"

_ALWAYS_ON_GUIDANCE = """# AI Code Guard (Always-On)

- Search existing repo helpers before inventing new ones; prefer simple, direct implementations that handle all edge cases.
- Gather factual evidence first via `inspect_changes` (MCP) or `python -m ai_code_guard inspect --repo .` (CLI).
- Audit correctness (boundaries, nulls, errors, failing checks) and unnecessary AI complexity; prove every simplification with **Before**, **After**, and **Edge-Case Check**.
- Show visual line diffs in the editor via `show_diff_in_editor` (MCP) or `python -m ai_code_guard diff --repo .`.
- Preserve `original/` (`git HEAD` / pre-edit) and write **what changed and why** in `CHANGE_LOG.md` (`create_backup_record` / `backup`); cleanly remove unnecessary AI edits with `restore_backup` / `restore`.
- Call `cross_check_review` (Gemini / GPT / Claude) **only** when the user explicitly requests a cross-model second opinion or the repository explicitly opts in."""

_KIRO_STEERING_CONTENT = f"---\ninclusion: always\n---\n\n{_ALWAYS_ON_GUIDANCE}\n"
_CURSOR_RULE_CONTENT = (
    "---\n"
    "description: Always-on AI Code Guard correctness, anti-bloat, backup, and diff-check discipline\n"
    "globs:\n"
    "alwaysApply: true\n"
    "---\n\n"
    f"{_ALWAYS_ON_GUIDANCE}\n"
)
_DELIMITED_MARKDOWN_BLOCK = (
    f"{START_MARKER}\n"
    f"{_ALWAYS_ON_GUIDANCE.replace('# AI Code Guard (Always-On)', '## AI Code Guard (Always-On)', 1)}\n"
    f"{END_MARKER}"
)


@dataclass
class SyncAction:
    """Single planned or applied sync step."""

    kind: str
    target: str
    detail: str
    changed: bool = True


@dataclass
class SyncReport:
    """Summary of planned or applied sync actions."""

    dry_run: bool
    source_skill_dir: str
    actions: list[SyncAction] = field(default_factory=list)
    copied_targets: list[str] = field(default_factory=list)
    written_files: list[str] = field(default_factory=list)
    mcp_configs_updated: list[str] = field(default_factory=list)
    backups_created: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _record_action(
    report: SyncReport,
    kind: str,
    target: Path | str,
    detail: str,
    changed: bool = True,
) -> None:
    report.actions.append(SyncAction(kind=kind, target=str(target), detail=detail, changed=changed))


def _copy_skill_tree(
    source_skill_dir: Path,
    target_dir: Path,
    dry_run: bool,
    report: SyncReport,
) -> None:
    """Copy all files from source_skill_dir into target_dir if new or modified."""
    source_files = sorted(p for p in source_skill_dir.rglob("*") if p.is_file())
    changed_files: list[tuple[Path, bytes]] = []

    for src_file in source_files:
        dst_file = target_dir / src_file.relative_to(source_skill_dir)
        src_bytes = src_file.read_bytes()
        if not dst_file.exists() or dst_file.read_bytes() != src_bytes:
            changed_files.append((dst_file, src_bytes))

    if not changed_files:
        _record_action(report, "copy_skill", target_dir, "already up to date", changed=False)
        return

    if not dry_run:
        for dst_file, src_bytes in changed_files:
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            dst_file.write_bytes(src_bytes)

    report.copied_targets.append(str(target_dir))
    _record_action(report, "copy_skill", target_dir, f"synced {len(changed_files)} file(s)")


def _write_text_if_changed(
    target_path: Path,
    content: str,
    dry_run: bool,
    report: SyncReport,
) -> None:
    """Write UTF-8 text to target_path only when content differs."""
    if target_path.exists() and target_path.read_text(encoding="utf-8") == content:
        _record_action(report, "write_rule", target_path, "already up to date", changed=False)
        return

    if not dry_run:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(content, encoding="utf-8", newline="\n")

    report.written_files.append(str(target_path))
    _record_action(report, "write_rule", target_path, "wrote always-on rule/steering file")


def _upsert_delimited_section(
    md_path: Path,
    block: str,
    dry_run: bool,
    report: SyncReport,
) -> None:
    """Insert or update the delimited ai-code-guard section in a Markdown file."""
    existing: str | None = None
    if md_path.exists():
        existing = md_path.read_text(encoding="utf-8")
        start_idx = existing.find(START_MARKER)
        end_idx = existing.find(END_MARKER)
        if (start_idx == -1) != (end_idx == -1) or (start_idx != -1 and end_idx < start_idx):
            raise ValueError(f"Malformed ai-code-guard markers in {md_path}")
        if start_idx != -1:
            new_text = existing[:start_idx] + block + existing[end_idx + len(END_MARKER) :]
        else:
            stripped = existing.rstrip("\r\n")
            new_text = f"{stripped}\n\n{block}\n" if stripped else f"{block}\n"
    else:
        new_text = f"{block}\n"

    if existing == new_text:
        _record_action(report, "update_markdown", md_path, "already up to date", changed=False)
        return

    if not dry_run:
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(new_text, encoding="utf-8", newline="\n")

    report.written_files.append(str(md_path))
    _record_action(report, "update_markdown", md_path, "updated delimited ai-code-guard section")


def _next_backup_path(target_path: Path) -> Path:
    """Return a non-colliding timestamped .bak path next to target_path."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = target_path.with_name(f"{target_path.name}.bak.{stamp}")
    counter = 1
    while candidate.exists():
        candidate = target_path.with_name(f"{target_path.name}.bak.{stamp}.{counter}")
        counter += 1
    return candidate


def _load_mcp_json(mcp_path: Path) -> tuple[dict, dict]:
    """Read and validate existing MCP config JSON object and its mcpServers map."""
    raw_text = mcp_path.read_text(encoding="utf-8")
    if not raw_text.strip():
        return {}, {}
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in MCP config {mcp_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"MCP config root must be a JSON object: {mcp_path}")
    servers = data.get("mcpServers")
    if servers is None:
        return data, {}
    if not isinstance(servers, dict):
        raise ValueError(f"'mcpServers' must be a JSON object in {mcp_path}")
    return data, servers


def _merge_mcp_config(
    mcp_path: Path,
    src_dir: Path,
    dry_run: bool,
    report: SyncReport,
) -> None:
    """Safely back up and merge ai-code-guard into an MCP JSON config file."""
    desired_entry = {
        "command": sys.executable,
        "args": ["-m", "ai_code_guard", "mcp"],
        "env": {"PYTHONPATH": str(src_dir)},
    }
    existed = mcp_path.exists()
    data, servers = _load_mcp_json(mcp_path) if existed else ({}, {})

    if existed and servers.get("ai-code-guard") == desired_entry:
        _record_action(report, "merge_mcp", mcp_path, "already up to date", changed=False)
        return

    new_data = dict(data)
    new_data["mcpServers"] = {**servers, "ai-code-guard": desired_entry}

    if existed:
        backup_path = _next_backup_path(mcp_path)
        if not dry_run:
            shutil.copy2(mcp_path, backup_path)
        report.backups_created.append(str(backup_path))
        _record_action(report, "backup_file", backup_path, f"backup before updating {mcp_path.name}")

    if not dry_run:
        mcp_path.parent.mkdir(parents=True, exist_ok=True)
        mcp_path.write_text(json.dumps(new_data, indent=2) + "\n", encoding="utf-8", newline="\n")

    report.mcp_configs_updated.append(str(mcp_path))
    _record_action(report, "merge_mcp", mcp_path, "registered ai-code-guard MCP server")


def _only_our_cursor_rule(cursor_dir: Path) -> bool:
    """Return True if cursor_dir contains solely rules/ai-code-guard.mdc created by sync."""
    entries = list(cursor_dir.iterdir())
    if len(entries) != 1 or entries[0].name != "rules" or not entries[0].is_dir():
        return False
    rule_entries = list(entries[0].iterdir())
    return len(rule_entries) == 1 and rule_entries[0].name == "ai-code-guard.mdc"


def _should_merge_cursor_mcp(cursor_dir: Path) -> bool:
    """Return True if .cursor/mcp.json exists or .cursor/ pre-existed outside our rule."""
    if (cursor_dir / "mcp.json").exists():
        return True
    return cursor_dir.is_dir() and not _only_our_cursor_rule(cursor_dir)


def _sync_project_targets(
    skill_dir: Path,
    project_dir: Path,
    update_agents_md: bool,
    dry_run: bool,
    report: SyncReport,
) -> None:
    """Install project-scoped skills, Cursor rule, Kiro steering, and optional AGENTS.md block."""
    _copy_skill_tree(skill_dir, project_dir / ".agents" / "skills" / "ai-code-guard", dry_run, report)
    _write_text_if_changed(
        project_dir / ".cursor" / "rules" / "ai-code-guard.mdc",
        _CURSOR_RULE_CONTENT,
        dry_run,
        report,
    )
    _write_text_if_changed(
        project_dir / ".kiro" / "steering" / "ai-code-guard.md",
        _KIRO_STEERING_CONTENT,
        dry_run,
        report,
    )
    if update_agents_md:
        _upsert_delimited_section(
            project_dir / "AGENTS.md",
            _DELIMITED_MARKDOWN_BLOCK,
            dry_run,
            report,
        )


def _sync_optional_mcp(
    mcp_path: Path,
    should_sync: bool,
    dry_run: bool,
    report: SyncReport,
) -> None:
    """Merge an optional tool MCP config if present, otherwise record a clean skip."""
    if should_sync:
        _merge_mcp_config(mcp_path, SRC_DIR, dry_run, report)
        return
    report.skipped.append(str(mcp_path))
    _record_action(report, "skip", mcp_path, "directory not present", changed=False)


def _sync_mcp_targets(
    home_dir: Path,
    project_dir: Path | None,
    should_merge_cursor_mcp: bool,
    dry_run: bool,
    report: SyncReport,
) -> None:
    """Register ai-code-guard in Antigravity MCP config and any existing Kiro/Cursor MCP files."""
    _merge_mcp_config(home_dir / ".gemini" / "config" / "mcp_config.json", SRC_DIR, dry_run, report)
    kiro_mcp = home_dir / ".kiro" / "settings" / "mcp.json"
    _sync_optional_mcp(kiro_mcp, kiro_mcp.exists() or kiro_mcp.parent.is_dir(), dry_run, report)
    if project_dir is not None:
        _sync_optional_mcp(
            project_dir / ".cursor" / "mcp.json",
            should_merge_cursor_mcp,
            dry_run,
            report,
        )


def sync(
    home_dir: Path,
    project_dir: Path | None = None,
    with_mcp: bool = False,
    update_agents_md: bool = False,
    dry_run: bool = False,
    *,
    update_gemini_md: bool = False,
    skill_dir: Path | None = None,
) -> SyncReport:
    """Sync portable skill, always-on rules, and optional MCP entries across tools."""
    resolved_skill_dir = Path(skill_dir or DEFAULT_SKILL_DIR).resolve()
    if not (resolved_skill_dir / "SKILL.md").is_file():
        raise FileNotFoundError(f"Master SKILL.md not found in {resolved_skill_dir}")

    resolved_home = Path(home_dir).resolve()
    resolved_project = Path(project_dir).resolve() if project_dir is not None else None
    if resolved_project is not None and not resolved_project.exists():
        raise FileNotFoundError(f"Project directory does not exist: {resolved_project}")

    should_merge_cursor_mcp = (
        _should_merge_cursor_mcp(resolved_project / ".cursor")
        if resolved_project is not None
        else False
    )
    report = SyncReport(dry_run=dry_run, source_skill_dir=str(resolved_skill_dir))

    for target in (
        resolved_home / ".gemini" / "config" / "skills" / "ai-code-guard",
        resolved_home / ".agents" / "skills" / "ai-code-guard",
        resolved_home / ".kiro" / "skills" / "ai-code-guard",
        resolved_home / ".claude" / "skills" / "ai-code-guard",
    ):
        _copy_skill_tree(resolved_skill_dir, target, dry_run, report)

    _write_text_if_changed(
        resolved_home / ".kiro" / "steering" / "ai-code-guard.md",
        _KIRO_STEERING_CONTENT,
        dry_run,
        report,
    )
    if update_gemini_md:
        _upsert_delimited_section(
            resolved_home / ".gemini" / "config" / "GEMINI.md",
            _DELIMITED_MARKDOWN_BLOCK,
            dry_run,
            report,
        )
    if resolved_project is not None:
        _sync_project_targets(resolved_skill_dir, resolved_project, update_agents_md, dry_run, report)
    if with_mcp:
        _sync_mcp_targets(resolved_home, resolved_project, should_merge_cursor_mcp, dry_run, report)

    return report


def build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for sync_everywhere."""
    parser = argparse.ArgumentParser(
        prog="sync_everywhere",
        description="Install/update ai-code-guard skill, always-on rules, and optional MCP entries.",
    )
    parser.add_argument("--home", type=Path, default=None, help="Override home directory (default: ~)")
    parser.add_argument("--project", type=Path, default=None, help="Optional project directory to sync")
    parser.add_argument("--with-mcp", action="store_true", help="Register ai-code-guard MCP server")
    parser.add_argument(
        "--update-agents-md",
        action="store_true",
        help="Insert/update delimited ai-code-guard block in <project>/AGENTS.md",
    )
    parser.add_argument(
        "--update-gemini-md",
        action="store_true",
        help="Insert/update delimited ai-code-guard block in ~/.gemini/config/GEMINI.md",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show planned changes without writing")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for sync_everywhere."""
    args = build_parser().parse_args(argv)
    home_dir = args.home if args.home is not None else Path.home()
    report = sync(
        home_dir=home_dir,
        project_dir=args.project,
        with_mcp=args.with_mcp,
        update_agents_md=args.update_agents_md,
        dry_run=args.dry_run,
        update_gemini_md=args.update_gemini_md,
    )
    mode = "DRY-RUN" if report.dry_run else "APPLIED"
    print(f"AI Code Guard sync [{mode}] from {report.source_skill_dir}")
    for action in report.actions:
        marker = "-" if action.kind == "skip" else ("+" if action.changed else "=")
        print(f"  [{marker}] {action.kind}: {action.target} ({action.detail})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
