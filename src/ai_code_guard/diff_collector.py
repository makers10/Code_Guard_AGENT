"""Local git diff and repository helper-duplication collector."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

SKIP_DIRS = frozenset(
    {
        ".git",
        ".review-backups",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".venv",
        "venv",
    }
)

_MAX_SNIPPET_LEN = 200
_MAX_HELPER_SCAN_BYTES = 1_048_576
_CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".cs",
        ".rb",
        ".php",
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hpp",
        ".swift",
        ".scala",
        ".sh",
        ".bash",
        ".ps1",
        ".sql",
        ".lua",
    }
)

_SYMBOL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\b"),
    re.compile(
        r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)\b"
    ),
    re.compile(
        r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][A-Za-z0-9_$]*)\b"
    ),
    re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*="),
)


@dataclass
class DiffFile:
    """Represents a single changed or inspected file."""

    path: str
    status: str
    added_lines: list[str]
    removed_lines: list[str]
    patch: str
    is_untracked: bool


@dataclass
class HelperMatch:
    """Represents an existing repository symbol matching a newly added symbol."""

    symbol: str
    existing_file: str
    line: int
    snippet: str


@dataclass
class DiffBundle:
    """Structured output of diff collection and helper search."""

    repo_path: str
    target: str
    is_git_repo: bool
    has_head: bool
    files: list[DiffFile]
    helper_matches: list[HelperMatch]
    raw_patch: str


def _run_git(repo_path: Path, args: list[str]) -> subprocess.CompletedProcess[str] | None:
    """Run a git command in repo_path with UTF-8 decoding, returning None if git is unavailable."""
    try:
        return subprocess.run(
            [
                "git",
                "-c",
                "core.quotePath=false",
                "-c",
                "diff.noprefix=false",
                "-c",
                "diff.mnemonicPrefix=false",
                *args,
            ],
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
    proc = _run_git(repo_path, ["rev-parse", "--is-inside-work-tree"])
    if proc is None or proc.returncode != 0 or proc.stdout.strip().lower() != "true":
        return False, False
    head_proc = _run_git(repo_path, ["rev-parse", "--verify", "HEAD"])
    has_head = head_proc is not None and head_proc.returncode == 0
    return True, has_head


def _read_text_if_not_binary(file_path: Path) -> str | None:
    """Read a UTF-8 text file, returning None for missing, directory, or binary files."""
    if not file_path.is_file():
        return None
    try:
        raw = file_path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _is_skipped_rel_path(rel_posix: str) -> bool:
    """Return True if any directory component of rel_posix is in SKIP_DIRS."""
    parts = rel_posix.split("/")
    return any(part in SKIP_DIRS for part in parts[:-1])


def _normalize_rel_paths(repo_path: Path, files: list[str]) -> list[str]:
    """Normalize explicit file paths relative to repo_path, dropping paths outside repo_path."""
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_item in files:
        candidate = Path(raw_item)
        resolved = candidate.resolve() if candidate.is_absolute() else (repo_path / candidate).resolve()
        try:
            rel = resolved.relative_to(repo_path).as_posix()
        except ValueError:
            continue
        if rel not in seen:
            seen.add(rel)
            normalized.append(rel)
    return normalized


def _synthesize_file_diff(
    rel_path: str,
    content: str,
    status: str = "A",
    is_untracked: bool = True,
) -> DiffFile:
    """Build a DiffFile and unified patch for an untracked or non-git file."""
    lines = content.splitlines()
    patch_lines = [
        f"diff --git a/{rel_path} b/{rel_path}",
        "new file mode 100644",
        "--- /dev/null",
        f"+++ b/{rel_path}",
        f"@@ -0,0 +1,{len(lines)} @@",
        *[f"+{line}" for line in lines],
    ]
    return DiffFile(
        path=rel_path,
        status=status,
        added_lines=lines,
        removed_lines=[],
        patch="\n".join(patch_lines),
        is_untracked=is_untracked,
    )


def _extract_path_from_diff_header(header_line: str) -> str:
    """Fallback parser for `diff --git a/<p> b/<p>` when ---/+++ lines are absent."""
    rest = header_line[len("diff --git ") :]
    marker = " b/"
    idx = rest.find(marker)
    while idx != -1:
        left = rest[:idx]
        right = rest[idx + len(marker) :]
        if left.startswith("a/") and left[2:] == right:
            return right
        idx = rest.find(marker, idx + 1)
    parts = rest.split(" b/", 1)
    if len(parts) == 2:
        return parts[1]
    return rest


def _is_code_file(rel_posix: str) -> bool:
    """Return True if rel_posix has a recognized source-code file extension."""
    return Path(rel_posix).suffix.lower() in _CODE_EXTENSIONS


def _parse_chunk_header_line(
    line: str,
    status: str,
    old_path: str | None,
    new_path: str | None,
) -> tuple[bool, str, str | None, str | None, bool]:
    """Parse one pre-hunk git diff header line; returns (is_binary, status, old, new, in_hunk)."""
    if line.startswith("Binary files ") or line == "GIT binary patch":
        return True, status, old_path, new_path, False
    if line.startswith("new file mode "):
        return False, "A", old_path, new_path, False
    if line.startswith("deleted file mode "):
        return False, "D", old_path, new_path, False
    if line.startswith("rename from "):
        return False, "R", line[len("rename from ") :], new_path, False
    if line.startswith("rename to "):
        return False, "R", old_path, line[len("rename to ") :], False
    if line.startswith("--- "):
        raw_old = line[4:]
        if raw_old == "/dev/null":
            return False, "A", old_path, new_path, False
        if raw_old.startswith("a/"):
            return False, status, raw_old[2:], new_path, False
    elif line.startswith("+++ "):
        raw_new = line[4:]
        if raw_new == "/dev/null":
            return False, "D", old_path, new_path, False
        if raw_new.startswith("b/"):
            return False, status, old_path, raw_new[2:], False
    elif line.startswith("@@ "):
        return False, status, old_path, new_path, True
    return False, status, old_path, new_path, False


def _parse_single_diff_chunk(chunk: str) -> DiffFile | None:
    """Parse one `diff --git ...` chunk into a DiffFile, returning None for binary files."""
    lines = chunk.splitlines()
    if not lines:
        return None

    status = "M"
    old_path: str | None = None
    new_path: str | None = None
    added_lines: list[str] = []
    removed_lines: list[str] = []
    in_hunk = False

    for line in lines[1:]:
        if not in_hunk:
            is_binary, status, old_path, new_path, in_hunk = _parse_chunk_header_line(
                line, status, old_path, new_path
            )
            if is_binary:
                return None
            continue
        if line.startswith("@@ "):
            continue
        if line.startswith("+"):
            added_lines.append(line[1:])
        elif line.startswith("-"):
            removed_lines.append(line[1:])

    rel_path = new_path or old_path or _extract_path_from_diff_header(lines[0])
    return DiffFile(
        path=rel_path,
        status=status,
        added_lines=added_lines,
        removed_lines=removed_lines,
        patch=chunk,
        is_untracked=False,
    )


def _parse_git_diff(raw_patch: str) -> list[DiffFile]:
    """Parse full `git diff` output into non-binary DiffFile records."""
    if not raw_patch.strip():
        return []

    chunks: list[str] = []
    current: list[str] = []
    for line in raw_patch.splitlines():
        if line.startswith("diff --git "):
            if current:
                chunks.append("\n".join(current))
                current = []
        current.append(line)
    if current:
        chunks.append("\n".join(current))

    parsed: list[DiffFile] = []
    for chunk in chunks:
        if not chunk.startswith("diff --git "):
            continue
        diff_file = _parse_single_diff_chunk(chunk)
        if diff_file is not None:
            parsed.append(diff_file)
    return parsed


def _walk_repo_files(repo_path: Path) -> list[str]:
    """Return sorted relative POSIX paths in repo_path while skipping SKIP_DIRS."""
    rel_paths: list[str] = []
    for root, dirnames, filenames in os.walk(repo_path):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        root_path = Path(root)
        for fname in sorted(filenames):
            rel = (root_path / fname).relative_to(repo_path).as_posix()
            rel_paths.append(rel)
    return rel_paths


def _collect_files_directly(
    repo_path: Path,
    rel_paths: list[str] | None,
    status: str = "A",
    is_untracked: bool = True,
) -> list[DiffFile]:
    """Collect text files directly from disk, skipping binary files."""
    candidates = rel_paths if rel_paths is not None else _walk_repo_files(repo_path)
    collected: list[DiffFile] = []
    for rel in candidates:
        if _is_skipped_rel_path(rel):
            continue
        content = _read_text_if_not_binary(repo_path / rel)
        if content is None:
            continue
        collected.append(
            _synthesize_file_diff(rel, content, status=status, is_untracked=is_untracked)
        )
    return collected


def _collect_untracked_git_files(
    repo_path: Path,
    filter_paths: list[str] | None,
) -> list[DiffFile]:
    """Collect untracked non-ignored files from a git working tree."""
    args = ["ls-files", "--others", "--exclude-standard", "-z"]
    if filter_paths:
        args.extend(["--", *filter_paths])
    proc = _run_git(repo_path, args)
    if proc is None or proc.returncode != 0 or not proc.stdout:
        return []
    rel_paths = [p for p in proc.stdout.split("\0") if p]
    return _collect_files_directly(repo_path, rel_paths, status="A", is_untracked=True)


def _collect_zero_commit_git_files(
    repo_path: Path,
    target: str,
    filter_paths: list[str] | None,
) -> list[DiffFile]:
    """Collect changed/untracked files in a git repo with no HEAD commit."""
    if filter_paths is not None and not filter_paths:
        return []
    args = ["status", "--porcelain", "-z", "-uall"]
    if filter_paths:
        args.extend(["--", *filter_paths])
    else:
        args.extend(["--", "."])
    proc = _run_git(repo_path, args)
    if proc is None or proc.returncode != 0:
        return _collect_files_directly(repo_path, filter_paths, status="A", is_untracked=True)

    prefix_proc = _run_git(repo_path, ["rev-parse", "--show-prefix"])
    prefix = (
        prefix_proc.stdout.rstrip("\r\n")
        if prefix_proc is not None and prefix_proc.returncode == 0
        else ""
    )

    collected: list[DiffFile] = []
    for entry in proc.stdout.split("\0"):
        if len(entry) < 4:
            continue
        xy = entry[:2]
        rel = entry[3:]
        if prefix:
            if not rel.startswith(prefix):
                continue
            rel = rel[len(prefix) :]
        if not rel or _is_skipped_rel_path(rel):
            continue
        if target == "staged" and xy[0] in (" ", "?"):
            continue
        content = _read_text_if_not_binary(repo_path / rel)
        if content is None:
            continue
        is_untracked = xy == "??"
        collected.append(
            _synthesize_file_diff(rel, content, status="A", is_untracked=is_untracked)
        )
    return collected


def _extract_symbol_from_line(line: str) -> str | None:
    """Extract a function, class, or const symbol name from a single line of code."""
    for pattern in _SYMBOL_PATTERNS:
        match = pattern.match(line)
        if match:
            symbol = match.group(1)
            if symbol.startswith("__") and symbol.endswith("__"):
                return None
            return symbol
    return None


def _extract_added_symbols(diff_files: list[DiffFile]) -> dict[str, set[str]]:
    """Map each newly added symbol name in code files to the diff file paths where it was added."""
    symbols: dict[str, set[str]] = {}
    for diff_file in diff_files:
        if not _is_code_file(diff_file.path):
            continue
        for line in diff_file.added_lines:
            symbol = _extract_symbol_from_line(line)
            if symbol:
                symbols.setdefault(symbol, set()).add(diff_file.path)
    return symbols


def _normalize_symbol_name(name: str) -> str:
    return name.replace("_", "").lower()


def _find_helper_matches(repo_path: Path, diff_files: list[DiffFile]) -> list[HelperMatch]:
    """Search existing repository files for definitions matching newly added symbols."""
    added_symbols = _extract_added_symbols(diff_files)
    if not added_symbols:
        return []

    normalized_index: dict[str, list[str]] = {}
    for sym in added_symbols:
        normalized_index.setdefault(_normalize_symbol_name(sym), []).append(sym)

    matches: list[HelperMatch] = []
    seen: set[tuple[str, str, int]] = set()

    for rel in _walk_repo_files(repo_path):
        if not _is_code_file(rel):
            continue
        file_path = repo_path / rel
        try:
            if file_path.stat().st_size > _MAX_HELPER_SCAN_BYTES:
                continue
        except OSError:
            continue
        content = _read_text_if_not_binary(file_path)
        if content is None:
            continue
        for line_no, line in enumerate(content.splitlines(), start=1):
            defined_symbol = _extract_symbol_from_line(line)
            if not defined_symbol:
                continue

            matched_added: list[str] = []
            if defined_symbol in added_symbols:
                matched_added.append(defined_symbol)
            elif len(defined_symbol) >= 5:
                norm = _normalize_symbol_name(defined_symbol)
                for candidate in normalized_index.get(norm, []):
                    if candidate != defined_symbol:
                        matched_added.append(candidate)

            for sym in matched_added:
                # Skip matching the exact file that introduced the symbol.
                if rel in added_symbols[sym]:
                    continue
                key = (sym, rel, line_no)
                if key in seen:
                    continue
                seen.add(key)
                matches.append(
                    HelperMatch(
                        symbol=sym,
                        existing_file=rel,
                        line=line_no,
                        snippet=line.strip()[:_MAX_SNIPPET_LEN],
                    )
                )

    return matches


def _collect_head_git_diffs(
    resolved_repo: Path,
    target: str,
    filter_paths: list[str] | None,
) -> tuple[list[DiffFile], list[str]]:
    """Collect tracked diffs and untracked working-tree files for a repo with HEAD."""
    if target == "working":
        diff_args = ["diff", "--no-color", "--relative", "-U3", "HEAD"]
    elif target == "staged":
        diff_args = ["diff", "--no-color", "--relative", "-U3", "--cached"]
    else:
        diff_args = ["diff", "--no-color", "--relative", "-U3", target]

    if filter_paths is not None:
        proc = _run_git(resolved_repo, [*diff_args, "--", *filter_paths]) if filter_paths else None
    else:
        proc = _run_git(resolved_repo, diff_args)

    diff_files: list[DiffFile] = []
    patch_sections: list[str] = []
    if proc is not None and proc.returncode == 0 and proc.stdout:
        parsed_git = _parse_git_diff(proc.stdout)
        diff_files.extend(parsed_git)
        patch_sections.extend(item.patch for item in parsed_git if item.patch)

    if target == "working" and (filter_paths is None or len(filter_paths) > 0):
        existing_paths = {df.path for df in diff_files}
        for item in _collect_untracked_git_files(resolved_repo, filter_paths):
            if item.path not in existing_paths:
                diff_files.append(item)
                if item.patch:
                    patch_sections.append(item.patch)
    return diff_files, patch_sections


def collect_diff(
    repo_path: Path,
    target: str = "working",
    files: list[str] | None = None,
) -> DiffBundle:
    """Collect diffs/files and matching existing repository helpers for repo_path."""
    if target.startswith("-"):
        raise ValueError(f"Invalid diff target: {target!r}")
    resolved_repo = Path(repo_path).resolve()
    is_git_repo, has_head = _detect_git_state(resolved_repo)
    filter_paths = _normalize_rel_paths(resolved_repo, files) if files is not None else None

    if is_git_repo and has_head:
        diff_files, patch_sections = _collect_head_git_diffs(resolved_repo, target, filter_paths)
    elif is_git_repo:
        diff_files = _collect_zero_commit_git_files(resolved_repo, target, filter_paths)
        patch_sections = [df.patch for df in diff_files if df.patch]
    else:
        diff_files = _collect_files_directly(
            resolved_repo, filter_paths, status="A", is_untracked=True
        )
        patch_sections = [df.patch for df in diff_files if df.patch]

    helper_matches = _find_helper_matches(resolved_repo, diff_files)
    return DiffBundle(
        repo_path=str(resolved_repo),
        target=target,
        is_git_repo=is_git_repo,
        has_head=has_head,
        files=diff_files,
        helper_matches=helper_matches,
        raw_patch="\n".join(patch_sections),
    )
