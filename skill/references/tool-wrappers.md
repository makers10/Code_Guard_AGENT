# Cross-Tool Wrappers, MCP Tools & CLI Reference

AI Code Guard installs from a single master copy in `skill/` into all supported coding assistants via `scripts/sync_everywhere.py`.

## Installed Locations

| Tool | Global Targets | Project Targets (`--project <repo>`) | Activation |
| --- | --- | --- | --- |
| **Antigravity** | `~/.gemini/config/skills/ai-code-guard/` (optional `~/.gemini/config/GEMINI.md`) | `.agents/skills/ai-code-guard/` | Skill + optional delimited `GEMINI.md` block |
| **Codex / Shared** | `~/.agents/skills/ai-code-guard/` | `.agents/skills/ai-code-guard/`, `AGENTS.md` (with `--update-agents-md`) | Skill + delimited `<!-- ai-code-guard:start -->` block |
| **Cursor** | — | `.cursor/rules/ai-code-guard.mdc` | `alwaysApply: true` rule frontmatter |
| **Kiro** | `~/.kiro/skills/ai-code-guard/`, `~/.kiro/steering/ai-code-guard.md` | `.kiro/steering/ai-code-guard.md` | `inclusion: always` steering frontmatter |
| **Claude** | `~/.claude/skills/ai-code-guard/` | — | Portable `SKILL.md` |

## MCP Server Registration (`--with-mcp`)

`sync_everywhere.py --with-mcp` backs up existing MCP JSON files before merging:

```json
{
  "mcpServers": {
    "ai-code-guard": {
      "command": "<python-executable>",
      "args": ["-m", "ai_code_guard", "mcp"],
      "env": {
        "PYTHONPATH": "<repo>/src"
      }
    }
  }
}
```

Targets:
- `~/.gemini/config/mcp_config.json` (always updated/created when `--with-mcp` is set)
- `~/.kiro/settings/mcp.json` (updated if file or `~/.kiro/settings/` exists)
- `<project>/.cursor/mcp.json` (updated if file or pre-existing `<project>/.cursor/` exists)

## MCP Tools Exposed

1. `inspect_changes(repo_path=".", target="working", files=None, run_checks=True, check_cmd=None)`
   - Zero-key local inspection: diff, duplicate-helper matches, complexity signals, and test/lint checks.
2. `cross_check_review(repo_path=".", target="working", models=None, context_notes="", run_checks=True, do_redact=True)`
   - **On explicit user request or repo opt-in only.** Sends secret-redacted inspection prompt to configured providers (`gemini`, `openai`, `anthropic`) or falls back to local-only instructions if no API keys are set.
3. `create_backup_record(repo_path=".", files=[...], summary="...", why="...", model_used="local", phase="complete", capture_git_head=True, backup_id=None, backup_dir=None)`
   - Writes `original/`, optional `pre_cleanup/`, `after/`, `change.patch`, `MANIFEST.json`, `CHANGE_LOG.md`, and appends `.review-backups/INDEX.md`.
4. `show_diff_in_editor(repo_path=".", left_path=None, right_path=None, backup_id=None, left_stage="original", right_stage="after", editor=None, dry_run=False, backup_dir=None)`
   - Launches `<editor> --diff <left> <right>` (`antigravity`, `cursor`, `kiro`, `code`, or `AI_CODE_GUARD_EDITOR`), or returns unified diff / `change.patch` when headless.
5. `restore_backup(repo_path=".", backup_id="...", target_stage="original", safety_backup=True, backup_dir=None)`
   - Restores `original` or `pre_cleanup` snapshots and removes untracked files created by an unnecessary AI edit.

## CLI Equivalents

Run with `PYTHONPATH=<repo>/src` (or installed `ai-code-guard` script):

- `python -m ai_code_guard inspect --repo .`
- `python -m ai_code_guard review --repo . --models gemini openai anthropic`
- `python -m ai_code_guard backup --repo . --files path/to/file.py --summary "..." --why "..."`
- `python -m ai_code_guard diff --repo . --backup-id <id>`
- `python -m ai_code_guard restore --repo . <backup_id> --stage original`
- `python -m ai_code_guard mcp --repo .`
