# AI Code Guard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build AI Code Guard—an always-on, cross-tool AI code review skill, local diff/check/backup/editor-diff engine, optional Gemini/GPT/Claude MCP server, cross-tool sync script, and evaluation harness inside `e:\First Agent`.

**Architecture:** A zero-dependency Python 3.11 package (`ai_code_guard`) provides local git-diff + duplicate-helper inspection, complexity/test checks, dual-stage backups (`original/` + `pre_cleanup/` + `after/` + `CHANGE_LOG.md`), editor diff launching (`--diff`), optional stdlib HTTPS clients for Gemini/OpenAI/Anthropic, and a JSON-RPC 2.0 stdio MCP server. A portable `SKILL.md` and `sync_everywhere.py` distribute the always-on skill/rules across Antigravity, Cursor, Codex, and Kiro, while `harness/run_harness.py` verifies behavior against curated AI bug/bloat/clean fixtures.

**Tech Stack:** Python 3.11.9 (standard library only), `unittest`, Git 2.55.0, MCP over stdio (JSON-RPC 2.0), Markdown (`SKILL.md` / rules / steering).

**Spec:** [2026-12-14-ai-code-guard-design.md](file:///e:/First%20Agent/docs/superpowers/specs/2026-12-14-ai-code-guard-design.md)

## Global Constraints

- Python 3.11 standard library only for core package (`ai_code_guard`), MCP server, provider HTTP calls (`urllib.request`), and sync script (zero mandatory `pip` dependencies).
- Windows primary compatibility (`utf-8` explicit encoding for file I/O and subprocesses; `pathlib.Path` handling).
- API keys (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) read only from environment variables or gitignored `.env`, never hardcoded or written into backups/skills.
- External API calls (`cross_check_review`) run only when explicitly requested (or repo config opts in), never silently during routine always-on checks.
- Sync script must support `--dry-run`, manage only namespaced `ai-code-guard` files, and back up shared JSON configs (`mcp_config.json`) before modifying.
- Never silently lose user/original code: preserve `original/` (`git HEAD` or pre-edit baseline) + `MANIFEST.json` for untracked files, plus `pre_cleanup/` and `CHANGE_LOG.md`.

## Review Focus

1. **Non-git directory or repo with zero commits (`HEAD` missing):** `collect_diff` and `create_backup_record` must fall back cleanly to working files without raising git errors (pinned in Task 1 & Task 3 tests).
2. **Binary or non-UTF-8 files in working tree:** `collect_diff` and duplicate-helper search must skip binary files cleanly without `UnicodeDecodeError` (pinned in Task 1 tests).
3. **Missing or timing-out check commands:** `run_repo_checks` must catch `FileNotFoundError` / `subprocess.TimeoutExpired` and return a structured `CheckResult` rather than crashing (pinned in Task 2 tests).
4. **Path traversal or outside-repo file paths in backup/restore:** `create_backup_record` and `restore_backup` must reject paths resolving outside `repo_path` with `ValueError` (pinned in Task 3 tests).
5. **Reverting an unnecessary AI edit that created brand-new untracked files:** `restore_backup(..., target_stage="original")` must remove newly created AI files listed in `MANIFEST.json` after saving a safety backup of the discarded draft (pinned in Task 3 tests).

---

### Task 1: Project Scaffold & Local Diff / Helper Collector

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `src/ai_code_guard/__init__.py`
- Create: `src/ai_code_guard/diff_collector.py`
- Test: `tests/test_diff_collector.py`

**Interfaces:**
- Consumes: none (foundation task)
- Produces:
  - `DiffFile(path: str, status: str, added_lines: list[str], removed_lines: list[str], patch: str, is_untracked: bool)`
  - `HelperMatch(symbol: str, existing_file: str, line: int, snippet: str)`
  - `DiffBundle(repo_path: str, target: str, is_git_repo: bool, has_head: bool, files: list[DiffFile], helper_matches: list[HelperMatch], raw_patch: str)`
  - `collect_diff(repo_path: Path, target: str = "working", files: list[str] | None = None) -> DiffBundle`

- [ ] **Step 1: Initialize git repo and scaffold `pyproject.toml`, `.gitignore`, and `src/ai_code_guard/__init__.py`**

Configure `pyproject.toml` with `requires-python = ">=3.11"`, `packages = ["ai_code_guard"]` under `src`, and `[project.scripts] ai-code-guard = "ai_code_guard.cli:main"`. Add `.gitignore` ignoring `.env`, `__pycache__/`, `.pytest_cache/`, and `.review-backups/*` (`!.review-backups/INDEX.md`).

- [ ] **Step 2: Write failing tests in `tests/test_diff_collector.py`**

```python
import tempfile, subprocess, unittest
from pathlib import Path
from ai_code_guard.diff_collector import collect_diff

class TestDiffCollector(unittest.TestCase):
    def test_finds_reinvented_helper_in_git_diff(self):
        # Temp git repo with utils.py defining slugify_text; AI modifies app.py adding slugify_text
        ...
        bundle = collect_diff(repo, target="working")
        self.assertTrue(bundle.is_git_repo)
        self.assertTrue(any(f.path == "app.py" for f in bundle.files))
        self.assertTrue(any(m.symbol == "slugify_text" and "utils.py" in m.existing_file for m in bundle.helper_matches))

    def test_handles_non_git_dir_and_binary_file_gracefully(self):
        # Non-git temp folder with sample.py + sample.bin (invalid UTF-8 bytes), plus zero-commit git repo fallback
        ...
        bundle = collect_diff(repo, files=["sample.py", "sample.bin"])
        self.assertFalse(bundle.is_git_repo)
        self.assertFalse(bundle.has_head)
        self.assertEqual([f.path for f in bundle.files], ["sample.py"])
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python -m unittest tests.test_diff_collector -v` (with `PYTHONPATH=src`)  
Expected: FAIL with `ModuleNotFoundError: No module named 'ai_code_guard.diff_collector'`

- [ ] **Step 4: Implement `diff_collector.py`**

Implement `DiffFile`, `HelperMatch`, `DiffBundle` dataclasses and `collect_diff(repo_path: Path, target: str = "working", files: list[str] | None = None) -> DiffBundle` in `src/ai_code_guard/diff_collector.py`. Support `working`, `staged`, commit-range targets, explicit `files`, non-git / no-`HEAD` fallback, binary-file skipping, and symbol regex extraction (`def `, `class `, `function `, `const `) matched against existing repo files while skipping `.git`, `.review-backups`, `node_modules`, `__pycache__`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m unittest tests.test_diff_collector -v`  
Expected: PASS (2 tests OK)

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml .gitignore src/ai_code_guard/__init__.py src/ai_code_guard/diff_collector.py tests/test_diff_collector.py
git commit -m "feat: scaffold package and implement diff_collector with helper search"
```

---

### Task 2: Deterministic Complexity Signals & Check Runner

**Files:**
- Create: `src/ai_code_guard/checks.py`
- Test: `tests/test_checks.py`

**Interfaces:**
- Consumes: `DiffFile`, `DiffBundle` from `ai_code_guard.diff_collector`
- Produces:
  - `ComplexitySignal(path: str, line_delta: int, max_function_lines: int, max_nesting: int, max_params: int, duplicate_lines: int, flags: list[str])`
  - `CheckResult(command: str, exit_code: int, passed: bool, timed_out: bool, output: str)`
  - `analyze_complexity(repo_path: Path, files: list[DiffFile]) -> list[ComplexitySignal]`
  - `run_repo_checks(repo_path: Path, check_cmd: str | None = None, timeout_sec: int = 60) -> list[CheckResult]`

- [ ] **Step 1: Write failing tests in `tests/test_checks.py`**

```python
import unittest
from pathlib import Path
from ai_code_guard.checks import analyze_complexity, run_repo_checks
from ai_code_guard.diff_collector import DiffFile

class TestChecks(unittest.TestCase):
    def test_flags_deep_nesting_and_long_function(self):
        # Temp .py file with 60-line function and nesting depth 5
        ...
        signals = analyze_complexity(repo, [DiffFile(path="complex.py", status="M", added_lines=[], removed_lines=[], patch="", is_untracked=False)])
        self.assertEqual(len(signals), 1)
        self.assertGreaterEqual(signals[0].max_nesting, 5)
        self.assertTrue(any("nesting" in flag for flag in signals[0].flags))

    def test_missing_or_timeout_check_cmd_returns_structured_failure(self):
        res_missing = run_repo_checks(Path("."), check_cmd="definitely_nonexistent_cmd_xyz")
        self.assertFalse(res_missing[0].passed)
        self.assertNotEqual(res_missing[0].exit_code, 0)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_checks -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `checks.py`**

Implement `ComplexitySignal`, `CheckResult`, `analyze_complexity`, and `run_repo_checks` in `src/ai_code_guard/checks.py`. Use Python `ast` for `.py` files and indentation/brace analysis for other languages; detect duplicate consecutive 4-line blocks; auto-detect `python -m unittest` / `pytest` / `npm test` when `check_cmd` is `None`; catch `FileNotFoundError`, `OSError`, and `TimeoutExpired` cleanly and truncate output to 4000 chars.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_checks -v`  
Expected: PASS (2 tests OK)

- [ ] **Step 5: Commit**

```bash
git add src/ai_code_guard/checks.py tests/test_checks.py
git commit -m "feat: add complexity signals and repo check runner"
```

---

### Task 3: Backup, Change-Log & Revert-Unnecessary Engine

**Files:**
- Create: `src/ai_code_guard/backup.py`
- Test: `tests/test_backup.py`

**Interfaces:**
- Consumes: stdlib `difflib`, `subprocess` (`git show HEAD:<rel>`), `json`, `shutil`
- Produces:
  - `BackupRecord(backup_id: str, backup_dir: str, changelog_path: str, patch_path: str, files: list[str])`
  - `RestoreResult(backup_id: str, restored_files: list[str], removed_untracked_files: list[str], safety_backup_id: str | None)`
  - `create_backup_record(repo_path: Path, files: list[str], summary: str, why: str, model_used: str = "local", phase: str = "complete", capture_git_head: bool = True, backup_id: str | None = None, backup_dir: Path | None = None) -> BackupRecord`
  - `restore_backup(repo_path: Path, backup_id: str, target_stage: str = "original", safety_backup: bool = True, backup_dir: Path | None = None) -> RestoreResult`
  - `list_backups(repo_path: Path, backup_dir: Path | None = None) -> list[dict]`

- [ ] **Step 1: Write failing tests in `tests/test_backup.py`**

```python
import unittest
from pathlib import Path
from ai_code_guard.backup import create_backup_record, restore_backup

class TestBackup(unittest.TestCase):
    def test_captures_git_head_and_removes_unnecessary_untracked_file_on_restore(self):
        # Repo with committed main.py ("v1"); AI edits main.py -> "v2" and adds "extra_wrapper.py"
        ...
        rec = create_backup_record(repo, ["main.py", "extra_wrapper.py"], summary="Remove bloated wrapper", why="Unnecessary AI abstraction")
        self.assertTrue((Path(rec.backup_dir) / "CHANGE_LOG.md").exists())
        self.assertTrue((repo / ".review-backups" / "INDEX.md").exists())
        res = restore_backup(repo, rec.backup_id, target_stage="original")
        self.assertEqual((repo / "main.py").read_text(encoding="utf-8"), "v1")
        self.assertFalse((repo / "extra_wrapper.py").exists())
        self.assertIn("extra_wrapper.py", res.removed_untracked_files)

    def test_rejects_path_outside_repo(self):
        ...
        with self.assertRaises(ValueError):
            create_backup_record(repo, ["../outside.py"], summary="x", why="y")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_backup -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `backup.py`**

Implement `create_backup_record`, `restore_backup`, and `list_backups` in `src/ai_code_guard/backup.py`:
- Validate every file resolves inside `repo_path.resolve()`.
- Support `phase`: `"before"` (captures `original/` from `git show HEAD:<rel>` if tracked else working file + `pre_cleanup/` + `MANIFEST.json`), `"after"` (writes `after/`, `change.patch`, `CHANGE_LOG.md`, appends `INDEX.md`), or `"complete"` (single-call snapshot + patch + log).
- Write `CHANGE_LOG.md` with sections: Previous Code (`original/`), What Changed, Why It Changed, Model/Reviewer, and Restore Command.
- In `restore_backup`, create a safety backup first when `safety_backup=True`, restore files from `target_stage` (`original` or `pre_cleanup`), and delete files marked `newly_added: true` in `MANIFEST.json` when restoring to `original`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_backup -v`  
Expected: PASS (2 tests OK)

- [ ] **Step 5: Commit**

```bash
git add src/ai_code_guard/backup.py tests/test_backup.py
git commit -m "feat: add dual-stage backup, CHANGE_LOG.md, and unnecessary-edit restore"
```

---

### Task 4: Editor Diff Checker

**Files:**
- Create: `src/ai_code_guard/diff_viewer.py`
- Test: `tests/test_diff_viewer.py`

**Interfaces:**
- Consumes: `backup_dir` layout from Task 3 (`original/`, `pre_cleanup/`, `after/`, `change.patch`)
- Produces:
  - `DiffViewResult(launched: bool, editor: str | None, command: list[str], left_path: str, right_path: str, unified_diff: str)`
  - `detect_editor_cmd(preferred: str | None = None) -> tuple[str, list[str]] | None`
  - `show_diff_in_editor(repo_path: Path, left_path: Path, right_path: Path, editor: str | None = None, dry_run: bool = False) -> DiffViewResult`
  - `show_backup_diff(repo_path: Path, backup_id: str, left_stage: str = "original", right_stage: str = "after", editor: str | None = None, dry_run: bool = False, backup_dir: Path | None = None) -> list[DiffViewResult]`

- [ ] **Step 1: Write failing tests in `tests/test_diff_viewer.py`**

```python
import unittest
from pathlib import Path
from ai_code_guard.diff_viewer import show_diff_in_editor, show_backup_diff

class TestDiffViewer(unittest.TestCase):
    def test_dry_run_builds_diff_command_and_unified_diff(self):
        # Two temp files a.py ("x = 1\n") and b.py ("x = 2\n")
        ...
        res = show_diff_in_editor(repo, a, b, editor="code", dry_run=True)
        self.assertFalse(res.launched)
        self.assertIn("--diff", res.command)
        self.assertIn("-x = 1", res.unified_diff)
        self.assertIn("+x = 2", res.unified_diff)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_diff_viewer -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `diff_viewer.py`**

Implement `detect_editor_cmd`, `show_diff_in_editor`, and `show_backup_diff` in `src/ai_code_guard/diff_viewer.py`. Check `preferred` / `AI_CODE_GUARD_EDITOR`, then `shutil.which` for `antigravity`, `cursor`, `kiro`, `code`. Compute unified diff via `difflib.unified_diff`; when `dry_run=False` and an editor is detected, spawn `subprocess.Popen([*cmd, "--diff", str(left), str(right)])` cleanly without blocking.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_diff_viewer -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_code_guard/diff_viewer.py tests/test_diff_viewer.py
git commit -m "feat: add editor diff viewer launcher and unified diff fallback"
```

---

### Task 5: Multi-Model Providers & Review Orchestrator

**Files:**
- Create: `src/ai_code_guard/providers.py`
- Create: `src/ai_code_guard/reviewer.py`
- Test: `tests/test_providers_and_reviewer.py`

**Interfaces:**
- Consumes: `collect_diff`, `DiffBundle` (Task 1); `analyze_complexity`, `run_repo_checks`, `ComplexitySignal`, `CheckResult` (Task 2)
- Produces:
  - `ProviderResponse(provider: str, model: str, status: str, content: str, error: str | None = None)`
  - `CrossCheckResult(inspection: dict, provider_results: list[ProviderResponse], mode: str)`
  - `load_env_file(env_path: Path) -> None`
  - `call_provider(provider: str, prompt: str, model: str | None = None, timeout_sec: int = 45) -> ProviderResponse`
  - `redact_secrets(text: str) -> str`
  - `cross_check_review(repo_path: Path, target: str = "working", models: list[str] | None = None, context_notes: str = "", run_checks: bool = True, do_redact: bool = True) -> CrossCheckResult`

- [ ] **Step 1: Write failing tests in `tests/test_providers_and_reviewer.py`**

```python
import unittest
from pathlib import Path
from unittest.mock import patch
from ai_code_guard.reviewer import redact_secrets, cross_check_review

class TestProvidersAndReviewer(unittest.TestCase):
    def test_redacts_api_keys_and_skips_unconfigured_providers(self):
        cleaned = redact_secrets("GEMINI_API_KEY=AIzaSyDummySecret1234567890")
        self.assertNotIn("AIzaSyDummySecret1234567890", cleaned)
        with patch.dict("os.environ", {}, clear=True):
            res = cross_check_review(Path("."), target="working", models=["gemini", "openai", "anthropic"], run_checks=False)
        self.assertEqual(res.mode, "local-only")
        self.assertTrue(all(r.status.startswith("skipped") for r in res.provider_results))
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_providers_and_reviewer -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `providers.py` and `reviewer.py`**

- `providers.py`: Implement `load_env_file` and `call_provider` using `urllib.request.urlopen` for `gemini` (`generativelanguage.googleapis.com`), `openai` (`api.openai.com/v1/chat/completions`), and `anthropic` (`api.anthropic.com/v1/messages`) with configurable env model overrides (`AI_CODE_GUARD_GEMINI_MODEL`, `AI_CODE_GUARD_OPENAI_MODEL`, `AI_CODE_GUARD_ANTHROPIC_MODEL`). Return `status="skipped (missing key)"` when key is absent, and `status="error"` on HTTP/network error without throwing.
- `reviewer.py`: Implement `redact_secrets`, `build_review_prompt` (enforcing Correctness Issues, Unnecessary Complexity with Before/After + Edge-Case Check, and Verified OK), and `cross_check_review`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_providers_and_reviewer -v`  
Expected: PASS (mocking `urlopen` for positive HTTP payload test too)

- [ ] **Step 5: Commit**

```bash
git add src/ai_code_guard/providers.py src/ai_code_guard/reviewer.py tests/test_providers_and_reviewer.py
git commit -m "feat: add Gemini/OpenAI/Anthropic stdlib clients and review orchestrator"
```

---

### Task 6: Zero-Dependency MCP Server & CLI

**Files:**
- Create: `src/ai_code_guard/mcp_server.py`
- Create: `src/ai_code_guard/cli.py`
- Create: `src/ai_code_guard/__main__.py`
- Test: `tests/test_mcp_and_cli.py`

**Interfaces:**
- Consumes: `diff_collector`, `checks`, `backup`, `diff_viewer`, `reviewer` (Tasks 1–5)
- Produces:
  - `MCPServer` handling JSON-RPC 2.0 stdio (`initialize`, `notifications/initialized`, `tools/list`, `tools/call`) exposing `inspect_changes`, `cross_check_review`, `create_backup_record`, `show_diff_in_editor`, `restore_backup`
  - `cli.main(argv: list[str] | None = None) -> int` with subcommands `inspect`, `review`, `backup`, `restore`, `diff`, `mcp`

- [ ] **Step 1: Write failing tests in `tests/test_mcp_and_cli.py`**

```python
import io, json, unittest
from ai_code_guard.mcp_server import handle_rpc_request
from ai_code_guard.cli import main

class TestMcpAndCli(unittest.TestCase):
    def test_mcp_initialize_and_tools_list(self):
        init_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["id"], 1)
        tools_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertEqual(set(names), {"inspect_changes", "cross_check_review", "create_backup_record", "show_diff_in_editor", "restore_backup"})
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m unittest tests.test_mcp_and_cli -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `mcp_server.py`, `cli.py`, and `__main__.py`**

Implement line-delimited JSON-RPC 2.0 MCP stdio loop (ignoring notifications without `id`), tool schemas matching Tasks 1–5 signatures, and `argparse` CLI subcommands supporting `--json` output and clean exit codes.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python -m unittest tests.test_mcp_and_cli -v`  
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/ai_code_guard/mcp_server.py src/ai_code_guard/cli.py src/ai_code_guard/__main__.py tests/test_mcp_and_cli.py
git commit -m "feat: add stdio MCP server and CLI entrypoints"
```

---

### Task 7: Always-On Portable Skill & Cross-Tool Sync Installer

**Files:**
- Create: `skill/SKILL.md`
- Create: `skill/references/review-rubric.md`
- Create: `skill/references/tool-wrappers.md`
- Create: `scripts/sync_everywhere.py`
- Test: `tests/test_sync_everywhere.py`

**Interfaces:**
- Consumes: `skill/SKILL.md` and `skill/references/`
- Produces:
  - `sync_everywhere.sync(home_dir: Path, project_dir: Path | None = None, with_mcp: bool = False, update_agents_md: bool = False, dry_run: bool = False) -> SyncReport`
  - CLI `python scripts/sync_everywhere.py [--project PATH] [--with-mcp] [--update-agents-md] [--dry-run]`

- [ ] **Step 1: Write `skill/SKILL.md`, `skill/references/review-rubric.md`, and `skill/references/tool-wrappers.md`**

Author concise always-on instructions: search existing repo helpers before writing new ones; run `inspect_changes` / `ai-code-guard inspect`; enforce **Before / After / Edge-Case Check** on complexity findings; save `original/` + `CHANGE_LOG.md` on edits and remove unnecessary edits cleanly; open editor diff checker (`show_diff_in_editor` / `ai-code-guard diff`); run `cross_check_review` only when requested or repo opts in.

- [ ] **Step 2: Write failing tests in `tests/test_sync_everywhere.py`**

```python
import json, tempfile, unittest
from pathlib import Path
from scripts.sync_everywhere import sync

class TestSyncEverywhere(unittest.TestCase):
    def test_syncs_global_project_and_mcp_safely_preserving_existing_servers(self):
        # Temp home_dir with existing ~/.gemini/config/mcp_config.json containing {"mcpServers": {"other": {"command": "x"}}}
        # Temp project_dir
        ...
        report = sync(home_dir=home, project_dir=proj, with_mcp=True, update_agents_md=True, dry_run=False)
        self.assertTrue((home / ".gemini" / "config" / "skills" / "ai-code-guard" / "SKILL.md").exists())
        self.assertTrue((home / ".kiro" / "steering" / "ai-code-guard.md").exists())
        self.assertTrue((proj / ".cursor" / "rules" / "ai-code-guard.mdc").exists())
        mcp_cfg = json.loads((home / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
        self.assertIn("other", mcp_cfg["mcpServers"])
        self.assertIn("ai-code-guard", mcp_cfg["mcpServers"])
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python -m unittest tests.test_sync_everywhere -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 4: Implement `scripts/sync_everywhere.py`**

Implement `sync(...)` and CLI main in `scripts/sync_everywhere.py`: copy skill files to `~/.gemini/config/skills/ai-code-guard/`, `~/.agents/skills/ai-code-guard/`, `~/.kiro/skills/ai-code-guard/`, `~/.claude/skills/ai-code-guard/`, always-on Kiro steering `~/.kiro/steering/ai-code-guard.md`, delimited block in `~/.gemini/config/GEMINI.md` (optional/when flag or global always-on enabled), project `.cursor/rules/ai-code-guard.mdc` (`alwaysApply: true`), `.kiro/steering/ai-code-guard.md` (`inclusion: always`), `.agents/skills/ai-code-guard/`, delimited `AGENTS.md` block, and safe `mcp_config.json` backup + merge. Support `--dry-run`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `python -m unittest tests.test_sync_everywhere -v`  
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add skill/ scripts/sync_everywhere.py tests/test_sync_everywhere.py
git commit -m "feat: add always-on skill templates and cross-tool sync script"
```

---

### Task 8: Evaluation / Test Harness (`harness/`)

**Files:**
- Create: `harness/cases/01_correctness_bug/` (mini repo files + `expected.json`)
- Create: `harness/cases/02_unnecessary_bloat/` (mini repo files + `expected.json`)
- Create: `harness/cases/03_reinvented_helper/` (mini repo files + `expected.json`)
- Create: `harness/cases/04_clean_negative_control/` (mini repo files + `expected.json`)
- Create: `harness/run_harness.py`
- Test: `tests/test_harness.py`

**Interfaces:**
- Consumes: `collect_diff`, `analyze_complexity`, `run_repo_checks`, `create_backup_record`, `restore_backup`, `show_backup_diff`, `cross_check_review`
- Produces:
  - `run_all_cases(cases_dir: Path, live: bool = False) -> list[CaseResult]`
  - CLI `python harness/run_harness.py [--live] [--case NAME]` returning exit code `0` when all offline assertions pass

- [ ] **Step 1: Create the 4 fixture cases under `harness/cases/`**

Each case has `original/` (baseline committed into a temp git repo by the runner), `ai_edited/` (applied as uncommitted AI edits), and `expected.json` specifying expected test failure/pass, expected helper matches, expected complexity flags (none for `04_clean_negative_control`), and whether `revert_unnecessary` should restore clean baseline.

- [ ] **Step 2: Write failing test in `tests/test_harness.py`**

```python
import unittest
from pathlib import Path
from harness.run_harness import run_all_cases

class TestHarness(unittest.TestCase):
    def test_offline_harness_passes_all_four_cases(self):
        results = run_all_cases(Path("harness/cases"), live=False)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r.passed for r in results), msg=[r for r in results if not r.passed])
```

- [ ] **Step 3: Run test to verify it fails**

Run: `python -m unittest tests.test_harness -v`  
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 4: Implement `harness/run_harness.py`**

Materialize each fixture in a temp git repo (`original/` committed as `HEAD`, `ai_edited/` copied on top), execute `collect_diff`, `analyze_complexity`, `run_repo_checks`, `create_backup_record`, `show_backup_diff(..., dry_run=True)`, and `restore_backup` roundtrip, verify against `expected.json`, print a clear scorecard, and run `cross_check_review` when `--live` is passed.

- [ ] **Step 5: Run full test suite & offline harness**

Run: `python -m unittest discover -s tests -v` and `python harness/run_harness.py`  
Expected: All tests PASS and 4/4 harness cases PASS.

- [ ] **Step 6: Commit**

```bash
git add harness/ tests/test_harness.py
git commit -m "feat: add 4-case evaluation harness and verify full suite"
```
