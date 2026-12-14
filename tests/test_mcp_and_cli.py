"""Tests for the zero-dependency stdio MCP server and CLI entrypoints."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ai_code_guard.cli import main
from ai_code_guard.mcp_server import MCPServer, handle_rpc_request, run_stdio_server


def _init_git_repo(repo_dir: Path) -> None:
    """Initialize a minimal git repo with one committed file."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init"], cwd=repo_dir, check=True, capture_output=True, env=env)
    (repo_dir / "utils.py").write_text(
        "def normalize_name(value: str) -> str:\n    return value.strip().lower()\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True, capture_output=True, env=env)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=repo_dir,
        check=True,
        capture_output=True,
        env=env,
    )


class _TrackingStringIO(io.StringIO):
    """StringIO subclass that records flush() calls."""

    def __init__(self) -> None:
        super().__init__()
        self.flush_count = 0

    def flush(self) -> None:
        self.flush_count += 1
        super().flush()


class TestMcpAndCli(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self._tmp.name)
        _init_git_repo(self.repo)
        (self.repo / "utils.py").write_text(
            "def normalize_name(value: str) -> str:\n"
            "    return value.strip().lower()\n\n"
            "def greet(name: str) -> str:\n"
            "    return f'hi {normalize_name(name)}'\n",
            encoding="utf-8",
        )
        (self.repo / "feature.py").write_text(
            "def normalize_name(text: str) -> str:\n"
            "    return text.strip().lower()\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_mcp_initialize_ping_notifications_and_tools_list(self) -> None:
        init_resp = handle_rpc_request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        )
        self.assertIsNotNone(init_resp)
        assert init_resp is not None
        self.assertEqual(init_resp["id"], 1)
        self.assertEqual(init_resp["jsonrpc"], "2.0")
        self.assertIn("tools", init_resp["result"]["capabilities"])
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "ai-code-guard")

        notif_resp = handle_rpc_request(
            {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        )
        self.assertIsNone(notif_resp)

        other_notif = handle_rpc_request(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {}}
        )
        self.assertIsNone(other_notif)

        ping_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 9, "method": "ping"})
        assert ping_resp is not None
        self.assertEqual(ping_resp, {"jsonrpc": "2.0", "id": 9, "result": {}})

        tools_resp = handle_rpc_request(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        )
        assert tools_resp is not None
        names = [t["name"] for t in tools_resp["result"]["tools"]]
        self.assertEqual(
            set(names),
            {
                "inspect_changes",
                "cross_check_review",
                "create_backup_record",
                "show_diff_in_editor",
                "restore_backup",
            },
        )
        for tool in tools_resp["result"]["tools"]:
            self.assertIn("description", tool)
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_mcp_tools_call_end_to_end_workflow(self) -> None:
        # 1. inspect_changes
        inspect_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "inspect_changes",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "target": "working",
                        "run_checks": False,
                    },
                },
            }
        )
        assert inspect_resp is not None
        self.assertFalse(inspect_resp["result"]["isError"])
        inspect_data = json.loads(inspect_resp["result"]["content"][0]["text"])
        changed_paths = {item["path"] for item in inspect_data["files"]}
        self.assertEqual(changed_paths, {"utils.py", "feature.py"})
        self.assertTrue(
            any(m["symbol"] == "normalize_name" for m in inspect_data["helper_matches"])
        )

        # 2. cross_check_review (no keys -> local-only fallback)
        with mock.patch.dict(os.environ, {}, clear=True):
            review_resp = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "cross_check_review",
                        "arguments": {
                            "repo_path": str(self.repo),
                            "models": [],
                            "run_checks": False,
                        },
                    },
                }
            )
        assert review_resp is not None
        self.assertFalse(review_resp["result"]["isError"])
        review_data = json.loads(review_resp["result"]["content"][0]["text"])
        self.assertEqual(review_data["mode"], "local-only")
        self.assertIsNotNone(review_data["host_instructions"])

        # 3. create_backup_record
        backup_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "create_backup_record",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "files": ["utils.py", "feature.py"],
                        "summary": "Added greet and duplicate helper",
                        "why": "Testing MCP backup",
                    },
                },
            }
        )
        assert backup_resp is not None
        self.assertFalse(backup_resp["result"]["isError"])
        backup_data = json.loads(backup_resp["result"]["content"][0]["text"])
        backup_id = backup_data["backup_id"]
        self.assertTrue(Path(backup_data["changelog_path"]).is_file())

        # 4a. show_diff_in_editor via backup_id
        diff_backup_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "show_diff_in_editor",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "backup_id": backup_id,
                        "dry_run": True,
                    },
                },
            }
        )
        assert diff_backup_resp is not None
        self.assertFalse(diff_backup_resp["result"]["isError"])
        diff_backup_data = json.loads(diff_backup_resp["result"]["content"][0]["text"])
        self.assertEqual(diff_backup_data["backup_id"], backup_id)
        self.assertEqual(len(diff_backup_data["results"]), 2)

        # 4b. show_diff_in_editor via left_path & right_path
        diff_files_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 14,
                "method": "tools/call",
                "params": {
                    "name": "show_diff_in_editor",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "left_path": "utils.py",
                        "right_path": "feature.py",
                        "dry_run": True,
                    },
                },
            }
        )
        assert diff_files_resp is not None
        self.assertFalse(diff_files_resp["result"]["isError"])
        diff_files_data = json.loads(diff_files_resp["result"]["content"][0]["text"])
        self.assertIn("unified_diff", diff_files_data)

        # 5. restore_backup
        restore_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 15,
                "method": "tools/call",
                "params": {
                    "name": "restore_backup",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "backup_id": backup_id,
                        "target_stage": "original",
                    },
                },
            }
        )
        assert restore_resp is not None
        self.assertFalse(restore_resp["result"]["isError"])
        restore_data = json.loads(restore_resp["result"]["content"][0]["text"])
        self.assertIn("utils.py", restore_data["restored_files"])
        self.assertIn("feature.py", restore_data["removed_untracked_files"])
        self.assertFalse((self.repo / "feature.py").exists())

    def test_mcp_error_handling_and_unknown_methods(self) -> None:
        # Unknown RPC method
        unknown_method = handle_rpc_request(
            {"jsonrpc": "2.0", "id": 1, "method": "nonexistent/method", "params": {}}
        )
        assert unknown_method is not None
        self.assertEqual(unknown_method["error"]["code"], -32601)

        # Unknown tool
        unknown_tool = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            }
        )
        assert unknown_tool is not None
        self.assertTrue(unknown_tool["result"]["isError"])

        # Missing args in show_diff_in_editor
        missing_diff = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "show_diff_in_editor",
                    "arguments": {"repo_path": str(self.repo)},
                },
            }
        )
        assert missing_diff is not None
        self.assertTrue(missing_diff["result"]["isError"])

        # Partial path args in show_diff_in_editor
        partial_diff = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "show_diff_in_editor",
                    "arguments": {"repo_path": str(self.repo), "left_path": "utils.py"},
                },
            }
        )
        assert partial_diff is not None
        self.assertTrue(partial_diff["result"]["isError"])

        # Ambiguous args in show_diff_in_editor (both backup_id and paths)
        ambiguous_diff = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "show_diff_in_editor",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "backup_id": "20261214-test",
                        "left_path": "utils.py",
                        "right_path": "feature.py",
                    },
                },
            }
        )
        assert ambiguous_diff is not None
        self.assertTrue(ambiguous_diff["result"]["isError"])

        # Missing backup_id in restore_backup
        bad_restore = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "restore_backup",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "backup_id": "does-not-exist",
                    },
                },
            }
        )
        assert bad_restore is not None
        self.assertTrue(bad_restore["result"]["isError"])

        # Wrong type for files in create_backup_record
        bad_type = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {
                    "name": "create_backup_record",
                    "arguments": {
                        "repo_path": str(self.repo),
                        "files": "utils.py",
                        "summary": "s",
                        "why": "w",
                    },
                },
            }
        )
        assert bad_type is not None
        self.assertTrue(bad_type["result"]["isError"])

        # Unknown argument key
        unknown_arg = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {
                    "name": "inspect_changes",
                    "arguments": {"repo_path": str(self.repo), "bogus": 123},
                },
            }
        )
        assert unknown_arg is not None
        self.assertTrue(unknown_arg["result"]["isError"])

        # Missing tool name in params
        missing_name = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 9,
                "method": "tools/call",
                "params": {"arguments": {}},
            }
        )
        assert missing_name is not None
        self.assertEqual(missing_name["error"]["code"], -32602)

        # Non-object arguments
        bad_args_type = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "inspect_changes", "arguments": ["not", "an", "object"]},
            }
        )
        assert bad_args_type is not None
        self.assertTrue(bad_args_type["result"]["isError"])

    def test_mcp_stdio_loop_handles_notifications_and_malformed_json(self) -> None:
        lines = [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            "",
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "{this is not valid json",
            "[1, 2, 3]",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        ]
        stdin = io.StringIO("\n".join(lines) + "\n")
        stdout = _TrackingStringIO()

        rc = run_stdio_server(stdin=stdin, stdout=stdout, default_repo_path=self.repo)
        self.assertEqual(rc, 0)

        out_lines = [line for line in stdout.getvalue().splitlines() if line.strip()]
        # 4 responses: initialize, parse error (-32700), invalid request (-32600), ping
        self.assertEqual(len(out_lines), 4)
        self.assertEqual(stdout.flush_count, 4)

        resp1 = json.loads(out_lines[0])
        resp2 = json.loads(out_lines[1])
        resp3 = json.loads(out_lines[2])
        resp4 = json.loads(out_lines[3])
        self.assertEqual(resp1["id"], 1)
        self.assertEqual(resp2["error"]["code"], -32700)
        self.assertIsNone(resp2["id"])
        self.assertEqual(resp3["error"]["code"], -32600)
        self.assertIsNone(resp3["id"])
        self.assertEqual(resp4, {"jsonrpc": "2.0", "id": 2, "result": {}})

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_cli_workflow_and_exit_codes(self) -> None:
        # inspect --json
        rc, out, err = self._run_cli(
            ["inspect", "--repo", str(self.repo), "--no-checks", "--json"]
        )
        self.assertEqual(rc, 0, msg=err)
        inspect_json = json.loads(out)
        self.assertEqual({f["path"] for f in inspect_json["files"]}, {"utils.py", "feature.py"})

        # review --json (local-only)
        with mock.patch.dict(os.environ, {}, clear=True):
            rc, out, err = self._run_cli(
                ["review", "--repo", str(self.repo), "--no-checks", "--models", "", "--json"]
            )
        self.assertEqual(rc, 0, msg=err)
        review_json = json.loads(out)
        self.assertEqual(review_json["mode"], "local-only")

        # backup --json
        rc, out, err = self._run_cli(
            [
                "backup",
                "--repo",
                str(self.repo),
                "--files",
                "utils.py",
                "feature.py",
                "--summary",
                "CLI backup",
                "--why",
                "Verify CLI flow",
                "--json",
            ]
        )
        self.assertEqual(rc, 0, msg=err)
        backup_json = json.loads(out)
        backup_id = backup_json["backup_id"]

        # backup --list --json
        rc, out, err = self._run_cli(["backup", "--repo", str(self.repo), "--list", "--json"])
        self.assertEqual(rc, 0, msg=err)
        listed = json.loads(out)
        self.assertTrue(any(item["backup_id"] == backup_id for item in listed))

        # diff --backup-id --dry-run --json
        rc, out, err = self._run_cli(
            [
                "diff",
                "--repo",
                str(self.repo),
                "--backup-id",
                backup_id,
                "--dry-run",
                "--json",
            ]
        )
        self.assertEqual(rc, 0, msg=err)
        diff_json = json.loads(out)
        self.assertEqual(diff_json["backup_id"], backup_id)
        self.assertEqual(len(diff_json["results"]), 2)

        # diff --left --right --dry-run --json
        rc, out, err = self._run_cli(
            [
                "diff",
                "--repo",
                str(self.repo),
                "--left",
                "utils.py",
                "--right",
                "feature.py",
                "--dry-run",
                "--json",
            ]
        )
        self.assertEqual(rc, 0, msg=err)
        file_diff_json = json.loads(out)
        self.assertIn("unified_diff", file_diff_json)

        # restore --json
        rc, out, err = self._run_cli(
            ["restore", backup_id, "--repo", str(self.repo), "--json"]
        )
        self.assertEqual(rc, 0, msg=err)
        restore_json = json.loads(out)
        self.assertIn("utils.py", restore_json["restored_files"])
        self.assertFalse((self.repo / "feature.py").exists())

        # Invalid/error CLI exit codes
        rc_missing_backup, _, err_missing = self._run_cli(
            ["restore", "missing-id", "--repo", str(self.repo)]
        )
        self.assertNotEqual(rc_missing_backup, 0)
        self.assertTrue(err_missing.strip())

        rc_bad_diff, _, _ = self._run_cli(["diff", "--repo", str(self.repo)])
        self.assertNotEqual(rc_bad_diff, 0)

        rc_ambig_diff, _, _ = self._run_cli(
            [
                "diff",
                "--repo",
                str(self.repo),
                "--backup-id",
                backup_id,
                "--left",
                "utils.py",
                "--right",
                "utils.py",
            ]
        )
        self.assertNotEqual(rc_ambig_diff, 0)

        rc_bad_cmd, _, _ = self._run_cli(["unknown-subcommand"])
        self.assertNotEqual(rc_bad_cmd, 0)

    def test_cli_mcp_subcommand_and_module_entrypoint(self) -> None:
        fake_stdin = io.StringIO(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}) + "\n"
        )
        fake_stdout = io.StringIO()
        with (
            mock.patch.object(sys, "stdin", fake_stdin),
            mock.patch.object(sys, "stdout", fake_stdout),
        ):
            rc = main(["mcp", "--repo", str(self.repo)])
        self.assertEqual(rc, 0)
        self.assertEqual(
            json.loads(fake_stdout.getvalue().strip()),
            {"jsonrpc": "2.0", "id": 1, "result": {}},
        )

        # Verify `python -m ai_code_guard --help` via __main__.py
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        proc = subprocess.run(
            [sys.executable, "-m", "ai_code_guard", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("inspect", proc.stdout)
        self.assertIn("mcp", proc.stdout)

        # Verify `python -m ai_code_guard mcp` emits pure JSON-RPC on stdout
        rpc_input = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            ]
        ) + "\n"
        mcp_proc = subprocess.run(
            [sys.executable, "-m", "ai_code_guard", "mcp", "--repo", str(self.repo)],
            input=rpc_input,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(mcp_proc.returncode, 0, msg=mcp_proc.stderr)
        lines = [line for line in mcp_proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["id"], 1)
        self.assertEqual(json.loads(lines[1])["id"], 2)

    def test_cli_human_output_flag_order_and_validation(self) -> None:
        # --json before subcommand
        rc, out, err = self._run_cli(
            ["--json", "--repo", str(self.repo), "inspect", "--no-checks"]
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("files", json.loads(out))

        # Human output: inspect, review, backups (empty), backup, backups, diff, restore
        rc, out, _ = self._run_cli(["inspect", "--repo", str(self.repo), "--no-checks"])
        self.assertEqual(rc, 0)
        self.assertIn("Changed files", out)

        with mock.patch.dict(os.environ, {}, clear=True):
            rc, out, _ = self._run_cli(
                ["review", "--repo", str(self.repo), "--no-checks", "--models", ""]
            )
        self.assertEqual(rc, 0)
        self.assertIn("Review mode: local-only", out)

        rc, out, _ = self._run_cli(["backups", "--repo", str(self.repo)])
        self.assertEqual(rc, 0)
        self.assertIn("No backups found.", out)

        rc, out, _ = self._run_cli(
            [
                "backup",
                "--repo",
                str(self.repo),
                "--files",
                "utils.py",
                "--summary",
                "Human test",
                "--why",
                "Check formatting",
            ]
        )
        self.assertEqual(rc, 0)
        self.assertIn("Backup created:", out)

        rc, out, _ = self._run_cli(["backups", "--repo", str(self.repo), "--json"])
        self.assertEqual(rc, 0)
        backup_id = json.loads(out)[0]["backup_id"]

        rc, out, _ = self._run_cli(
            ["diff", "--repo", str(self.repo), "--backup-id", backup_id, "--dry-run"]
        )
        self.assertEqual(rc, 0)
        self.assertIn("utils.py", out)

        rc, out, _ = self._run_cli(["restore", backup_id, "--repo", str(self.repo)])
        self.assertEqual(rc, 0)
        self.assertIn("Restored backup:", out)

        # Validation error exit codes
        rc_no_summary, _, _ = self._run_cli(
            ["backup", "--repo", str(self.repo), "--files", "utils.py"]
        )
        self.assertNotEqual(rc_no_summary, 0)

        rc_no_files, _, _ = self._run_cli(
            ["backup", "--repo", str(self.repo), "--summary", "s", "--why", "w"]
        )
        self.assertNotEqual(rc_no_files, 0)

        rc_no_id, _, _ = self._run_cli(["restore", "--repo", str(self.repo)])
        self.assertNotEqual(rc_no_id, 0)

        rc_conflict_id, _, _ = self._run_cli(
            ["restore", "id-a", "--backup-id", "id-b", "--repo", str(self.repo)]
        )
        self.assertNotEqual(rc_conflict_id, 0)

    def test_cli_human_output_handles_unicode_on_cp1252_stdout(self) -> None:
        (self.repo / "a.py").write_text("x = 1\n", encoding="utf-8")
        (self.repo / "b.py").write_text(
            "# Note — arrow → check ✓\nx = 2\n", encoding="utf-8"
        )

        # 1. Reconfigurable cp1252 TextIOWrapper (standard Windows redirected stdout)
        raw_reconfig = io.BytesIO()
        cp1252_stdout = io.TextIOWrapper(raw_reconfig, encoding="cp1252")
        with contextlib.redirect_stdout(cp1252_stdout):
            rc = main(
                [
                    "diff",
                    "--repo",
                    str(self.repo),
                    "--left",
                    "a.py",
                    "--right",
                    "b.py",
                    "--dry-run",
                ]
            )
        cp1252_stdout.flush()
        self.assertEqual(rc, 0)
        decoded_utf8 = raw_reconfig.getvalue().decode("utf-8")
        self.assertIn("— arrow → check ✓", decoded_utf8)
        cp1252_stdout.detach()

        # 2. Non-reconfigurable cp1252 stream (fallback encoding with replacement)
        class _NonReconfigurableCp1252(io.TextIOWrapper):
            def reconfigure(self, *args: object, **kwargs: object) -> None:
                raise io.UnsupportedOperation("reconfigure not supported")

        raw_fallback = io.BytesIO()
        locked_stdout = _NonReconfigurableCp1252(raw_fallback, encoding="cp1252")
        with contextlib.redirect_stdout(locked_stdout):
            rc2 = main(
                [
                    "diff",
                    "--repo",
                    str(self.repo),
                    "--left",
                    "a.py",
                    "--right",
                    "b.py",
                    "--dry-run",
                ]
            )
        locked_stdout.flush()
        self.assertEqual(rc2, 0)
        decoded_cp1252 = raw_fallback.getvalue().decode("cp1252")
        self.assertIn("—", decoded_cp1252)
        self.assertIn("?", decoded_cp1252)
        locked_stdout.detach()


if __name__ == "__main__":
    unittest.main()
