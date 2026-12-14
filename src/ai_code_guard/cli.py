"""Command-line interface for ai-code-guard."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, TextIO

from ai_code_guard.backup import create_backup_record, list_backups, restore_backup
from ai_code_guard.mcp_server import ensure_utf8_stream, run_diff_view, run_stdio_server
from ai_code_guard.reviewer import cross_check_review, inspect_changes


def _add_common_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo",
        default=argparse.SUPPRESS,
        help="Repository path (default: .)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output",
    )


def _add_inspect_and_review_parsers(subparsers: argparse._SubParsersAction) -> None:
    p_inspect = subparsers.add_parser(
        "inspect",
        help="Collect diff, helper matches, complexity signals, and repo checks",
    )
    _add_common_flags(p_inspect)
    p_inspect.add_argument("--target", default="working", help="Git diff target (default: working)")
    p_inspect.add_argument("--files", nargs="+", default=None, help="Optional subset of file paths")
    p_inspect.add_argument("--no-checks", action="store_true", help="Skip repository test/lint checks")
    p_inspect.add_argument("--check-cmd", default=None, help="Explicit check command override")

    p_review = subparsers.add_parser(
        "review",
        help="Run local inspection plus optional multi-model cross-check review",
    )
    _add_common_flags(p_review)
    p_review.add_argument("--target", default="working", help="Git diff target (default: working)")
    p_review.add_argument(
        "--models",
        nargs="+",
        default=None,
        help="Provider/model specs (e.g. gemini openai anthropic:claude-3-5-sonnet)",
    )
    p_review.add_argument("--context", dest="context_notes", default="", help="Optional review context notes")
    p_review.add_argument("--no-checks", action="store_true", help="Skip repository checks")
    p_review.add_argument("--no-redact", action="store_true", help="Disable secret redaction in prompts")


def _add_backup_and_restore_parsers(subparsers: argparse._SubParsersAction) -> None:
    p_backup = subparsers.add_parser(
        "backup",
        help="Create/complete a dual-stage backup entry or list existing backups",
    )
    _add_common_flags(p_backup)
    p_backup.add_argument("--list", action="store_true", help="List existing backups")
    p_backup.add_argument("--files", nargs="+", default=None, help="Files to include in the backup")
    p_backup.add_argument("--summary", default=None, help="Plain-English change summary")
    p_backup.add_argument("--why", default=None, help="Plain-English reason for the change")
    p_backup.add_argument("--model", dest="model_used", default="local", help="Model attribution")
    p_backup.add_argument(
        "--phase",
        choices=["before", "after", "complete"],
        default="complete",
        help="Backup stage phase (default: complete)",
    )
    p_backup.add_argument("--no-git-head", action="store_true", help="Skip reading original bytes from git HEAD")
    p_backup.add_argument("--backup-id", default=None, help="Explicit backup ID")
    p_backup.add_argument("--backup-dir", default=None, help="Custom backup root directory")

    p_backups = subparsers.add_parser("backups", help="List existing backup records")
    _add_common_flags(p_backups)
    p_backups.add_argument("--backup-dir", default=None, help="Custom backup root directory")

    p_restore = subparsers.add_parser("restore", help="Restore files from a backup entry")
    _add_common_flags(p_restore)
    p_restore.add_argument("backup_id", nargs="?", default=None, help="Backup ID to restore")
    p_restore.add_argument("--backup-id", dest="backup_id_opt", default=None, help="Backup ID to restore")
    p_restore.add_argument(
        "--stage",
        dest="target_stage",
        choices=["original", "pre_cleanup"],
        default="original",
        help="Stage to restore (default: original)",
    )
    p_restore.add_argument("--no-safety-backup", action="store_true", help="Skip creating a pre-restore safety backup")
    p_restore.add_argument("--backup-dir", default=None, help="Custom backup root directory")


def _add_diff_and_mcp_parsers(subparsers: argparse._SubParsersAction) -> None:
    p_diff = subparsers.add_parser("diff", help="View unified diff or launch editor diff view")
    _add_common_flags(p_diff)
    p_diff.add_argument("--backup-id", default=None, help="Backup ID to diff")
    p_diff.add_argument(
        "--left-stage",
        choices=["original", "pre_cleanup", "after", "working"],
        default="original",
        help="Left backup stage (default: original)",
    )
    p_diff.add_argument(
        "--right-stage",
        choices=["original", "pre_cleanup", "after", "working"],
        default="after",
        help="Right backup stage (default: after)",
    )
    p_diff.add_argument("--left", "--left-path", dest="left_path", default=None, help="Left file path")
    p_diff.add_argument("--right", "--right-path", dest="right_path", default=None, help="Right file path")
    p_diff.add_argument("--editor", default=None, help="Preferred editor command")
    p_diff.add_argument("--dry-run", action="store_true", help="Compute diff and command without launching editor")
    p_diff.add_argument("--backup-dir", default=None, help="Custom backup root directory")

    p_mcp = subparsers.add_parser("mcp", help="Run the line-delimited JSON-RPC 2.0 MCP stdio server")
    p_mcp.add_argument("--repo", default=argparse.SUPPRESS, help="Default repository path")


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="ai-code-guard",
        description="Local diff/helper/check inspector, dual-stage backups, multi-model reviewer, and MCP server.",
    )
    parser.add_argument("--repo", default=".", help="Repository path (default: .)")
    parser.add_argument("--json", action="store_true", default=False, help="Emit machine-readable JSON output")

    subparsers = parser.add_subparsers(dest="command", required=True)
    _add_inspect_and_review_parsers(subparsers)
    _add_backup_and_restore_parsers(subparsers)
    _add_diff_and_mcp_parsers(subparsers)
    return parser


def _parse_models_arg(raw_models: list[str] | None) -> list[str] | None:
    if raw_models is None:
        return None
    parsed: list[str] = []
    for item in raw_models:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                parsed.append(cleaned)
    return parsed


def _safe_print(text: str = "", *, end: str = "\n", file: TextIO | None = None) -> None:
    """Write text to stream, replacing unencodable characters if stream is non-UTF-8."""
    target = sys.stdout if file is None else file
    try:
        print(text, end=end, file=target)
    except UnicodeEncodeError:
        encoding = getattr(target, "encoding", None) or "ascii"
        safe_text = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(safe_text, end=end, file=target)


def _emit_json(payload: Any) -> None:
    _safe_print(json.dumps(payload, indent=2))


def _print_inspect_human(data: dict[str, Any]) -> None:
    _safe_print(f"Repository: {data['repo_path']} (target: {data['target']})")
    _safe_print(f"Changed files ({len(data['files'])}):")
    for item in data["files"]:
        _safe_print(f"  - [{item['status']}] {item['path']}")
    _safe_print(f"Helper matches ({len(data['helper_matches'])}):")
    for match in data["helper_matches"]:
        _safe_print(f"  - {match['symbol']} in {match['existing_file']}:{match['line']}")
    _safe_print(f"Complexity signals ({len(data['complexity_signals'])}):")
    for sig in data["complexity_signals"]:
        flags = ", ".join(sig["flags"]) if sig["flags"] else "ok"
        _safe_print(f"  - {sig['path']}: delta={sig['line_delta']} flags=[{flags}]")
    _safe_print(f"Checks ({len(data['checks'])}):")
    for chk in data["checks"]:
        status = "PASS" if chk["passed"] else "FAIL"
        _safe_print(f"  - [{status}] {chk['command']} (exit={chk['exit_code']})")


def _print_review_human(data: dict[str, Any]) -> None:
    _safe_print(f"Review mode: {data['mode']}")
    if data.get("host_instructions"):
        _safe_print(f"Instructions: {data['host_instructions']}")
    for res in data.get("provider_results", []):
        _safe_print(f"\n[{res['provider']} / {res['model']}] status={res['status']}")
        if res.get("error"):
            _safe_print(f"Error: {res['error']}")
        if res.get("content"):
            _safe_print(res["content"])


def _print_backup_list_human(records: list[dict[str, Any]]) -> None:
    if not records:
        _safe_print("No backups found.")
        return
    for rec in records:
        _safe_print(f"{rec['backup_id']}  {rec['timestamp']}  [{rec['phase']}]  {rec['summary']}")


def _print_diff_human(data: dict[str, Any]) -> None:
    items = data["results"] if "results" in data else [data]
    for item in items:
        if item.get("launched"):
            _safe_print(f"Launched {item['editor']}: {' '.join(item['command'])}")
        if item.get("unified_diff"):
            _safe_print(item["unified_diff"], end="" if item["unified_diff"].endswith("\n") else "\n")
        else:
            _safe_print(f"No differences: {item['left_path']} vs {item['right_path']}")


def _resolve_restore_backup_id(args: argparse.Namespace) -> str:
    pos_id = args.backup_id
    opt_id = args.backup_id_opt
    if pos_id and opt_id and pos_id != opt_id:
        raise ValueError("Conflicting positional backup_id and --backup-id arguments")
    resolved = opt_id or pos_id
    if not resolved or not resolved.strip():
        raise ValueError("backup_id is required for restore")
    return resolved.strip()


def _cmd_backup(args: argparse.Namespace, repo: Path, as_json: bool) -> int:
    backup_dir = Path(args.backup_dir) if args.backup_dir else None
    if args.command == "backups" or args.list:
        records = list_backups(repo, backup_dir=backup_dir)
        _emit_json(records) if as_json else _print_backup_list_human(records)
        return 0
    if not args.summary or not args.why:
        _safe_print(
            "Error: --summary and --why are required when creating a backup.",
            file=sys.stderr,
        )
        return 2
    if args.files is None and args.phase != "after":
        _safe_print("Error: --files is required when creating a backup.", file=sys.stderr)
        return 2
    record = create_backup_record(
        repo_path=repo,
        files=args.files or [],
        summary=args.summary,
        why=args.why,
        model_used=args.model_used,
        phase=args.phase,
        capture_git_head=not args.no_git_head,
        backup_id=args.backup_id,
        backup_dir=backup_dir,
    )
    if as_json:
        _emit_json(asdict(record))
    else:
        _safe_print(f"Backup created: {record.backup_id}")
        _safe_print(f"  dir: {record.backup_dir}")
        _safe_print(f"  changelog: {record.changelog_path}")
        _safe_print(f"  patch: {record.patch_path}")
    return 0


def _cmd_restore(args: argparse.Namespace, repo: Path, as_json: bool) -> int:
    backup_id = _resolve_restore_backup_id(args)
    backup_dir = Path(args.backup_dir) if args.backup_dir else None
    result = restore_backup(
        repo_path=repo,
        backup_id=backup_id,
        target_stage=args.target_stage,
        safety_backup=not args.no_safety_backup,
        backup_dir=backup_dir,
    )
    if as_json:
        _emit_json(asdict(result))
    else:
        _safe_print(f"Restored backup: {result.backup_id}")
        _safe_print(f"  restored files: {result.restored_files}")
        _safe_print(f"  removed untracked files: {result.removed_untracked_files}")
        if result.safety_backup_id:
            _safe_print(f"  safety backup: {result.safety_backup_id}")
    return 0


def _dispatch(args: argparse.Namespace) -> int:
    repo = Path(args.repo)
    as_json = bool(getattr(args, "json", False))

    if args.command == "mcp":
        return run_stdio_server(default_repo_path=repo)
    if args.command == "inspect":
        data = inspect_changes(
            repo_path=repo,
            target=args.target,
            files=args.files,
            run_checks=not args.no_checks,
            check_cmd=args.check_cmd,
        )
        _emit_json(data) if as_json else _print_inspect_human(data)
        return 0
    if args.command == "review":
        result = cross_check_review(
            repo_path=repo,
            target=args.target,
            models=_parse_models_arg(args.models),
            context_notes=args.context_notes,
            run_checks=not args.no_checks,
            do_redact=not args.no_redact,
        )
        data = asdict(result)
        _emit_json(data) if as_json else _print_review_human(data)
        return 0
    if args.command in ("backup", "backups"):
        return _cmd_backup(args, repo, as_json)
    if args.command == "restore":
        return _cmd_restore(args, repo, as_json)
    if args.command == "diff":
        backup_dir = Path(args.backup_dir) if args.backup_dir else None
        data = run_diff_view(
            repo_path=repo,
            left_path=args.left_path,
            right_path=args.right_path,
            backup_id=args.backup_id,
            left_stage=args.left_stage,
            right_stage=args.right_stage,
            editor=args.editor,
            dry_run=args.dry_run,
            backup_dir=backup_dir,
        )
        _emit_json(data) if as_json else _print_diff_human(data)
        return 0

    _safe_print(f"Unknown command: {args.command}", file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ai-code-guard."""
    ensure_utf8_stream(sys.stdout)
    ensure_utf8_stream(sys.stderr)
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1

    try:
        return _dispatch(args)
    except (ValueError, FileNotFoundError, OSError) as exc:
        _safe_print(f"Error: {exc}", file=sys.stderr)
        return 1
