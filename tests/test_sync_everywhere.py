"""Tests for cross-tool skill, rule, and MCP sync installer."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.sync_everywhere import SyncReport, main, sync


class TestSyncEverywhere(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.proj = self.root / "project"
        self.home.mkdir()
        self.proj.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_syncs_global_project_and_mcp_safely_preserving_existing_servers(self) -> None:
        gemini_cfg_dir = self.home / ".gemini" / "config"
        gemini_cfg_dir.mkdir(parents=True)
        mcp_path = gemini_cfg_dir / "mcp_config.json"
        original_mcp = {
            "extraKey": "keep-me",
            "mcpServers": {"other": {"command": "x", "args": ["--flag"]}},
        }
        mcp_path.write_text(json.dumps(original_mcp, indent=2), encoding="utf-8")

        agents_path = self.proj / "AGENTS.md"
        agents_path.write_text("# Project Agents\n\nExisting team notes.\n", encoding="utf-8")

        report = sync(
            home_dir=self.home,
            project_dir=self.proj,
            with_mcp=True,
            update_agents_md=True,
            dry_run=False,
        )

        self.assertIsInstance(report, SyncReport)
        self.assertFalse(report.dry_run)

        # Global skill copies
        for skill_root in (
            self.home / ".gemini" / "config" / "skills" / "ai-code-guard",
            self.home / ".agents" / "skills" / "ai-code-guard",
            self.home / ".kiro" / "skills" / "ai-code-guard",
            self.home / ".claude" / "skills" / "ai-code-guard",
        ):
            self.assertTrue((skill_root / "SKILL.md").is_file(), msg=f"Missing {skill_root}")
            self.assertTrue((skill_root / "references" / "review-rubric.md").is_file())
            self.assertTrue((skill_root / "references" / "tool-wrappers.md").is_file())

        # Kiro global steering
        kiro_global_steering = self.home / ".kiro" / "steering" / "ai-code-guard.md"
        self.assertTrue(kiro_global_steering.is_file())
        self.assertIn("inclusion: always", kiro_global_steering.read_text(encoding="utf-8"))

        # Project targets
        self.assertTrue((self.proj / ".agents" / "skills" / "ai-code-guard" / "SKILL.md").is_file())
        cursor_rule = self.proj / ".cursor" / "rules" / "ai-code-guard.mdc"
        self.assertTrue(cursor_rule.is_file())
        self.assertIn("alwaysApply: true", cursor_rule.read_text(encoding="utf-8"))

        kiro_proj_steering = self.proj / ".kiro" / "steering" / "ai-code-guard.md"
        self.assertTrue(kiro_proj_steering.is_file())
        self.assertIn("inclusion: always", kiro_proj_steering.read_text(encoding="utf-8"))

        agents_text = agents_path.read_text(encoding="utf-8")
        self.assertIn("# Project Agents", agents_text)
        self.assertIn("Existing team notes.", agents_text)
        self.assertIn("<!-- ai-code-guard:start -->", agents_text)
        self.assertIn("<!-- ai-code-guard:end -->", agents_text)

        # MCP config backup + merge
        backups = list(gemini_cfg_dir.glob("mcp_config.json.bak*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding="utf-8")), original_mcp)

        merged_mcp = json.loads(mcp_path.read_text(encoding="utf-8"))
        self.assertEqual(merged_mcp["extraKey"], "keep-me")
        self.assertEqual(merged_mcp["mcpServers"]["other"], {"command": "x", "args": ["--flag"]})
        guard_entry = merged_mcp["mcpServers"]["ai-code-guard"]
        self.assertEqual(guard_entry["command"], sys.executable)
        self.assertEqual(guard_entry["args"], ["-m", "ai_code_guard", "mcp"])
        self.assertTrue(guard_entry["env"]["PYTHONPATH"].endswith("src"))

        # Optional Kiro & Cursor MCP files should not be created when absent
        self.assertFalse((self.home / ".kiro" / "settings" / "mcp.json").exists())
        self.assertFalse((self.proj / ".cursor" / "mcp.json").exists())

    def test_merges_optional_kiro_and_cursor_mcp_only_when_present(self) -> None:
        kiro_settings = self.home / ".kiro" / "settings"
        kiro_settings.mkdir(parents=True)
        kiro_mcp = kiro_settings / "mcp.json"
        kiro_mcp.write_text(
            json.dumps({"mcpServers": {"kiroOther": {"command": "k"}}}),
            encoding="utf-8",
        )

        cursor_dir = self.proj / ".cursor"
        cursor_dir.mkdir(parents=True)
        cursor_mcp = cursor_dir / "mcp.json"
        cursor_mcp.write_text(
            json.dumps({"mcpServers": {"cursorOther": {"command": "c"}}}),
            encoding="utf-8",
        )

        sync(home_dir=self.home, project_dir=self.proj, with_mcp=True, dry_run=False)

        kiro_merged = json.loads(kiro_mcp.read_text(encoding="utf-8"))
        self.assertIn("kiroOther", kiro_merged["mcpServers"])
        self.assertIn("ai-code-guard", kiro_merged["mcpServers"])
        self.assertEqual(len(list(kiro_settings.glob("mcp.json.bak*"))), 1)

        cursor_merged = json.loads(cursor_mcp.read_text(encoding="utf-8"))
        self.assertIn("cursorOther", cursor_merged["mcpServers"])
        self.assertIn("ai-code-guard", cursor_merged["mcpServers"])
        self.assertEqual(len(list(cursor_dir.glob("mcp.json.bak*"))), 1)

    def test_agents_md_updates_delimited_block_in_place_and_respects_flag(self) -> None:
        agents_path = self.proj / "AGENTS.md"
        agents_path.write_text(
            "# Header\n\n"
            "<!-- ai-code-guard:start -->\nOLD STALE BLOCK\n<!-- ai-code-guard:end -->\n\n"
            "## Footer\nKeep this.\n",
            encoding="utf-8",
        )

        # Flag False must not touch AGENTS.md
        sync(home_dir=self.home, project_dir=self.proj, update_agents_md=False, dry_run=False)
        self.assertIn("OLD STALE BLOCK", agents_path.read_text(encoding="utf-8"))

        # Flag True replaces only the delimited section
        sync(home_dir=self.home, project_dir=self.proj, update_agents_md=True, dry_run=False)
        updated = agents_path.read_text(encoding="utf-8")
        self.assertNotIn("OLD STALE BLOCK", updated)
        self.assertTrue(updated.startswith("# Header\n\n"))
        self.assertTrue(updated.endswith("\n\n## Footer\nKeep this.\n"))
        self.assertEqual(updated.count("<!-- ai-code-guard:start -->"), 1)
        self.assertEqual(updated.count("<!-- ai-code-guard:end -->"), 1)

    def test_dry_run_writes_nothing_and_populates_planned_actions(self) -> None:
        gemini_cfg_dir = self.home / ".gemini" / "config"
        gemini_cfg_dir.mkdir(parents=True)
        mcp_path = gemini_cfg_dir / "mcp_config.json"
        original_text = json.dumps({"mcpServers": {"other": {"command": "x"}}})
        mcp_path.write_text(original_text, encoding="utf-8")

        report = sync(
            home_dir=self.home,
            project_dir=self.proj,
            with_mcp=True,
            update_agents_md=True,
            dry_run=True,
        )

        self.assertTrue(report.dry_run)
        self.assertGreater(len(report.actions), 0)
        self.assertFalse((self.home / ".gemini" / "config" / "skills").exists())
        self.assertFalse((self.home / ".agents").exists())
        self.assertFalse((self.home / ".kiro").exists())
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.proj / ".cursor").exists())
        self.assertFalse((self.proj / "AGENTS.md").exists())
        self.assertEqual(mcp_path.read_text(encoding="utf-8"), original_text)
        self.assertEqual(list(gemini_cfg_dir.glob("mcp_config.json.bak*")), [])

    def test_repeated_sync_is_idempotent(self) -> None:
        gemini_cfg_dir = self.home / ".gemini" / "config"
        gemini_cfg_dir.mkdir(parents=True)
        (gemini_cfg_dir / "mcp_config.json").write_text('{"mcpServers": {}}', encoding="utf-8")

        first = sync(
            home_dir=self.home,
            project_dir=self.proj,
            with_mcp=True,
            update_agents_md=True,
            dry_run=False,
        )
        second = sync(
            home_dir=self.home,
            project_dir=self.proj,
            with_mcp=True,
            update_agents_md=True,
            dry_run=False,
        )

        self.assertTrue(any(a.changed for a in first.actions))
        self.assertFalse(any(a.changed for a in second.actions))
        self.assertEqual(len(list(gemini_cfg_dir.glob("mcp_config.json.bak*"))), 1)
        self.assertEqual(second.backups_created, [])

    def test_cli_main_dry_run_and_apply(self) -> None:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main(
                [
                    "--home",
                    str(self.home),
                    "--project",
                    str(self.proj),
                    "--with-mcp",
                    "--update-agents-md",
                    "--dry-run",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertIn("dry-run", buf.getvalue().lower())
        self.assertFalse((self.home / ".kiro").exists())

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = main(
                [
                    "--home",
                    str(self.home),
                    "--project",
                    str(self.proj),
                    "--with-mcp",
                    "--update-agents-md",
                ]
            )
        self.assertEqual(rc2, 0)
        self.assertTrue((self.home / ".kiro" / "steering" / "ai-code-guard.md").is_file())

    def test_empty_preexisting_cursor_dir_receives_mcp_json(self) -> None:
        (self.proj / ".cursor").mkdir()
        sync(home_dir=self.home, project_dir=self.proj, with_mcp=True, dry_run=False)
        cursor_mcp = self.proj / ".cursor" / "mcp.json"
        self.assertTrue(cursor_mcp.is_file())
        data = json.loads(cursor_mcp.read_text(encoding="utf-8"))
        self.assertIn("ai-code-guard", data["mcpServers"])

    def test_update_gemini_md_flag_inserts_delimited_section(self) -> None:
        gemini_md = self.home / ".gemini" / "config" / "GEMINI.md"
        gemini_md.parent.mkdir(parents=True)
        gemini_md.write_text("# Global Instructions\n", encoding="utf-8")

        sync(home_dir=self.home, update_gemini_md=True, dry_run=False)
        text = gemini_md.read_text(encoding="utf-8")
        self.assertIn("# Global Instructions", text)
        self.assertIn("<!-- ai-code-guard:start -->", text)
        self.assertIn("<!-- ai-code-guard:end -->", text)

    def test_error_paths_raise_without_clobbering_files(self) -> None:
        with self.assertRaises(FileNotFoundError):
            sync(home_dir=self.home, project_dir=self.root / "does-not-exist")

        agents_path = self.proj / "AGENTS.md"
        bad_agents = "<!-- ai-code-guard:start -->\nunclosed"
        agents_path.write_text(bad_agents, encoding="utf-8")
        with self.assertRaises(ValueError):
            sync(home_dir=self.home, project_dir=self.proj, update_agents_md=True)
        self.assertEqual(agents_path.read_text(encoding="utf-8"), bad_agents)

        mcp_path = self.home / ".gemini" / "config" / "mcp_config.json"
        mcp_path.parent.mkdir(parents=True, exist_ok=True)
        mcp_path.write_text("{not valid json", encoding="utf-8")
        with self.assertRaises(ValueError):
            sync(home_dir=self.home, with_mcp=True)
        self.assertEqual(mcp_path.read_text(encoding="utf-8"), "{not valid json")


if __name__ == "__main__":
    unittest.main()
