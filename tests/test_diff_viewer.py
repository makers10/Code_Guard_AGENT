import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from ai_code_guard.backup import create_backup_record, restore_backup
from ai_code_guard.diff_viewer import (
    DiffViewResult,
    detect_editor_cmd,
    show_backup_diff,
    show_diff_in_editor,
)


class TestDetectEditorCmd(unittest.TestCase):
    def test_auto_detect_prefers_antigravity_then_cursor_kiro_code(self) -> None:
        which_map = {
            "antigravity": None,
            "cursor": r"C:\Tools\cursor.cmd",
            "kiro": r"C:\Tools\kiro.cmd",
            "code": r"C:\Tools\code.cmd",
        }
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AI_CODE_GUARD_EDITOR", None)
            with patch("ai_code_guard.diff_viewer.shutil.which", side_effect=which_map.get):
                detected = detect_editor_cmd()
        self.assertEqual(detected, ("cursor", [r"C:\Tools\cursor.cmd"]))

    def test_auto_detect_finds_windows_cmd_shim(self) -> None:
        which_map = {
            "antigravity": None,
            "cursor": None,
            "kiro": r"C:\Users\dev\AppData\Local\Programs\Kiro\bin\kiro.CMD",
            "code": r"C:\Users\dev\AppData\Local\Programs\Microsoft VS Code\bin\code.CMD",
        }
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AI_CODE_GUARD_EDITOR", None)
            with patch("ai_code_guard.diff_viewer.shutil.which", side_effect=which_map.get):
                detected = detect_editor_cmd()
        self.assertEqual(
            detected,
            ("kiro", [r"C:\Users\dev\AppData\Local\Programs\Kiro\bin\kiro.CMD"]),
        )

    def test_preferred_overrides_env_and_autodetect(self) -> None:
        def fake_which(name: str) -> str | None:
            if name == "code":
                return r"C:\VSCode\code.cmd"
            if name == "cursor":
                return r"C:\Cursor\cursor.cmd"
            return None

        with patch.dict(os.environ, {"AI_CODE_GUARD_EDITOR": "cursor"}, clear=False):
            with patch("ai_code_guard.diff_viewer.shutil.which", side_effect=fake_which):
                detected = detect_editor_cmd(preferred="code")
        self.assertEqual(detected, ("code", [r"C:\VSCode\code.cmd"]))

    def test_env_override_supports_extra_flags(self) -> None:
        def fake_which(name: str) -> str | None:
            if name == "code":
                return r"C:\VSCode\code.cmd"
            return None

        with patch.dict(
            os.environ, {"AI_CODE_GUARD_EDITOR": "code --reuse-window"}, clear=False
        ):
            with patch("ai_code_guard.diff_viewer.shutil.which", side_effect=fake_which):
                detected = detect_editor_cmd()
        self.assertEqual(detected, ("code", [r"C:\VSCode\code.cmd", "--reuse-window"]))

    def test_returns_none_when_no_editor_available(self) -> None:
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AI_CODE_GUARD_EDITOR", None)
            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                self.assertIsNone(detect_editor_cmd())

    def test_returns_none_when_preferred_editor_not_found(self) -> None:
        with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
            self.assertIsNone(detect_editor_cmd(preferred="nonexistent-editor"))


class TestShowDiffInEditor(unittest.TestCase):
    def test_dry_run_builds_diff_command_and_unified_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            a = repo / "a.py"
            b = repo / "b.py"
            a.write_text("x = 1\n", encoding="utf-8")
            b.write_text("x = 2\n", encoding="utf-8")

            with patch(
                "ai_code_guard.diff_viewer.shutil.which",
                return_value=r"C:\VSCode\code.cmd",
            ):
                with patch("ai_code_guard.diff_viewer.subprocess.Popen") as mock_popen:
                    res = show_diff_in_editor(repo, a, b, editor="code", dry_run=True)

            self.assertIsInstance(res, DiffViewResult)
            self.assertFalse(res.launched)
            self.assertEqual(res.editor, "code")
            self.assertEqual(
                res.command,
                [r"C:\VSCode\code.cmd", "--diff", str(a.resolve()), str(b.resolve())],
            )
            self.assertIn("--diff", res.command)
            self.assertIn("-x = 1", res.unified_diff)
            self.assertIn("+x = 2", res.unified_diff)
            mock_popen.assert_not_called()

    def test_launches_editor_without_blocking_when_not_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            a = repo / "a.py"
            b = repo / "b.py"
            a.write_text("old\n", encoding="utf-8")
            b.write_text("new\n", encoding="utf-8")

            with patch(
                "ai_code_guard.diff_viewer.shutil.which",
                return_value=r"C:\Kiro\kiro.cmd",
            ):
                with patch(
                    "ai_code_guard.diff_viewer.subprocess.Popen",
                    return_value=MagicMock(),
                ) as mock_popen:
                    res = show_diff_in_editor(repo, a, b, editor="kiro", dry_run=False)

            self.assertTrue(res.launched)
            self.assertEqual(res.editor, "kiro")
            self.assertEqual(
                res.command,
                [r"C:\Kiro\kiro.cmd", "--diff", str(a.resolve()), str(b.resolve())],
            )
            mock_popen.assert_called_once()
            spawned_cmd = mock_popen.call_args[0][0]
            self.assertEqual(spawned_cmd, res.command)

    def test_falls_back_to_unified_diff_when_no_editor_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            a = repo / "a.py"
            b = repo / "b.py"
            a.write_text("line1\n", encoding="utf-8")
            b.write_text("line2\n", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("AI_CODE_GUARD_EDITOR", None)
                with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                    res = show_diff_in_editor(repo, a, b, dry_run=False)

            self.assertFalse(res.launched)
            self.assertIsNone(res.editor)
            self.assertEqual(res.command, [])
            self.assertIn("-line1", res.unified_diff)
            self.assertIn("+line2", res.unified_diff)

    def test_handles_popen_oserror_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            a = repo / "a.py"
            b = repo / "b.py"
            a.write_text("a\n", encoding="utf-8")
            b.write_text("b\n", encoding="utf-8")

            with patch(
                "ai_code_guard.diff_viewer.shutil.which",
                return_value=r"C:\VSCode\code.cmd",
            ):
                with patch(
                    "ai_code_guard.diff_viewer.subprocess.Popen",
                    side_effect=OSError("spawn failed"),
                ):
                    res = show_diff_in_editor(repo, a, b, editor="code", dry_run=False)

            self.assertFalse(res.launched)
            self.assertIn("-a", res.unified_diff)
            self.assertIn("+b", res.unified_diff)

    def test_skips_binary_files_and_decodes_invalid_utf8_with_replace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            bin_a = repo / "blob_a.bin"
            bin_b = repo / "blob_b.bin"
            bin_a.write_bytes(b"\x89PNG\x00\x01")
            bin_b.write_bytes(b"\x89PNG\x00\x02")

            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                bin_res = show_diff_in_editor(repo, bin_a, bin_b, dry_run=True)

            self.assertFalse(bin_res.launched)
            self.assertIn("Binary files", bin_res.unified_diff)
            self.assertNotIn("@@", bin_res.unified_diff)

            txt_a = repo / "latin_a.txt"
            txt_b = repo / "latin_b.txt"
            txt_a.write_bytes(b"caf\xe9\n")
            txt_b.write_bytes(b"caf\xe9 au lait\n")

            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                txt_res = show_diff_in_editor(repo, txt_a, txt_b, dry_run=True)

            self.assertIn("-caf\ufffd", txt_res.unified_diff)
            self.assertIn("+caf\ufffd au lait", txt_res.unified_diff)

    def test_handles_files_without_trailing_newline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            a = repo / "a.py"
            b = repo / "b.py"
            a.write_text("x = 1", encoding="utf-8")
            b.write_text("x = 2", encoding="utf-8")

            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                res = show_diff_in_editor(repo, a, b, dry_run=True)

            self.assertIn("-x = 1\n", res.unified_diff)
            self.assertIn("+x = 2\n", res.unified_diff)

    def test_rejects_relative_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            with self.assertRaises(ValueError):
                show_diff_in_editor(
                    repo, Path("../outside.py"), Path("inside.py"), dry_run=True
                )


class TestShowBackupDiff(unittest.TestCase):
    def test_compares_backup_stages_and_working_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            target = repo / "app.py"
            target.write_text("v1\n", encoding="utf-8")

            rec = create_backup_record(
                repo,
                ["app.py"],
                summary="Initial edit",
                why="Capture before stage",
                phase="before",
                capture_git_head=False,
            )
            # Simulate AI pre_cleanup -> cleanup -> after -> further working edit
            target.write_text("v2_after\n", encoding="utf-8")
            create_backup_record(
                repo,
                ["app.py"],
                summary="Cleaned edit",
                why="Removed bloat",
                phase="after",
                backup_id=rec.backup_id,
            )

            with patch(
                "ai_code_guard.diff_viewer.shutil.which",
                return_value=r"C:\VSCode\code.cmd",
            ):
                results = show_backup_diff(
                    repo,
                    rec.backup_id,
                    left_stage="original",
                    right_stage="after",
                    editor="code",
                    dry_run=True,
                )

            self.assertEqual(len(results), 1)
            self.assertFalse(results[0].launched)
            self.assertIn("-v1", results[0].unified_diff)
            self.assertIn("+v2_after", results[0].unified_diff)

            # Now modify working file further and compare after vs working
            target.write_text("v3_working\n", encoding="utf-8")
            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                working_results = show_backup_diff(
                    repo,
                    rec.backup_id,
                    left_stage="after",
                    right_stage="working",
                    dry_run=True,
                )

            self.assertEqual(len(working_results), 1)
            self.assertIn("-v2_after", working_results[0].unified_diff)
            self.assertIn("+v3_working", working_results[0].unified_diff)

    def test_handles_missing_side_for_newly_added_and_reverted_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                ["git", "config", "user.email", "test@example.com"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Test"],
                cwd=repo,
                check=True,
                capture_output=True,
            )
            tracked = repo / "main.py"
            tracked.write_text("base = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "main.py"], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
            )

            # Newly added untracked file present in after/, absent from original/
            added = repo / "new_helper.py"
            added.write_text("def helper():\n    return 42\n", encoding="utf-8")
            rec = create_backup_record(
                repo,
                ["main.py", "new_helper.py"],
                summary="Add helper",
                why="New module",
                capture_git_head=True,
            )

            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                orig_vs_after = show_backup_diff(
                    repo,
                    rec.backup_id,
                    left_stage="original",
                    right_stage="after",
                    dry_run=True,
                )

            self.assertEqual(len(orig_vs_after), 2)
            added_diff = orig_vs_after[1]
            self.assertIn("+def helper():", added_diff.unified_diff)
            self.assertIn("+    return 42", added_diff.unified_diff)

            # Restore to original removes new_helper.py from working tree;
            # comparing pre_cleanup vs working has missing right side!
            restore_backup(repo, rec.backup_id, target_stage="original", safety_backup=False)
            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                pre_vs_working = show_backup_diff(
                    repo,
                    rec.backup_id,
                    left_stage="pre_cleanup",
                    right_stage="working",
                    dry_run=True,
                )

            self.assertEqual(len(pre_vs_working), 2)
            self.assertIn("-def helper():", pre_vs_working[1].unified_diff)

            # Launching editor when one side is missing passes existing empty sentinel file
            with patch(
                "ai_code_guard.diff_viewer.shutil.which",
                return_value=r"C:\VSCode\code.cmd",
            ):
                with patch(
                    "ai_code_guard.diff_viewer.subprocess.Popen",
                    return_value=MagicMock(),
                ) as mock_popen:
                    launched = show_backup_diff(
                        repo,
                        rec.backup_id,
                        left_stage="original",
                        right_stage="after",
                        editor="code",
                        dry_run=False,
                    )
            self.assertEqual(mock_popen.call_count, 2)
            added_launch = launched[1]
            self.assertTrue(added_launch.launched)
            self.assertTrue(Path(added_launch.left_path).is_file())
            self.assertEqual(Path(added_launch.left_path).read_bytes(), b"")
            self.assertTrue(Path(added_launch.right_path).is_file())
            shutil.rmtree(Path(added_launch.left_path).parent, ignore_errors=True)

            # Both sides missing (e.g. newly added file removed before after/) does not crash
            removed_rec = create_backup_record(
                repo,
                ["vanished.py"],
                summary="Before vanished",
                why="Check both missing",
                phase="before",
                capture_git_head=True,
            )
            create_backup_record(
                repo,
                ["vanished.py"],
                summary="After vanished",
                why="Never created",
                phase="after",
                backup_id=removed_rec.backup_id,
            )
            with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                both_missing = show_backup_diff(
                    repo,
                    removed_rec.backup_id,
                    left_stage="original",
                    right_stage="after",
                    dry_run=True,
                )
            self.assertEqual(len(both_missing), 1)
            self.assertFalse(both_missing[0].launched)
            self.assertEqual(both_missing[0].unified_diff, "")

    def test_respects_custom_backup_dir_and_env_var(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            custom_backups = base / "custom_backups"
            repo.mkdir()
            (repo / "mod.py").write_text("a = 1\n", encoding="utf-8")

            rec = create_backup_record(
                repo,
                ["mod.py"],
                summary="Before",
                why="Test",
                phase="before",
                capture_git_head=False,
                backup_dir=custom_backups,
            )
            (repo / "mod.py").write_text("a = 2\n", encoding="utf-8")
            create_backup_record(
                repo,
                ["mod.py"],
                summary="After",
                why="Test",
                phase="after",
                backup_id=rec.backup_id,
                backup_dir=custom_backups,
            )

            with patch.dict(
                os.environ, {"AI_CODE_GUARD_BACKUP_DIR": str(custom_backups)}, clear=False
            ):
                with patch("ai_code_guard.diff_viewer.shutil.which", return_value=None):
                    results = show_backup_diff(repo, rec.backup_id, dry_run=True)

            self.assertEqual(len(results), 1)
            self.assertIn("-a = 1", results[0].unified_diff)
            self.assertIn("+a = 2", results[0].unified_diff)

    def test_rejects_backup_id_traversal_and_invalid_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            for bad_id in ("../evil", "..\\evil", "a/b", "C:evil", "bad\x00id", "..", ""):
                with self.assertRaises(ValueError):
                    show_backup_diff(repo, bad_id, dry_run=True)

            with self.assertRaises(ValueError):
                show_backup_diff(
                    repo, "20261214T000000Z_ok", left_stage="invalid", dry_run=True
                )

    def test_rejects_malicious_manifest_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            entry_dir = repo / ".review-backups" / "20261214T000000Z_bad"
            (entry_dir / "original").mkdir(parents=True)
            (entry_dir / "after").mkdir(parents=True)
            (entry_dir / "MANIFEST.json").write_text(
                json.dumps({"backup_id": "20261214T000000Z_bad", "files": [{"path": "../../secret.txt"}]}),
                encoding="utf-8",
            )

            with self.assertRaises(ValueError):
                show_backup_diff(repo, "20261214T000000Z_bad", dry_run=True)


if __name__ == "__main__":
    unittest.main()
