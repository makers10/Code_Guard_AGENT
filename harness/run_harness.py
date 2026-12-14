"""Offline and optional live evaluation harness for ai-code-guard."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from ai_code_guard.backup import create_backup_record, restore_backup  # noqa: E402
from ai_code_guard.checks import analyze_complexity, run_repo_checks  # noqa: E402
from ai_code_guard.diff_collector import SKIP_DIRS, collect_diff  # noqa: E402
from ai_code_guard.diff_viewer import show_backup_diff  # noqa: E402
from ai_code_guard.reviewer import cross_check_review  # noqa: E402

_DEFAULT_CASES_DIR = Path(__file__).resolve().parent / "cases"


@dataclass
class CaseResult:
    """Structured evaluation outcome for a single harness fixture case."""

    name: str
    passed: bool
    checks_passed: bool
    helper_matches: list[str]
    complexity_flags: list[str]
    diff_viewed: bool
    reverted_cleanly: bool | None
    live_mode: str | None = None
    failures: list[str] = field(default_factory=list)


def _run_git(repo_dir: Path, args: list[str]) -> None:
    """Run a git command inside repo_dir, raising RuntimeError on failure."""
    proc = subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}"
        )


def _walk_non_skipped_files(root_dir: Path) -> set[str]:
    """Return relative POSIX paths under root_dir excluding git/cache/backup dirs."""
    rel_paths: set[str] = set()
    for current_root, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        current_path = Path(current_root)
        for fname in filenames:
            rel_paths.add((current_path / fname).relative_to(root_dir).as_posix())
    return rel_paths


def _verify_clean_revert(repo_dir: Path, original_dir: Path) -> tuple[bool, list[str]]:
    """Verify repo_dir matches original_dir cleanly and passes repository checks."""
    issues: list[str] = []
    expected_files = _walk_non_skipped_files(original_dir)
    actual_files = _walk_non_skipped_files(repo_dir)

    extra_files = sorted(actual_files - expected_files)
    missing_files = sorted(expected_files - actual_files)
    if extra_files:
        issues.append(f"Extra files left after revert: {extra_files}")
    if missing_files:
        issues.append(f"Missing baseline files after revert: {missing_files}")

    for rel in sorted(expected_files & actual_files):
        if (repo_dir / rel).read_bytes() != (original_dir / rel).read_bytes():
            issues.append(f"File content differs from baseline after revert: {rel}")

    post_revert_diff = collect_diff(repo_dir, target="working")
    if post_revert_diff.files:
        remaining = [item.path for item in post_revert_diff.files]
        issues.append(f"Working diff not clean after revert: {remaining}")

    post_revert_checks = run_repo_checks(repo_dir)
    if not post_revert_checks or not all(chk.passed for chk in post_revert_checks):
        issues.append("Repository checks failed after revert")

    return (len(issues) == 0), issues


def _check_expectations(
    expected: dict,
    checks_passed: bool,
    helper_symbols: list[str],
    complexity_flags: list[str],
) -> list[str]:
    """Compare observed pipeline signals against expected.json assertions."""
    failures: list[str] = []
    expected_checks_pass = bool(expected["expected_checks_pass"])
    if checks_passed != expected_checks_pass:
        failures.append(
            f"Expected checks_passed={expected_checks_pass}, got {checks_passed}"
        )

    expected_helpers = bool(expected["expected_helper_matches"])
    if bool(helper_symbols) != expected_helpers:
        failures.append(
            f"Expected helper_matches={expected_helpers}, got {helper_symbols}"
        )
    for req_symbol in expected.get("expected_helper_symbols", []):
        if req_symbol not in helper_symbols:
            failures.append(f"Expected helper symbol {req_symbol!r} not in {helper_symbols}")

    expected_complexity = bool(expected["expected_complexity_flags"])
    if bool(complexity_flags) != expected_complexity:
        failures.append(
            f"Expected complexity_flags={expected_complexity}, got {complexity_flags}"
        )
    for prefix in expected.get("expected_complexity_flag_prefixes", []):
        if not any(flag.startswith(prefix) for flag in complexity_flags):
            failures.append(
                f"Expected complexity flag starting with {prefix!r}, got {complexity_flags}"
            )
    return failures


def _init_fixture_repo(repo_dir: Path, original_dir: Path, edited_dir: Path) -> None:
    shutil.copytree(original_dir, repo_dir, dirs_exist_ok=True)
    _run_git(repo_dir, ["init"])
    _run_git(repo_dir, ["config", "core.autocrlf", "false"])
    _run_git(repo_dir, ["config", "user.email", "harness@example.com"])
    _run_git(repo_dir, ["config", "user.name", "Harness Runner"])
    _run_git(repo_dir, ["add", "-A"])
    _run_git(repo_dir, ["commit", "-m", "baseline"])
    shutil.copytree(edited_dir, repo_dir, dirs_exist_ok=True)


def _run_backup_and_diff_check(
    repo_dir: Path, case_name: str, changed_files: list[str]
) -> tuple[str | None, bool, list[str]]:
    if not changed_files:
        return None, False, ["collect_diff detected no changed files after applying ai_edited/"]
    backup_rec = create_backup_record(
        repo_dir,
        files=changed_files,
        summary=f"Harness evaluation for {case_name}",
        why="Automated harness verification",
        model_used="harness",
        phase="complete",
    )
    diff_views = show_backup_diff(
        repo_dir,
        backup_id=backup_rec.backup_id,
        left_stage="original",
        right_stage="after",
        dry_run=True,
    )
    diff_viewed = (
        len(diff_views) == len(changed_files)
        and any(bool(dv.unified_diff.strip()) for dv in diff_views)
        and all(not dv.launched for dv in diff_views)
    )
    issues = [] if diff_viewed else ["show_backup_diff(..., dry_run=True) did not produce expected diff"]
    return backup_rec.backup_id, diff_viewed, issues


def _evaluate_case(case_dir: Path, live: bool = False) -> CaseResult:
    """Materialize a fixture case in a temporary git repo and verify all expectations."""
    expected_path = case_dir / "expected.json"
    original_dir = case_dir / "original"
    edited_dir = case_dir / "ai_edited"
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    case_name = str(expected.get("name", case_dir.name))
    failures: list[str] = []

    with tempfile.TemporaryDirectory(
        prefix=f"ai-code-guard-harness-{case_name}-",
        ignore_cleanup_errors=True,
    ) as tmpdir:
        repo_dir = Path(tmpdir)
        _init_fixture_repo(repo_dir, original_dir, edited_dir)

        bundle = collect_diff(repo_dir, target="working")
        signals = analyze_complexity(repo_dir, bundle.files)
        checks = run_repo_checks(repo_dir)
        if not checks:
            failures.append("No repository check commands were detected")
        checks_passed = bool(checks) and all(chk.passed for chk in checks)

        helper_symbols = sorted({match.symbol for match in bundle.helper_matches})
        complexity_flags = [flag for sig in signals for flag in sig.flags]
        backup_id, diff_viewed, bd_issues = _run_backup_and_diff_check(
            repo_dir, case_name, [item.path for item in bundle.files]
        )
        failures.extend(bd_issues)
        failures.extend(
            _check_expectations(expected, checks_passed, helper_symbols, complexity_flags)
        )

        live_mode: str | None = None
        if live:
            cc_result = cross_check_review(
                repo_dir, target="working", context_notes=f"Evaluation harness case: {case_name}"
            )
            live_mode = cc_result.mode
            if not cc_result.inspection:
                failures.append("cross_check_review returned empty inspection")

        reverted_cleanly: bool | None = None
        if expected.get("revert_unnecessary", False):
            if backup_id is None:
                reverted_cleanly = False
                failures.append("Cannot test restore_backup without a backup_id")
            else:
                restore_res = restore_backup(
                    repo_dir, backup_id=backup_id, target_stage="original", safety_backup=True
                )
                if restore_res.safety_backup_id is None:
                    failures.append("restore_backup did not create a safety backup")
                reverted_cleanly, revert_issues = _verify_clean_revert(repo_dir, original_dir)
                failures.extend(revert_issues)

    return CaseResult(
        name=case_name,
        passed=(len(failures) == 0),
        checks_passed=checks_passed,
        helper_matches=helper_symbols,
        complexity_flags=complexity_flags,
        diff_viewed=diff_viewed,
        reverted_cleanly=reverted_cleanly,
        live_mode=live_mode,
        failures=failures,
    )


def run_all_cases(
    cases_dir: Path,
    live: bool = False,
    case_filter: str | None = None,
) -> list[CaseResult]:
    """Run all fixture cases under cases_dir (or a single filtered case) and return results."""
    resolved_dir = Path(cases_dir).resolve()
    if not resolved_dir.is_dir():
        raise FileNotFoundError(f"Cases directory not found: {resolved_dir}")

    case_dirs = sorted(
        p for p in resolved_dir.iterdir() if p.is_dir() and (p / "expected.json").is_file()
    )
    if case_filter:
        case_dirs = [p for p in case_dirs if p.name == case_filter]
        if not case_dirs:
            raise ValueError(f"No harness case matched --case {case_filter!r}")

    return [_evaluate_case(case_dir, live=live) for case_dir in case_dirs]


def _print_scorecard(results: list[CaseResult]) -> None:
    """Print a concise per-case evaluation scorecard to stdout."""
    print("ai-code-guard evaluation harness scorecard")
    print("-" * 72)
    for res in results:
        status = "PASS" if res.passed else "FAIL"
        revert_str = "-" if res.reverted_cleanly is None else str(res.reverted_cleanly)
        live_str = f" live={res.live_mode}" if res.live_mode is not None else ""
        print(
            f"[{status}] {res.name} | checks_passed={res.checks_passed} | "
            f"helpers={len(res.helper_matches)} | complexity_flags={len(res.complexity_flags)} | "
            f"diff_viewed={res.diff_viewed} | reverted={revert_str}{live_str}"
        )
        for failure in res.failures:
            print(f"       - {failure}")
    passed_count = sum(1 for res in results if res.passed)
    print("-" * 72)
    print(f"Summary: {passed_count}/{len(results)} cases passed")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for the ai-code-guard evaluation harness."""
    parser = argparse.ArgumentParser(
        prog="run_harness",
        description="Run ai-code-guard evaluation fixtures against temporary git repositories.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Also run cross_check_review against each case.",
    )
    parser.add_argument(
        "--case",
        dest="case_filter",
        default=None,
        help="Run only the named fixture directory under harness/cases/.",
    )
    parser.add_argument(
        "--cases-dir",
        type=Path,
        default=_DEFAULT_CASES_DIR,
        help="Path to the fixture cases directory.",
    )
    args = parser.parse_args(argv)

    try:
        results = run_all_cases(args.cases_dir, live=args.live, case_filter=args.case_filter)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    _print_scorecard(results)
    return 0 if results and all(res.passed for res in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
