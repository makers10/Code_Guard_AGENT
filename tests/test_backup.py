import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_code_guard.backup import (
    BackupRecord,
    RestoreResult,
    create_backup_record,
    list_backups,
    restore_backup,
)


def _run_git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def _init_git_repo(repo: Path) -> None:
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "test@example.com")
    _run_git(repo, "config", "user.name", "Test User")


class TestBackup(unittest.TestCase):
    def test_captures_git_head_and_removes_unnecessary_untracked_file_on_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "main.py").write_text("v1", encoding="utf-8")
            _run_git(repo, "add", "main.py")
            _run_git(repo, "commit", "-m", "initial")

            (repo / "main.py").write_text("v2", encoding="utf-8")
            (repo / "extra_wrapper.py").write_text(
                "class Wrapper:\n    pass\n", encoding="utf-8"
            )

            rec = create_backup_record(
                repo,
                ["main.py", "extra_wrapper.py"],
                summary="Remove bloated wrapper",
                why="Unnecessary AI abstraction",
            )
            self.assertIsInstance(rec, BackupRecord)
            entry_dir = Path(rec.backup_dir)
            self.assertTrue((entry_dir / "CHANGE_LOG.md").exists())
            self.assertTrue((entry_dir / "change.patch").exists())
            self.assertTrue((entry_dir / "MANIFEST.json").exists())
            self.assertTrue((repo / ".review-backups" / "INDEX.md").exists())
            self.assertEqual(
                (entry_dir / "original" / "main.py").read_text(encoding="utf-8"), "v1"
            )
            self.assertEqual(
                (entry_dir / "pre_cleanup" / "main.py").read_text(encoding="utf-8"), "v2"
            )
            self.assertTrue((entry_dir / "pre_cleanup" / "extra_wrapper.py").exists())

            changelog = (entry_dir / "CHANGE_LOG.md").read_text(encoding="utf-8")
            self.assertIn("Previous Code", changelog)
            self.assertIn("What Changed", changelog)
            self.assertIn("Why It Changed", changelog)
            self.assertIn("Model/Reviewer", changelog)
            self.assertIn("Restore Command", changelog)
            self.assertIn(rec.backup_id, changelog)

            res = restore_backup(repo, rec.backup_id, target_stage="original")
            self.assertIsInstance(res, RestoreResult)
            self.assertEqual((repo / "main.py").read_text(encoding="utf-8"), "v1")
            self.assertFalse((repo / "extra_wrapper.py").exists())
            self.assertIn("extra_wrapper.py", res.removed_untracked_files)
            self.assertIn("main.py", res.restored_files)
            self.assertIsNotNone(res.safety_backup_id)

            # Safety backup preserves the discarded v2 draft so it can still be recovered.
            assert res.safety_backup_id is not None
            restore_backup(
                repo, res.safety_backup_id, target_stage="original", safety_backup=False
            )
            self.assertEqual((repo / "main.py").read_text(encoding="utf-8"), "v2")
            self.assertTrue((repo / "extra_wrapper.py").exists())

    def test_rejects_path_outside_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            outside = base / "outside.py"
            outside.write_text("secret = 1\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                create_backup_record(repo, ["../outside.py"], summary="x", why="y")

            with self.assertRaises(ValueError):
                create_backup_record(repo, [str(outside)], summary="x", why="y")

            with self.assertRaises(ValueError):
                restore_backup(repo, "../escape")

            # Tampered MANIFEST.json with path traversal must also be rejected.
            (repo / "ok.py").write_text("x = 1\n", encoding="utf-8")
            rec = create_backup_record(repo, ["ok.py"], summary="ok", why="ok")
            manifest_path = Path(rec.backup_dir) / "MANIFEST.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["files"][0]["path"] = "../outside.py"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            with self.assertRaises(ValueError):
                restore_backup(repo, rec.backup_id, safety_backup=False)

    def test_two_phase_before_and_after_and_restore_pre_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "app.py").write_text("orig = 1\n", encoding="utf-8")
            _run_git(repo, "add", "app.py")
            _run_git(repo, "commit", "-m", "initial")

            (repo / "app.py").write_text("ai_draft = 2\n", encoding="utf-8")
            (repo / "new_helper.py").write_text("def dup():\n    return 1\n", encoding="utf-8")

            rec_before = create_backup_record(
                repo,
                ["app.py", "new_helper.py"],
                summary="Simplify AI draft",
                why="Removed redundant helper",
                model_used="gemini",
                phase="before",
            )
            entry_dir = Path(rec_before.backup_dir)
            self.assertTrue((entry_dir / "MANIFEST.json").exists())
            self.assertEqual(
                (entry_dir / "original" / "app.py").read_text(encoding="utf-8"), "orig = 1\n"
            )
            self.assertEqual(
                (entry_dir / "pre_cleanup" / "app.py").read_text(encoding="utf-8"),
                "ai_draft = 2\n",
            )
            self.assertFalse((entry_dir / "CHANGE_LOG.md").exists())

            # Apply cleanup edits on disk.
            (repo / "app.py").write_text("clean = 3\n", encoding="utf-8")
            (repo / "new_helper.py").unlink()

            rec_after = create_backup_record(
                repo,
                ["app.py", "new_helper.py"],
                summary="Simplify AI draft",
                why="Removed redundant helper",
                model_used="gemini",
                phase="after",
                backup_id=rec_before.backup_id,
            )
            self.assertEqual(rec_after.backup_id, rec_before.backup_id)
            self.assertTrue((entry_dir / "CHANGE_LOG.md").exists())
            self.assertEqual(
                (entry_dir / "after" / "app.py").read_text(encoding="utf-8"), "clean = 3\n"
            )
            patch_text = (entry_dir / "change.patch").read_text(encoding="utf-8")
            self.assertIn("-orig = 1", patch_text)
            self.assertIn("+clean = 3", patch_text)
            changelog = (entry_dir / "CHANGE_LOG.md").read_text(encoding="utf-8")
            self.assertIn("gemini", changelog)
            self.assertIn("Removed redundant helper", changelog)
            index_text = (repo / ".review-backups" / "INDEX.md").read_text(encoding="utf-8")
            self.assertIn(rec_after.backup_id, index_text)

            res = restore_backup(
                repo, rec_after.backup_id, target_stage="pre_cleanup", safety_backup=False
            )
            self.assertIsNone(res.safety_backup_id)
            self.assertEqual((repo / "app.py").read_text(encoding="utf-8"), "ai_draft = 2\n")
            self.assertEqual(
                (repo / "new_helper.py").read_text(encoding="utf-8"),
                "def dup():\n    return 1\n",
            )

    def test_non_git_and_zero_commit_fallback_and_list_backups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            non_git = Path(tmp) / "nongit"
            non_git.mkdir()
            (non_git / "sample.py").write_text("before = True\n", encoding="utf-8")

            rec = create_backup_record(
                non_git, ["sample.py"], summary="Local snapshot", why="Pre-edit save"
            )
            (non_git / "sample.py").write_text("after = False\n", encoding="utf-8")
            restore_backup(non_git, rec.backup_id, target_stage="original", safety_backup=False)
            self.assertEqual(
                (non_git / "sample.py").read_text(encoding="utf-8"), "before = True\n"
            )

            backups = list_backups(non_git)
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0]["backup_id"], rec.backup_id)
            self.assertEqual(backups[0]["files"], ["sample.py"])

            zero_git = Path(tmp) / "zerogit"
            zero_git.mkdir()
            _init_git_repo(zero_git)
            (zero_git / "init.py").write_text("v0\n", encoding="utf-8")
            rec2 = create_backup_record(
                zero_git, ["init.py"], summary="Zero commit test", why="No HEAD yet"
            )
            (zero_git / "init.py").write_text("v1\n", encoding="utf-8")
            restore_backup(zero_git, rec2.backup_id, target_stage="original", safety_backup=False)
            self.assertEqual((zero_git / "init.py").read_text(encoding="utf-8"), "v0\n")

    def test_backup_dir_arg_and_env_var_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            (repo / "a.py").write_text("a = 1\n", encoding="utf-8")

            explicit_dir = base / "explicit-backups"
            rec_explicit = create_backup_record(
                repo, ["a.py"], summary="Explicit", why="Test arg", backup_dir=explicit_dir
            )
            self.assertTrue(Path(rec_explicit.backup_dir).is_relative_to(explicit_dir.resolve()))
            self.assertEqual(len(list_backups(repo, backup_dir=explicit_dir)), 1)

            env_dir = base / "env-backups"
            with patch.dict(os.environ, {"AI_CODE_GUARD_BACKUP_DIR": str(env_dir)}):
                rec_env = create_backup_record(
                    repo, ["a.py"], summary="Env", why="Test env"
                )
                self.assertTrue(Path(rec_env.backup_dir).is_relative_to(env_dir.resolve()))
                self.assertEqual(len(list_backups(repo)), 1)
                (repo / "a.py").write_text("a = 99\n", encoding="utf-8")
                restore_backup(repo, rec_env.backup_id, safety_backup=False)
                self.assertEqual((repo / "a.py").read_text(encoding="utf-8"), "a = 1\n")

    def test_utf8_and_binary_file_backup_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "text.py").write_text("label = 'café — π'\n", encoding="utf-8")
            raw_bytes = b"\x89PNG\r\n\x1a\n\x00\x01\xff"
            (repo / "img.bin").write_bytes(raw_bytes)

            rec_before = create_backup_record(
                repo,
                ["text.py", "img.bin"],
                summary="Mixed files",
                why="UTF-8 and binary",
                phase="before",
            )
            (repo / "text.py").write_text("label = 'updated — Ω'\n", encoding="utf-8")
            (repo / "img.bin").write_bytes(b"\x00\x00\xff")
            rec = create_backup_record(
                repo,
                ["text.py", "img.bin"],
                summary="Mixed files",
                why="UTF-8 and binary",
                phase="after",
                backup_id=rec_before.backup_id,
            )
            patch_text = Path(rec.patch_path).read_text(encoding="utf-8")
            self.assertIn("Binary files", patch_text)
            self.assertIn("café — π", patch_text)

            restore_backup(repo, rec.backup_id, safety_backup=False)
            self.assertEqual(
                (repo / "text.py").read_text(encoding="utf-8"), "label = 'café — π'\n"
            )
            self.assertEqual((repo / "img.bin").read_bytes(), raw_bytes)

    def test_subdirectory_of_git_repo_captures_and_restores_correct_head_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            monorepo = Path(tmp) / "monorepo"
            monorepo.mkdir()
            _init_git_repo(monorepo)

            root_mod = monorepo / "mod.py"
            app_dir = monorepo / "packages" / "app"
            app_dir.mkdir(parents=True)
            app_mod = app_dir / "mod.py"

            root_mod.write_text("ROOT_MOD = 'root-v1'\n", encoding="utf-8")
            app_mod.write_text("APP_MOD = 'app-v1'\n", encoding="utf-8")
            _run_git(monorepo, "add", ".")
            _run_git(monorepo, "commit", "-m", "initial monorepo")

            # AI edits packages/app/mod.py
            app_mod.write_text("APP_MOD = 'app-v2-bloated'\n", encoding="utf-8")

            rec = create_backup_record(
                app_dir,
                ["mod.py"],
                summary="Revert app mod bloat",
                why="Unnecessary edit in package subdir",
            )
            self.assertEqual(
                (Path(rec.backup_dir) / "original" / "mod.py").read_text(encoding="utf-8"),
                "APP_MOD = 'app-v1'\n",
            )
            res = restore_backup(app_dir, rec.backup_id, target_stage="original", safety_backup=False)
            self.assertTrue(app_mod.exists())
            self.assertEqual(app_mod.read_text(encoding="utf-8"), "APP_MOD = 'app-v1'\n")
            self.assertEqual(res.restored_files, ["mod.py"])
            self.assertEqual(res.removed_untracked_files, [])

    def test_crlf_file_patch_does_not_corrupt_line_endings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            target = repo / "crlf.py"
            target.write_bytes(b"line1 = 1\r\nline2 = 2\r\n")

            rec_before = create_backup_record(
                repo,
                ["crlf.py"],
                summary="Update CRLF file",
                why="Preserve clean patch line endings",
                phase="before",
            )
            target.write_bytes(b"line1 = 1\r\nline2 = 99\r\n")
            rec = create_backup_record(
                repo,
                ["crlf.py"],
                summary="Update CRLF file",
                why="Preserve clean patch line endings",
                phase="after",
                backup_id=rec_before.backup_id,
            )
            patch_bytes = Path(rec.patch_path).read_bytes()
            self.assertNotIn(b"\r\r\n", patch_bytes)
            self.assertIn(b"-line2 = 2", patch_bytes)
            self.assertIn(b"+line2 = 99", patch_bytes)

    def test_after_phase_snapshots_git_head_for_existing_tracked_file_omitted_from_before(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "tracked.py").write_text("head_v = 1\n", encoding="utf-8")
            (repo / "other.py").write_text("other = 1\n", encoding="utf-8")
            _run_git(repo, "add", ".")
            _run_git(repo, "commit", "-m", "initial")

            (repo / "other.py").write_text("other = 2\n", encoding="utf-8")
            rec_before = create_backup_record(
                repo,
                ["other.py"],
                summary="Two-phase omitted tracked file",
                why="Verify late-added tracked file restores to HEAD",
                phase="before",
            )

            # Edit tracked.py after phase="before" and include it + a genuinely new file in phase="after".
            (repo / "tracked.py").write_text("head_v = 99\n", encoding="utf-8")
            (repo / "brand_new.py").write_text("fresh = True\n", encoding="utf-8")
            rec_after = create_backup_record(
                repo,
                ["other.py", "tracked.py", "brand_new.py"],
                summary="Two-phase omitted tracked file",
                why="Verify late-added tracked file restores to HEAD",
                phase="after",
                backup_id=rec_before.backup_id,
            )

            entry_dir = Path(rec_after.backup_dir)
            manifest = json.loads((entry_dir / "MANIFEST.json").read_text(encoding="utf-8"))
            by_path = {entry["path"]: entry for entry in manifest["files"]}
            self.assertFalse(by_path["tracked.py"]["newly_added"])
            self.assertEqual(by_path["tracked.py"]["original_source"], "git_head")
            self.assertTrue(by_path["brand_new.py"]["newly_added"])
            self.assertEqual(by_path["brand_new.py"]["original_source"], "none")
            self.assertEqual(
                (entry_dir / "original" / "tracked.py").read_text(encoding="utf-8"),
                "head_v = 1\n",
            )

            res = restore_backup(
                repo, rec_after.backup_id, target_stage="original", safety_backup=False
            )
            self.assertTrue((repo / "tracked.py").exists())
            self.assertEqual((repo / "tracked.py").read_text(encoding="utf-8"), "head_v = 1\n")
            self.assertIn("tracked.py", res.restored_files)
            self.assertFalse((repo / "brand_new.py").exists())
            self.assertIn("brand_new.py", res.removed_untracked_files)


if __name__ == "__main__":
    unittest.main()
