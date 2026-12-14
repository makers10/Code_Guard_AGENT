---
name: ai-code-guard
description: Always-on correctness, anti-bloat, backup, and diff-review discipline for AI-assisted code edits. Use before, during, and after modifying code across Antigravity, Cursor, Codex, Kiro, and Claude.
---

# AI Code Guard (Always-On)

Apply this discipline on every code change. It runs locally with zero API keys required.

## 1. Before Editing: Search First & Keep It Direct
- **Search existing repo helpers first:** Before creating a new utility, wrapper, parser, or helper class, search the codebase for an existing function or pattern and reuse it.
- **Prefer simple, direct code:** Write the clearest implementation that handles all edge cases, validation, and error handling. Do not add speculative abstractions, single-use wrappers, or redundant boilerplate.
- **Preserve the baseline:** Ensure the pre-edit original can be recovered (via `git HEAD` or a `before` backup snapshot) before making risky or multi-file edits.

## 2. Gather Factual Evidence
Before judging code or claiming success, gather objective facts:
- **MCP:** Call `inspect_changes(repo_path=".", target="working", run_checks=true)`
- **CLI:** `python -m ai_code_guard inspect --repo .`

This inspects the git/working-tree diff, searches for duplicate existing helpers in the repo, computes complexity signals (line delta, function lines, nesting depth, parameter count, duplicate blocks), and runs detected tests/typechecks/linters.

## 3. Audit Correctness & Unnecessary AI Complexity
Review the evidence using [references/review-rubric.md](references/review-rubric.md):
1. **Correctness Issues:** Check boundary conditions, `None`/null/empty inputs, error propagation, state mutations, path/security boundaries, and any failing repo checks.
2. **Unnecessary Complexity:** Flag newly invented helpers that duplicate existing utilities, single-use wrappers, deep nesting, or bloated abstractions.
   - **Mandatory Proof Rule:** Every complexity or bloat suggestion MUST include:
     - **Before** — the current over-complex code
     - **After** — the concrete simpler replacement
     - **Edge-Case Check** — explicit verification that all validation, error handling, and edge cases remain identical
   - Never recommend a "simpler" rewrite that silently drops edge-case guards or error checks.
3. **Verified OK:** If the change is sound and concise, state so directly—do not invent busywork findings on clean code.

## 4. Show Diffs in the Editor Diff Checker
Always let the user inspect exact line-by-line changes visually:
- **MCP:** Call `show_diff_in_editor(repo_path=".", backup_id="<id>")` or compare `left_path` / `right_path`.
- **CLI:** `python -m ai_code_guard diff --repo . --backup-id <id>` (or `--left <path> --right <path>`).

When running headless, return the generated unified diff and `change.patch` path.

## 5. Backup, Explain (`CHANGE_LOG.md`), or Remove Unnecessary Edits
Record backups under `<repo>/.review-backups/` so nothing is lost:
- **Create / complete backup:**
  - **MCP:** `create_backup_record(repo_path=".", files=[...], summary="...", why="...")`
  - **CLI:** `python -m ai_code_guard backup --repo . --files ... --summary "..." --why "..."`
  - Preserves `original/` (`git HEAD` or pre-edit copy), optional `pre_cleanup/` (before simplifying an AI draft), `after/`, `change.patch`, `MANIFEST.json`, and a plain-English `CHANGE_LOG.md` explaining **what the previous code was**, **what changed**, and **why**.
- **Cleanly remove unnecessary AI edits:**
  - **MCP:** `restore_backup(repo_path=".", backup_id="<id>", target_stage="original")`
  - **CLI:** `python -m ai_code_guard restore --repo . <backup_id> --stage original`
  - Restores `original/` files and removes untracked files introduced only by the unnecessary AI edit (taking a safety backup first by default).

## 6. Cross-Model Second Opinion (Explicit Opt-In Only)
- **Never** call external model APIs silently during routine always-on checks.
- Call `cross_check_review` (MCP) or `python -m ai_code_guard review` **only when the user explicitly requests a cross-model second opinion** (Gemini / GPT / Claude) or when the repository explicitly opts in.
- Secrets are redacted before prompt dispatch; if no API keys (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`) are configured, fall back cleanly to local inspection facts.

## References
- Review checklist & bloat rubric: [references/review-rubric.md](references/review-rubric.md)
- Cross-tool wrappers, MCP tools & CLI reference: [references/tool-wrappers.md](references/tool-wrappers.md)
