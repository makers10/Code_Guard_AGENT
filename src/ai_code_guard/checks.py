"""Deterministic code complexity signals and repository check runner."""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from ai_code_guard.diff_collector import DiffBundle, DiffFile

_MAX_OUTPUT_CHARS = 4000
_DUPLICATE_WINDOW = 4

_MAX_FUNCTION_LINES_THRESHOLD = 50
_MAX_NESTING_THRESHOLD = 4
_MAX_PARAMS_THRESHOLD = 5
_DUPLICATE_LINES_THRESHOLD = 4

_BRACE_EXTENSIONS = frozenset(
    {
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".mjs",
        ".cjs",
        ".java",
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hpp",
        ".cs",
        ".go",
        ".rs",
        ".php",
        ".swift",
        ".kt",
        ".kts",
        ".scala",
    }
)

_CONTROL_FLOW_NODES = (
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
)

_TRY_NODES: tuple[type[ast.AST], ...] = (
    (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)
)

_PAREN_SIG_PATTERNS: tuple[tuple[re.Pattern[str], str | None], ...] = (
    (
        re.compile(
            r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*[A-Za-z_$][\w$]*\s*(?:<[^>{}()]*>)?\s*\("
        ),
        r"^\s*(?::[^{\n]+)?(?:\{|$)",
    ),
    (
        re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?[A-Za-z_][\w]*\s*\("),
        None,
    ),
    (
        re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+[A-Za-z_][\w]*\s*(?:<[^>{}()]*>)?\s*\("),
        None,
    ),
    (
        re.compile(
            r"^\s*(?!(?:return|throw|else|case|new)\b)"
            r"(?:(?:public|private|protected|internal|static|async|final|override|virtual|inline)\s+)*"
            r"[A-Za-z_][\w<>\[\],\s]*\s+"
            r"(?!(?:if|for|while|switch|catch|else|return|throw|new)\b)"
            r"[A-Za-z_][\w]*\s*\("
        ),
        r"^\s*(?::[^{\n]+)?(?:\{|const\b|override\b|noexcept\b|$)",
    ),
    (
        re.compile(
            r"^\s*(?:async\s+)?(?!(?:if|for|while|switch|catch|else|return|throw|new)\b)"
            r"[A-Za-z_$][\w$]*\s*\("
        ),
        r"^\s*(?::[^{\n]+)?\{",
    ),
)

_SINGLE_ARROW_PATTERN = re.compile(
    r"(?:^|[=(\s,])(?:async\s+)?([A-Za-z_$][\w$]*)\s*=>\s*(?:\{|$)"
)
_ARROW_REST_PATTERN = re.compile(r"^\s*(?::[^{\n]+)?=>\s*(?:\{|$)")


@dataclass
class ComplexitySignal:
    """Deterministic complexity metrics and warning flags for a single changed file."""

    path: str
    line_delta: int
    max_function_lines: int
    max_nesting: int
    max_params: int
    duplicate_lines: int
    flags: list[str]


@dataclass
class CheckResult:
    """Structured result of running a repository test, lint, or typecheck command."""

    command: str
    exit_code: int
    passed: bool
    timed_out: bool
    output: str


def _read_repo_text(resolved_repo: Path, rel_path: str) -> str | None:
    """Read a UTF-8 text file inside resolved_repo, skipping missing, outside, or binary files."""
    candidate = (resolved_repo / rel_path).resolve()
    try:
        candidate.relative_to(resolved_repo)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    try:
        raw = candidate.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _count_duplicate_block_lines(lines: list[str], window: int = _DUPLICATE_WINDOW) -> int:
    """Count lines belonging to repeated non-empty consecutive blocks of `window` lines."""
    normalized = [line.strip() for line in lines if line.strip()]
    if len(normalized) < window * 2:
        return 0

    first_seen: dict[tuple[str, ...], int] = {}
    dup_indices: set[int] = set()
    for idx in range(len(normalized) - window + 1):
        block = tuple(normalized[idx : idx + window])
        first = first_seen.get(block)
        if first is None:
            first_seen[block] = idx
        elif idx >= first + window:
            dup_indices.update(range(idx, idx + window))
    return len(dup_indices)


def _analyze_python_ast(source: str, filename: str) -> tuple[int, int, int] | None:
    """Return (max_function_lines, max_nesting, max_params) via Python AST, or None on SyntaxError."""
    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError:
        return None

    max_func_lines = 0
    max_nesting = 0
    max_params = 0

    def visit_stmts(stmts: list[ast.stmt], depth: int) -> None:
        nonlocal max_func_lines, max_nesting, max_params
        for node in stmts:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                func_lines = (
                    (node.end_lineno - node.lineno + 1)
                    if node.end_lineno is not None
                    else 1
                )
                max_func_lines = max(max_func_lines, func_lines)
                params = (
                    len(node.args.posonlyargs)
                    + len(node.args.args)
                    + len(node.args.kwonlyargs)
                    + (1 if node.args.vararg else 0)
                    + (1 if node.args.kwarg else 0)
                )
                max_params = max(max_params, params)
                visit_stmts(node.body, 0)
            elif isinstance(node, ast.ClassDef):
                visit_stmts(node.body, depth)
            elif isinstance(node, ast.If):
                next_depth = depth + 1
                max_nesting = max(max_nesting, next_depth)
                visit_stmts(node.body, next_depth)
                if (
                    len(node.orelse) == 1
                    and isinstance(node.orelse[0], ast.If)
                    and node.orelse[0].col_offset == node.col_offset
                ):
                    visit_stmts(node.orelse, depth)
                elif node.orelse:
                    visit_stmts(node.orelse, next_depth)
            elif isinstance(node, _CONTROL_FLOW_NODES):
                next_depth = depth + 1
                max_nesting = max(max_nesting, next_depth)
                visit_stmts(node.body, next_depth)
                orelse = getattr(node, "orelse", None)
                if orelse:
                    visit_stmts(orelse, next_depth)
            elif isinstance(node, _TRY_NODES):
                next_depth = depth + 1
                max_nesting = max(max_nesting, next_depth)
                visit_stmts(node.body, next_depth)
                for handler in node.handlers:
                    visit_stmts(handler.body, next_depth)
                if node.orelse:
                    visit_stmts(node.orelse, next_depth)
                if node.finalbody:
                    visit_stmts(node.finalbody, next_depth)
            elif hasattr(ast, "Match") and isinstance(node, ast.Match):
                next_depth = depth + 1
                max_nesting = max(max_nesting, next_depth)
                for case in node.cases:
                    visit_stmts(case.body, next_depth)

    visit_stmts(tree.body, 0)
    return max_func_lines, max_nesting, max_params


def _count_param_list(raw_params: str) -> int:
    """Count top-level comma-separated parameters in a function parameter list."""
    stripped = raw_params.strip()
    if not stripped:
        return 0
    count = 1
    paren_depth = 0
    angle_depth = 0
    bracket_depth = 0
    brace_depth = 0
    in_quote: str | None = None
    escaped = False

    for ch in stripped:
        if escaped:
            escaped = False
            continue
        if in_quote is not None:
            if ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ('"', "'", "`"):
            in_quote = ch
        elif ch == "(":
            paren_depth += 1
        elif ch == ")" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "<":
            angle_depth += 1
        elif ch == ">" and angle_depth > 0:
            angle_depth -= 1
        elif ch == "[":
            bracket_depth += 1
        elif ch == "]" and bracket_depth > 0:
            bracket_depth -= 1
        elif ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
        elif (
            ch == ","
            and paren_depth == 0
            and angle_depth == 0
            and bracket_depth == 0
            and brace_depth == 0
        ):
            count += 1
    return count


def _strip_comments_from_line(line: str, in_block_comment: bool) -> tuple[str, bool]:
    """Strip // and /* ... */ comments from a line while preserving string literals."""
    out: list[str] = []
    i = 0
    n = len(line)
    in_quote: str | None = None
    escaped = False

    while i < n:
        ch = line[i]
        nxt = line[i + 1] if i + 1 < n else ""

        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                out.append(" ")
                i += 2
                continue
            i += 1
            continue

        if in_quote is not None:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            i += 1
            continue

        if ch == "/" and nxt == "/":
            break
        if ch == "/" and nxt == "*":
            in_block_comment = True
            out.append(" ")
            i += 2
            continue
        if ch in ('"', "'", "`"):
            in_quote = ch
        out.append(ch)
        i += 1

    return "".join(out), in_block_comment


def _extract_balanced_parens(text: str, open_idx: int) -> tuple[str, str] | None:
    """Given text[open_idx] == '(', return (inside, rest_after_close) or None if unbalanced."""
    depth = 0
    in_quote: str | None = None
    escaped = False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if in_quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ('"', "'", "`"):
            in_quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : idx], text[idx + 1 :]
    return None


def _extract_generic_params(code_line: str) -> int | None:
    """Return parameter count if comment-stripped code_line resembles a function signature."""
    for pattern, rest_pattern in _PAREN_SIG_PATTERNS:
        match = pattern.match(code_line)
        if not match:
            continue
        open_idx = match.end() - 1
        extracted = _extract_balanced_parens(code_line, open_idx)
        if extracted is None:
            continue
        inside, rest = extracted
        if rest_pattern is None or re.match(rest_pattern, rest):
            return _count_param_list(inside)

    if "=>" in code_line:
        if _SINGLE_ARROW_PATTERN.search(code_line):
            return 1
        for idx, ch in enumerate(code_line):
            if ch == "(":
                extracted = _extract_balanced_parens(code_line, idx)
                if extracted is not None:
                    inside, rest = extracted
                    if _ARROW_REST_PATTERN.match(rest):
                        return _count_param_list(inside)
    return None


def _analyze_brace_code(lines: list[str]) -> tuple[int, int, int, bool]:
    """Analyze brace-delimited code returning (max_func_lines, max_nesting, max_params, saw_braces)."""
    brace_depth = 0
    max_outside_depth = 0
    max_func_lines = 0
    max_func_nesting = 0
    max_params = 0
    saw_braces = False
    in_block_comment = False
    func_stack: list[tuple[int, int, int]] = []  # (start_line, body_depth, max_depth_seen)
    pending_func_start: int | None = None

    for line_no, line in enumerate(lines, start=1):
        code_line, in_block_comment = _strip_comments_from_line(line, in_block_comment)
        sig_params = _extract_generic_params(code_line)
        if sig_params is not None:
            max_params = max(max_params, sig_params)
            pending_func_start = line_no

        in_quote: str | None = None
        escaped = False
        for ch in code_line:
            if in_quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
                continue

            if ch in ('"', "'", "`"):
                in_quote = ch
                continue

            if ch == "{":
                saw_braces = True
                brace_depth += 1
                if pending_func_start is not None:
                    func_stack.append((pending_func_start, brace_depth, brace_depth))
                    pending_func_start = None
                elif func_stack:
                    start_ln, body_depth, peak = func_stack[-1]
                    if brace_depth > peak:
                        func_stack[-1] = (start_ln, body_depth, brace_depth)
                else:
                    max_outside_depth = max(max_outside_depth, brace_depth)
            elif ch == ";":
                pending_func_start = None
            elif ch == "}":
                saw_braces = True
                if brace_depth > 0:
                    brace_depth -= 1
                while func_stack and brace_depth < func_stack[-1][1]:
                    start_ln, body_depth, peak = func_stack.pop()
                    max_func_lines = max(max_func_lines, line_no - start_ln + 1)
                    max_func_nesting = max(max_func_nesting, peak - body_depth)

    for start_ln, body_depth, peak in func_stack:
        max_func_lines = max(max_func_lines, len(lines) - start_ln + 1)
        max_func_nesting = max(max_func_nesting, peak - body_depth)

    max_nesting = max(max_func_nesting, max_outside_depth)
    return max_func_lines, max_nesting, max_params, saw_braces


def _analyze_indentation_code(lines: list[str]) -> tuple[int, int, int]:
    """Fallback indentation-based complexity estimation returning (max_func_lines, max_nesting, max_params)."""
    indents: list[int] = []
    for line in lines:
        if not line.strip():
            continue
        expanded = line.expandtabs(4)
        indent = len(expanded) - len(expanded.lstrip(" "))
        if indent > 0:
            indents.append(indent)

    if not indents:
        return 0, 0, 0
    unit = min(indents)
    if unit < 2:
        unit = 4
    max_nesting = max(indent // unit for indent in indents)
    return 0, max_nesting, 0


def _build_flags(
    max_function_lines: int,
    max_nesting: int,
    max_params: int,
    duplicate_lines: int,
) -> list[str]:
    """Generate human-readable complexity flags for threshold breaches."""
    flags: list[str] = []
    if max_function_lines > _MAX_FUNCTION_LINES_THRESHOLD:
        flags.append(f"long_function ({max_function_lines} > {_MAX_FUNCTION_LINES_THRESHOLD})")
    if max_nesting >= _MAX_NESTING_THRESHOLD:
        flags.append(f"deep_nesting ({max_nesting} >= {_MAX_NESTING_THRESHOLD})")
    if max_params > _MAX_PARAMS_THRESHOLD:
        flags.append(f"too_many_params ({max_params} > {_MAX_PARAMS_THRESHOLD})")
    if duplicate_lines >= _DUPLICATE_LINES_THRESHOLD:
        flags.append(f"duplicate_blocks ({duplicate_lines} duplicate lines)")
    return flags


def analyze_complexity(
    repo_path: Path,
    files: list[DiffFile] | DiffBundle,
) -> list[ComplexitySignal]:
    """Compute structural complexity signals and threshold flags for changed text files."""
    resolved_repo = Path(repo_path).resolve()
    diff_files = files.files if isinstance(files, DiffBundle) else files
    signals: list[ComplexitySignal] = []

    for diff_file in diff_files:
        if diff_file.status == "D":
            continue
        content = _read_repo_text(resolved_repo, diff_file.path)
        if content is None:
            continue

        lines = content.splitlines()
        line_delta = len(diff_file.added_lines) - len(diff_file.removed_lines)
        duplicate_lines = _count_duplicate_block_lines(lines)
        suffix = Path(diff_file.path).suffix.lower()

        max_func_lines = 0
        max_nesting = 0
        max_params = 0

        if suffix == ".py":
            ast_result = _analyze_python_ast(content, diff_file.path)
            if ast_result is not None:
                max_func_lines, max_nesting, max_params = ast_result
            else:
                max_func_lines, max_nesting, max_params = _analyze_indentation_code(lines)
        elif suffix in _BRACE_EXTENSIONS:
            max_func_lines, max_nesting, max_params, saw_braces = _analyze_brace_code(lines)
            if not saw_braces:
                _, max_nesting, _ = _analyze_indentation_code(lines)
        else:
            max_func_lines, max_nesting, max_params = _analyze_indentation_code(lines)

        flags = _build_flags(max_func_lines, max_nesting, max_params, duplicate_lines)
        signals.append(
            ComplexitySignal(
                path=diff_file.path,
                line_delta=line_delta,
                max_function_lines=max_func_lines,
                max_nesting=max_nesting,
                max_params=max_params,
                duplicate_lines=duplicate_lines,
                flags=flags,
            )
        )

    return signals


def _truncate_output(text: str, limit: int = _MAX_OUTPUT_CHARS) -> str:
    """Truncate command output to at most `limit` characters."""
    if len(text) <= limit:
        return text
    suffix = "\n... [truncated]"
    if limit <= len(suffix):
        return text[:limit]
    return text[: limit - len(suffix)] + suffix


def _coerce_output(value: str | bytes | None) -> str:
    """Normalize subprocess stdout/stderr (str, bytes, or None) to UTF-8 text."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _combine_streams(stdout: str | bytes | None, stderr: str | bytes | None) -> str:
    """Combine stdout and stderr into a single truncated string."""
    out = _coerce_output(stdout).strip()
    err = _coerce_output(stderr).strip()
    if out and err:
        combined = f"{out}\n{err}"
    else:
        combined = out or err
    return _truncate_output(combined)


def _split_command(cmd: str) -> list[str]:
    """Split a command string into argv tokens safely on Windows and POSIX."""
    if os.name == "nt":
        raw_tokens = shlex.split(cmd, posix=False)
        tokens: list[str] = []
        for tok in raw_tokens:
            if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in ('"', "'"):
                tokens.append(tok[1:-1])
            else:
                tokens.append(tok)
        return tokens
    return shlex.split(cmd, posix=True)


def _detect_python_test_command(repo_path: Path) -> tuple[str, list[str]] | None:
    """Return an auto-detected Python test runner command tuple, or None if no tests found."""
    tests_dir = repo_path / "tests"
    has_tests_dir = tests_dir.is_dir() and any(p.is_file() for p in tests_dir.rglob("*.py"))
    has_top_level_tests = any(
        any(repo_path.glob(pattern)) for pattern in ("test_*.py", "*_test.py")
    )
    if not has_tests_dir and not has_top_level_tests:
        return None
    if has_tests_dir and not (tests_dir / "__init__.py").is_file() and not has_top_level_tests:
        return (
            "python -m unittest discover -s tests",
            [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        )
    return ("python -m unittest", [sys.executable, "-m", "unittest"])


def _read_text_safe(path: Path) -> str:
    """Read UTF-8 text from path, returning empty string if missing or unreadable."""
    if not path.is_file():
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _find_tsc_executable(repo_path: Path) -> str | None:
    """Find local node_modules tsc or PATH tsc executable."""
    local_names = ("tsc.cmd", "tsc") if os.name == "nt" else ("tsc",)
    for name in local_names:
        local_tsc = repo_path / "node_modules" / ".bin" / name
        if local_tsc.is_file():
            return str(local_tsc)
    return shutil.which("tsc")


def _detect_check_commands(repo_path: Path) -> list[tuple[str, list[str]]]:
    """Auto-detect available test, typecheck, and lint commands for repo_path."""
    if not repo_path.is_dir():
        return []

    commands: list[tuple[str, list[str]]] = []
    pyproject_text = _read_text_safe(repo_path / "pyproject.toml")

    uses_pytest = (repo_path / "pytest.ini").is_file() or "[tool.pytest" in pyproject_text
    if uses_pytest and (pytest_exe := shutil.which("pytest")):
        commands.append(("pytest", [pytest_exe]))
    elif unittest_cmd := _detect_python_test_command(repo_path):
        commands.append(unittest_cmd)

    uses_ruff = (
        (repo_path / "ruff.toml").is_file()
        or (repo_path / ".ruff.toml").is_file()
        or "[tool.ruff" in pyproject_text
    )
    if uses_ruff and (ruff_exe := shutil.which("ruff")):
        commands.append(("ruff check .", [ruff_exe, "check", "."]))

    package_json = repo_path / "package.json"
    if package_json.is_file():
        try:
            pkg = json.loads(package_json.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            pkg = None
        if isinstance(pkg, dict):
            scripts = pkg.get("scripts")
            if isinstance(scripts, dict):
                test_script = scripts.get("test")
                if isinstance(test_script, str) and "no test specified" not in test_script:
                    if (repo_path / "pnpm-lock.yaml").is_file() and (pnpm_exe := shutil.which("pnpm")):
                        commands.append(("pnpm test", [pnpm_exe, "test"]))
                    elif npm_exe := shutil.which("npm"):
                        commands.append(("npm test", [npm_exe, "test"]))

        if (repo_path / "tsconfig.json").is_file() and (tsc_exe := _find_tsc_executable(repo_path)):
            commands.append(("tsc --noEmit", [tsc_exe, "--noEmit"]))

    return commands


def _execute_check(
    repo_path: Path,
    display_cmd: str,
    exec_args: list[str],
    timeout_sec: int,
) -> CheckResult:
    """Run one check command and wrap output, errors, and timeouts into CheckResult."""
    try:
        proc = subprocess.run(
            exec_args,
            cwd=repo_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        return CheckResult(
            command=display_cmd,
            exit_code=proc.returncode,
            passed=(proc.returncode == 0),
            timed_out=False,
            output=_combine_streams(proc.stdout, proc.stderr),
        )
    except subprocess.TimeoutExpired as exc:
        output = _combine_streams(exc.stdout, exc.stderr)
        if not output:
            output = f"Command timed out after {timeout_sec}s"
        return CheckResult(
            command=display_cmd,
            exit_code=-1,
            passed=False,
            timed_out=True,
            output=output,
        )
    except FileNotFoundError as exc:
        return CheckResult(
            command=display_cmd,
            exit_code=127,
            passed=False,
            timed_out=False,
            output=_truncate_output(str(exc)),
        )
    except OSError as exc:
        return CheckResult(
            command=display_cmd,
            exit_code=1,
            passed=False,
            timed_out=False,
            output=_truncate_output(str(exc)),
        )


def run_repo_checks(
    repo_path: Path,
    check_cmd: str | None = None,
    timeout_sec: int = 60,
) -> list[CheckResult]:
    """Run an explicit check command or auto-detected repository checks."""
    resolved_repo = Path(repo_path).resolve()
    if check_cmd is not None:
        try:
            tokens = _split_command(check_cmd)
        except ValueError as exc:
            return [
                CheckResult(
                    command=check_cmd,
                    exit_code=1,
                    passed=False,
                    timed_out=False,
                    output=_truncate_output(f"Invalid check command: {exc}"),
                )
            ]
        if not tokens:
            return [
                CheckResult(
                    command=check_cmd,
                    exit_code=1,
                    passed=False,
                    timed_out=False,
                    output="Empty check command",
                )
            ]
        resolved_exe = shutil.which(tokens[0])
        exec_args = [resolved_exe if resolved_exe else tokens[0], *tokens[1:]]
        return [_execute_check(resolved_repo, check_cmd, exec_args, timeout_sec)]

    detected = _detect_check_commands(resolved_repo)
    return [
        _execute_check(resolved_repo, display_cmd, exec_args, timeout_sec)
        for display_cmd, exec_args in detected
    ]
