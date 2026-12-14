# AI Code Guard — Design Specification

**Date:** 2026-12-14  
**Workspace:** `e:\First Agent`  
**Status:** Ready for User Approval (builder check completed)

---

## 1. Intent & Why

AI coding tools (Antigravity, Cursor, Codex, Kiro, Claude Code, etc.) write code quickly, but they commonly introduce two problems:

1. **Subtle correctness bugs:** Code that looks plausible on the surface yet fails edge cases, breaks existing assumptions, or fails types/tests.
2. **Unnecessary AI-added complexity (bloat):** Extra wrapper classes, premature abstractions, verbose boilerplate, or newly invented helpers that duplicate utilities already present in the codebase.

Asking the same model that wrote the code to review it often leads to a rubber stamp. At the same time, locking a reviewer behind paid API keys or a single editor prevents everyday use.

**AI Code Guard** solves this by combining:
- A **portable skill** that installs across Antigravity, Cursor, Codex, and Kiro and works immediately with zero API keys.
- **Deterministic local checks** (git diff vs. existing codebase, complexity signals, and project tests/linters) so reviews are grounded in facts.
- An **optional multi-model MCP server** that sends diffs to Gemini, OpenAI (GPT), and Anthropic (Claude) APIs for an independent cross-model second opinion.
- A **built-in backup and change-journal system** that preserves the original ("before") code, records **what changed and why**, and writes a human-readable backup log so every edit can be audited or restored.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Works everywhere (Always-On Guard + On-Demand Deep Check):** One master skill and always-on rule pack in `e:\First Agent` with a sync installer targeting Antigravity, Cursor, Codex, and Kiro (plus shared `.agents/skills/` and `.claude/skills/`). Every code edit triggers the correctness + anti-bloat guard automatically, with deeper multi-model cross-checks available on request.
- **Zero-key baseline + optional cross-model power:** Works out of the box using whichever model is active in the editor; adds true independent cross-checking (Gemini / GPT / Claude) whenever API keys are configured and requested (or enabled via repo config).
- **Factual pre-checks before opinions:** Inspects `git diff`, searches the existing repo for duplicate/existing helpers, computes lightweight complexity signals, and runs available tests/typechecks/linters before asking any model to judge.
- **Actionable "Before vs. After" proof + Editor Diff Viewer:** Every complexity warning must show the concrete simpler replacement and verify that no edge cases or error handling are lost. Supports opening the exact `before` vs. `after` comparison directly in the user's code editor diff checker (`--diff`), alongside inline diffs and `.patch` files.
- **Safe backups with written explanations & unnecessary-edit removal:** Preserves the pre-AI original version (`git HEAD` baseline or pre-edit file copy) *and* pre-cleanup snapshots, writes a plain-English `CHANGE_LOG.md` explaining **what the previous code was**, **what changed**, and **why**, and can cleanly remove/revert unnecessary AI edits back to the original version.

### Non-Goals
- Not a hosted SaaS service, web dashboard, or custom IDE plugin/extension.
- Not an autonomous background bot that silently rewrites and commits code without user visibility or backups.
- Not a deep language-specific static analyzer or enterprise SAST platform (it runs the repo's own configured/detected checks plus lightweight structural heuristics).

### Anti-Goals (Failure Modes to Avoid)
- **API-key gatekeeping:** Failing to work when the user hasn't configured Gemini/OpenAI/Anthropic API keys.
- **Vague review noise:** Producing generic comments ("consider simplifying this") without a concrete simpler alternative.
- **Unsafe oversimplification:** Recommending "simpler" code that quietly drops validation, error handling, or edge cases.
- **Unrecoverable edits:** Modifying files without saving the original code and a written explanation of what changed and why.
- **Config drift:** Maintaining separate copies of the skill across Antigravity, Cursor, Codex, and Kiro by hand.

---

## 3. Constraints

- **Platform & Runtime:** Primary development environment is Windows with Python 3.11.9, Node.js v22.23.1, and Git 2.55.0 available.
- **Zero-dependency core (Builder Decision):** Build the Python package (`ai_code_guard`), stdio MCP server, REST provider clients (`urllib.request`), and sync script using **Python 3.11 standard library only**. This avoids `pip`/virtualenv/build-tool friction across Windows and cross-tool MCP configs while remaining easy to run via `python -m ai_code_guard ...`.
- **Secrets Hygiene & External API Opt-In (Builder Call):** API keys (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) are read only from environment variables (or an optional gitignored `.env` file loaded at runtime). Keys are never hardcoded, written into skill files, or saved into backup logs. External `cross_check_review` calls to Gemini/GPT/Claude run **only when explicitly requested by the user** (or if a repo explicitly opts in via config), so private code isn't unexpectedly sent to external APIs during routine always-on checks.
- **Non-destructive Sync:** Syncing into global or project configs (`~/.gemini/config/`, `~/.kiro/`, `~/.agents/`, `~/.claude/`, `.cursor/`, etc.) must support `--dry-run`, manage only clearly namespaced `ai-code-guard` files, and back up shared JSON files (such as `mcp_config.json`) before updating entries.

---

## 4. Approaches Considered & Selected

1. **Approach 1 — Portable Skill + Local Check Script (No API Keys):**
   - *Pros:* Simplest to build, zero API cost, works in every editor.
   - *Cons:* Relies on the same editor model to review its own output, missing independent cross-model blind-spot detection.
2. **Approach 2 — Hybrid Skill + Local Engine + Optional Multi-Model MCP Server *(Selected)*:**
   - *Pros:* Delivers immediate zero-key usability everywhere *and* adds true Gemini/GPT/Claude cross-checking when API keys are set, alongside unified backup and sync tooling.
   - *Cons:* Slightly more code (MCP stdio server + provider REST adapters + env var configuration) than a skill-only package.
3. **Approach 3 — Standalone CLI/App Only *(Rejected)*:**
   - *Cons:* Works against the user's core goal of having the reviewer integrated everywhere as a skill inside Antigravity, Cursor, Codex, and Kiro.

---

## 5. Architecture & Core Components

```text
e:\First Agent\
├── skill/
│   ├── SKILL.md                  # Portable master skill (correctness + anti-bloat + backup workflow)
│   └── references/
│       ├── review-rubric.md      # Correctness checklist, AI-bloat smells, Before/After proof rules
│       └── tool-wrappers.md      # Notes for Cursor (.mdc), Kiro steering, Codex AGENTS.md
├── src/
│   └── ai_code_guard/
│       ├── __init__.py
│       ├── cli.py                # CLI entrypoints: inspect, review, backup, restore, sync, mcp
│       ├── diff_collector.py     # git diff / file target reader + repo duplicate-helper search
│       ├── checks.py             # Auto-detected test/lint/typecheck runner + complexity signals
│       ├── backup.py             # Before/After snapshots, patch, CHANGE_LOG.md, INDEX.md, restore
│       ├── diff_viewer.py        # Launches editor diff checker (<editor> --diff) or returns patch
│       ├── providers.py          # Stdlib HTTP clients for Gemini, OpenAI (GPT), Anthropic (Claude)
│       ├── reviewer.py           # Prompt builder, multi-model fan-out, structured report aggregator
│       └── mcp_server.py         # Zero-dependency MCP stdio server (JSON-RPC 2.0)
├── scripts/
│   └── sync_everywhere.py        # Installs/updates skill, rules, and optional MCP config across tools
├── harness/
│   ├── run_harness.py            # Offline & optional --live eval runner with pass/fail scorecard
│   └── cases/                    # AI bug, bloat, reinvented-helper, and clean negative-control cases
├── tests/                        # Unit & integration tests (unittest)
└── pyproject.toml                # Package metadata and console script entrypoint
```

### 5.1 Portable Always-On Skill & Rules (`skill/SKILL.md`)
Defines an **always-on** guard discipline paired with a structured review protocol across Antigravity, Cursor (`alwaysApply: true`), Kiro (`inclusion: always`), and Codex (`AGENTS.md`):
1. **Before/During Every Edit (Always-On Guard):** Before introducing new helpers, wrappers, or abstractions, search the repo for existing utilities; prefer the simplest direct code that handles all edge cases; snapshot original files before modifying them.
2. **Gather Evidence:** Call `inspect_changes` (via MCP if connected, or `python -m ai_code_guard inspect` via shell, or git/file tools directly) to read the diff, search for existing repo helpers, and run factual checks.
3. **Audit Correctness & Complexity:** Check logic paths, boundary/null/error cases, state mutations, failing tests/types/lint, and flag any redundant wrappers, duplicated helpers, or speculative bloat.
4. **Prove Simplifications & Show in Editor Diff:** Every complexity finding must include **Before** (current code), **After** (proposed simpler code), and **Edge-Case Check** (confirming identical behavior). Offer/open the comparison directly in the code editor's diff viewer (`show_diff_in_editor` / `<editor> --diff`) so the user can visually inspect every line changed.
5. **Backup, Explain, or Remove Unnecessary Edits:** Record the original baseline (`original/`), the updated code (`after/`), and **what changed and why** in `CHANGE_LOG.md`. If an AI edit is judged unnecessary, revert/remove that edited version cleanly back to the saved original while keeping the explanation in the backup log.
6. **Optional Multi-Model Second Opinion:** When the user asks for a second opinion (or enables repo auto-cross-check), call `cross_check_review` to get independent feedback from Gemini, GPT, and/or Claude.

### 5.2 Local Inspection & Factual Checks (`diff_collector.py`, `checks.py`)
- **Diff & Context:** Reads staged changes, unstaged working tree diff, a specific commit range, or explicit file paths. For newly added functions/classes/files, searches existing repository files by symbol/name similarity to surface helpers the AI may have reinvented.
- **Test/Type/Lint Runner:** Detects common project runners (`pytest`, `python -m unittest`, `npm test`, `pnpm test`, `tsc --noEmit`, `ruff`, `eslint`) or accepts an explicit `--check-cmd`. Captures exit codes and truncated failure output—never fabricates test results.
- **Complexity Signals:** Computes objective metrics per changed function/file (line delta, function line count, max indentation/nesting depth, parameter count, duplicate-line hints) to guide review focus.

### 5.3 Backup, Change-Log & Editor Diff Engine (`backup.py`, `diff_viewer.py`)
Stores backups under `<repo>/.review-backups/` (configurable via `--backup-dir` or `AI_CODE_GUARD_BACKUP_DIR`):
- Each backup entry creates `<timestamp>_<short-slug>/`:
  - `original/` — Captures the **pre-AI original version** (`git show HEAD:<path>` when reviewing uncommitted AI edits in a git repo, plus a `MANIFEST.json` tracking newly created untracked files so removing an unnecessary AI edit deletes unwanted new files safely).
  - `pre_cleanup/` *(when simplifying an already-edited file)* — Preserves the AI's intermediate draft before cleanup, so nothing is lost either way.
  - `after/` — Copy of each file *after* the approved fix/simplification (or marked `reverted_to_original` when an unnecessary AI edit was removed).
  - `change.patch` — Unified diff between `original` and `after`.
  - `CHANGE_LOG.md` — Structured, human-readable record containing:
    - Timestamp, target files, and reviewer/model info
    - **Previous Code Summary & Snapshot Reference** (what the code previously had)
    - **What Changed** (concise list of edits, or note that an unnecessary edit was removed)
    - **Why It Changed** (bug fixed, edge case addressed, or AI complexity removed)
    - **Restore Command** (`python -m ai_code_guard restore <backup-id>`)
- Appends a one-line summary to `.review-backups/INDEX.md` so the user has a chronological ledger of all AI-code cleanups and fixes.
- **`revert_unnecessary` / `restore`:** Restores saved `original/` files and removes untracked files introduced only by the unnecessary AI edit (creating a safety backup of the discarded draft first unless `--no-safety-backup` is passed).
- **Editor Diff Checker (`diff_viewer.py`):** Opens `original`/`before` vs. `after` (or current working file) directly inside the user's code editor diff view by auto-detecting available editor CLIs (`antigravity`, `cursor`, `kiro`, `code` — note `kiro` and `code` are available on PATH in this environment, overridable via `AI_CODE_GUARD_EDITOR`) and invoking `<editor> --diff <left_file> <right_file>`, with automatic fallback to opening `change.patch` or returning a unified diff if running headless.

### 5.4 Multi-Model MCP Server & CLI (`mcp_server.py`, `providers.py`, `reviewer.py`)
- **MCP Tools exposed over stdio:**
  - `inspect_changes(repo_path, target, run_checks)` — Returns diff, repo helper matches, complexity signals, and test/lint results. Works with zero API keys.
  - `cross_check_review(repo_path, target, models, context_notes)` — Runs `inspect_changes` and sends a focused prompt to the requested/configured providers (`gemini`, `openai`, `anthropic`), returning each model's correctness findings, simplicity suggestions (with Before/After), and a combined summary.
  - `create_backup_record(repo_path, files, summary, why, model_used, phase, capture_git_head)` — Captures `original` (`git HEAD` / pre-edit) and `pre_cleanup` snapshots (or completes `after` + `change.patch` + `CHANGE_LOG.md` for an open backup ID).
  - `show_diff_in_editor(repo_path, left_path, right_path, backup_id, editor)` — Opens the `before` vs. `after` comparison inside Antigravity/Cursor/Kiro/VS Code's built-in diff checker (`--diff`), returning the diff summary if running headless.
  - `restore_backup(repo_path, backup_id, target_stage)` — Restores saved `original`/`pre_cleanup` files (and removes newly added files from an unnecessary AI edit when restoring to `original`).
- **Provider Behavior:** Reads `GEMINI_API_KEY`, `OPENAI_API_KEY`, and `ANTHROPIC_API_KEY`. If a requested provider has no key configured, it reports `skipped (missing key)` rather than crashing; if no keys are configured at all, `cross_check_review` cleanly returns the local `inspect_changes` output with instructions for running the review natively in the host editor.

### 5.5 Cross-Tool Sync (`scripts/sync_everywhere.py`)
Installs and updates from `e:\First Agent` into:
- **Global skill & always-on rules (default):**
  - Antigravity: `~/.gemini/config/skills/ai-code-guard/` (plus optional always-on rule in `~/.gemini/config/GEMINI.md` / rules)
  - Shared/Codex-compatible: `~/.agents/skills/ai-code-guard/`
  - Kiro: `~/.kiro/skills/ai-code-guard/` and always-on steering `~/.kiro/steering/ai-code-guard.md` (`inclusion: always`)
  - Claude: `~/.claude/skills/ai-code-guard/`
- **Project-level targets (`--project <repo_path>`):**
  - `.agents/skills/ai-code-guard/` (Antigravity / Codex)
  - `.cursor/rules/ai-code-guard.mdc` (Cursor rule wrapper with `alwaysApply: true`)
  - `.kiro/steering/ai-code-guard.md` (Kiro steering wrapper with `inclusion: always`)
  - `AGENTS.md` (appends/updates a clearly delimited `<!-- ai-code-guard:start --> ... <!-- ai-code-guard:end -->` section if `--update-agents-md` is passed)
- **MCP Registration (`--with-mcp`):**
  - Safely backs up and merges an `ai-code-guard` stdio entry pointing to `python -m ai_code_guard mcp` (with `PYTHONPATH` set to `e:\First Agent\src` or installed editable package) into `~/.gemini/config/mcp_config.json` and optionally Kiro/Cursor MCP config files when present.

### 5.6 Evaluation / Test Harness (`harness/`)
Provides repeatable verification that **AI Code Guard** catches real AI coding mistakes without breaking clean code:
- **Fixture Cases (`harness/cases/`):** Curated mini-repo scenarios covering:
  1. **Correctness Bug:** Subtle AI logic or edge-case failure.
  2. **Unnecessary AI Bloat:** Over-engineered abstraction/wrapper that can be written simply.
  3. **Reinvented Helper:** AI adds a duplicate utility when an existing repo helper already exists.
  4. **Clean Code (Negative Control):** Necessary logic that should *not* be flagged or stripped.
- **Harness Runner (`harness/run_harness.py`):**
  - Runs offline by default (tests `inspect_changes`, duplicate-helper detection, complexity signals, `backup` + `CHANGE_LOG.md`, `revert_unnecessary`/`restore` roundtrips, and `diff_viewer` command generation) and outputs a pass/fail scorecard.
  - Supports `--live` when API keys are configured to benchmark how Gemini, GPT, and Claude perform on the same fixture cases.

---

## 6. What's Left to the Builder

- Exact prompt templates for `SKILL.md` and `reviewer.py` (enforcing Before/After code blocks and edge-case checks).
- Default model identifiers and HTTP timeout values for Gemini, OpenAI, and Anthropic (configurable via env vars `AI_CODE_GUARD_GEMINI_MODEL`, `AI_CODE_GUARD_OPENAI_MODEL`, `AI_CODE_GUARD_ANTHROPIC_MODEL`).
- Specific heuristic thresholds in `checks.py` (e.g., function line threshold, nesting depth threshold) and test/lint auto-detection order.
- Exact Windows path/encoding handling (`utf-8` across subprocesses and file I/O) and `.gitignore` guidance for `.review-backups/`.
