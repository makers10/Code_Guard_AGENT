import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ai_code_guard.checks import CheckResult, ComplexitySignal, analyze_complexity, run_repo_checks
from ai_code_guard.diff_collector import DiffFile


class TestChecks(unittest.TestCase):
    def test_flags_deep_nesting_and_long_function(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            lines = [
                "def overly_complex(a, b, c, d, e, f):",
                "    total = 0",
                "    if a:",
                "        for item in b:",
                "            while c > 0:",
                "                try:",
                "                    if d and e and f:",
                "                        total += item",
                "                except ValueError:",
                "                    total -= 1",
                "                c -= 1",
            ]
            while len(lines) < 60:
                lines.append(f"    total += {len(lines)}")
            lines.append("    return total")

            (repo / "complex.py").write_text("\n".join(lines) + "\n", encoding="utf-8")

            signals = analyze_complexity(
                repo,
                [
                    DiffFile(
                        path="complex.py",
                        status="M",
                        added_lines=lines,
                        removed_lines=[],
                        patch="",
                        is_untracked=False,
                    )
                ],
            )
            self.assertEqual(len(signals), 1)
            sig = signals[0]
            self.assertIsInstance(sig, ComplexitySignal)
            self.assertEqual(sig.path, "complex.py")
            self.assertEqual(sig.line_delta, len(lines))
            self.assertGreaterEqual(sig.max_function_lines, 60)
            self.assertGreaterEqual(sig.max_nesting, 5)
            self.assertEqual(sig.max_params, 6)
            self.assertTrue(any("nesting" in flag for flag in sig.flags))
            self.assertTrue(any("long_function" in flag for flag in sig.flags))
            self.assertTrue(any("param" in flag for flag in sig.flags))

    def test_elif_chain_and_clean_python_code_not_flagged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            code = (
                "def classify(value: int) -> str:\n"
                "    if value == 1:\n"
                "        return 'one'\n"
                "    elif value == 2:\n"
                "        return 'two'\n"
                "    elif value == 3:\n"
                "        return 'three'\n"
                "    elif value == 4:\n"
                "        return 'four'\n"
                "    elif value == 5:\n"
                "        return 'five'\n"
                "    else:\n"
                "        return 'other'\n"
            )
            (repo / "clean.py").write_text(code, encoding="utf-8")
            signals = analyze_complexity(
                repo,
                [
                    DiffFile(
                        path="clean.py",
                        status="A",
                        added_lines=code.splitlines(),
                        removed_lines=[],
                        patch="",
                        is_untracked=True,
                    )
                ],
            )
            self.assertEqual(len(signals), 1)
            self.assertEqual(signals[0].max_nesting, 1)
            self.assertEqual(signals[0].duplicate_lines, 0)
            self.assertEqual(signals[0].flags, [])

    def test_detects_duplicate_four_line_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            code = (
                "def process_first(items):\n"
                "    result = []\n"
                "    for item in items:\n"
                "        cleaned = item.strip().lower()\n"
                "        if cleaned:\n"
                "            result.append(cleaned)\n"
                "    return result\n\n"
                "def process_second(items):\n"
                "    result = []\n"
                "    for item in items:\n"
                "        cleaned = item.strip().lower()\n"
                "        if cleaned:\n"
                "            result.append(cleaned)\n"
                "    return result\n"
            )
            (repo / "dup.py").write_text(code, encoding="utf-8")
            signals = analyze_complexity(
                repo,
                [
                    DiffFile(
                        path="dup.py",
                        status="M",
                        added_lines=[],
                        removed_lines=[],
                        patch="",
                        is_untracked=False,
                    )
                ],
            )
            self.assertEqual(len(signals), 1)
            self.assertGreaterEqual(signals[0].duplicate_lines, 4)
            self.assertTrue(any("duplicate" in flag for flag in signals[0].flags))

    def test_non_python_brace_and_duplicate_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            js_code = (
                "function compute(a, b, c, d, e, f) {\n"
                "  if (a) {\n"
                "    for (let i = 0; i < b; i++) {\n"
                "      while (c > 0) {\n"
                "        try {\n"
                "          if (d && e && f) {\n"
                "            console.log(i);\n"
                "          }\n"
                "        } catch (err) {\n"
                "          console.error(err);\n"
                "        }\n"
                "        c--;\n"
                "      }\n"
                "    }\n"
                "  }\n"
                "  const val1 = a + b;\n"
                "  const val2 = val1 * 2;\n"
                "  const val3 = val2 - 1;\n"
                "  return val3;\n"
                "}\n\n"
                "function duplicateBlock(a, b) {\n"
                "  const val1 = a + b;\n"
                "  const val2 = val1 * 2;\n"
                "  const val3 = val2 - 1;\n"
                "  return val3;\n"
                "}\n"
            )
            (repo / "app.js").write_text(js_code, encoding="utf-8")
            signals = analyze_complexity(
                repo,
                [
                    DiffFile(
                        path="app.js",
                        status="M",
                        added_lines=js_code.splitlines(),
                        removed_lines=[],
                        patch="",
                        is_untracked=False,
                    )
                ],
            )
            self.assertEqual(len(signals), 1)
            sig = signals[0]
            self.assertGreaterEqual(sig.max_nesting, 5)
            self.assertEqual(sig.max_params, 6)
            self.assertGreaterEqual(sig.duplicate_lines, 4)
            self.assertTrue(any("nesting" in flag for flag in sig.flags))
            self.assertTrue(any("duplicate" in flag for flag in sig.flags))

    def test_brace_analyzer_ignores_block_comments_and_tracks_nested_callbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            comment_js = (
                "/* function foo(a, b, c, d, e, f) { */\n"
                "/*\n"
                "function bar(a, b, c, d, e, f, g) {\n"
                "  if (a) { if (b) { if (c) { if (d) { if (e) { return 1; } } } } }\n"
                "}\n"
                "*/\n"
                "// function baz(a, b, c, d, e, f) {\n"
                "if (ready) {\n"
                "  run();\n"
                "}\n"
            )
            (repo / "commented.js").write_text(comment_js, encoding="utf-8")

            callback_ts = (
                "function tinyHelper(cb: (x: number) => void) {\n"
                "  cb(1);\n"
                "}\n\n"
                "items.forEach(x => {\n"
                "  if (x > 0) {\n"
                "    for (let i = 0; i < x; i++) {\n"
                "      while (i > 0) {\n"
                "        try {\n"
                "          if (i % 2 === 0) {\n"
                "            tinyHelper(() => {});\n"
                "          }\n"
                "        } catch (err) {\n"
                "          console.error(err);\n"
                "        }\n"
                "        break;\n"
                "      }\n"
                "    }\n"
                "  }\n"
                "});\n"
            )
            (repo / "callbacks.ts").write_text(callback_ts, encoding="utf-8")

            signals = analyze_complexity(
                repo,
                [
                    DiffFile("commented.js", "M", [], [], "", False),
                    DiffFile("callbacks.ts", "M", [], [], "", False),
                ],
            )
            self.assertEqual(len(signals), 2)

            commented_sig, callback_sig = signals
            self.assertEqual(commented_sig.max_params, 0)
            self.assertEqual(commented_sig.max_function_lines, 0)
            self.assertEqual(commented_sig.max_nesting, 1)
            self.assertEqual(commented_sig.flags, [])

            self.assertEqual(callback_sig.max_params, 1)
            self.assertGreaterEqual(callback_sig.max_nesting, 5)
            self.assertTrue(any("nesting" in flag for flag in callback_sig.flags))

    def test_skips_deleted_binary_and_outside_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "binary.dat").write_bytes(b"\xff\xfe\x00\x01")
            signals = analyze_complexity(
                repo,
                [
                    DiffFile("deleted.py", "D", [], ["x = 1"], "", False),
                    DiffFile("binary.dat", "A", [], [], "", True),
                    DiffFile("../escape.py", "M", [], [], "", False),
                ],
            )
            self.assertEqual(signals, [])

    def test_missing_or_timeout_check_cmd_returns_structured_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            res_missing = run_repo_checks(repo, check_cmd="definitely_nonexistent_cmd_xyz")
            self.assertEqual(len(res_missing), 1)
            self.assertIsInstance(res_missing[0], CheckResult)
            self.assertFalse(res_missing[0].passed)
            self.assertFalse(res_missing[0].timed_out)
            self.assertNotEqual(res_missing[0].exit_code, 0)

            timeout_cmd = f'"{sys.executable}" -c "import time; time.sleep(5)"'
            res_timeout = run_repo_checks(repo, check_cmd=timeout_cmd, timeout_sec=1)
            self.assertEqual(len(res_timeout), 1)
            self.assertFalse(res_timeout[0].passed)
            self.assertTrue(res_timeout[0].timed_out)
            self.assertNotEqual(res_timeout[0].exit_code, 0)

    def test_truncates_output_to_4000_chars(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            cmd = f'"{sys.executable}" -c "print(\'x\' * 6000)"'
            results = run_repo_checks(repo, check_cmd=cmd)
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].passed)
            self.assertEqual(results[0].exit_code, 0)
            self.assertEqual(len(results[0].output), 4000)
            self.assertTrue(results[0].output.endswith("... [truncated]"))

    def test_auto_detects_unittest_and_npm_test(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            tests_dir = repo / "tests"
            tests_dir.mkdir()
            (tests_dir / "__init__.py").write_text("", encoding="utf-8")
            (tests_dir / "test_ok.py").write_text(
                "import unittest\n\n"
                "class TestOk(unittest.TestCase):\n"
                "    def test_truth(self):\n"
                "        self.assertTrue(True)\n",
                encoding="utf-8",
            )
            results = run_repo_checks(repo, check_cmd=None, timeout_sec=30)
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].passed)
            self.assertEqual(results[0].exit_code, 0)
            self.assertIn("unittest", results[0].command)

        with tempfile.TemporaryDirectory() as tmp:
            node_repo = Path(tmp)
            (node_repo / "package.json").write_text(
                '{"name": "demo", "scripts": {"test": "node test.js"}}',
                encoding="utf-8",
            )
            fake_proc = subprocess.CompletedProcess(
                args=["npm", "test"], returncode=0, stdout="all node tests passed", stderr=""
            )
            with patch("ai_code_guard.checks.shutil.which", return_value="npm"), patch(
                "ai_code_guard.checks.subprocess.run", return_value=fake_proc
            ) as mock_run:
                results = run_repo_checks(node_repo, check_cmd=None, timeout_sec=30)
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].passed)
            self.assertIn("npm test", results[0].command)
            mock_run.assert_called_once()

        with tempfile.TemporaryDirectory() as tmp:
            ns_repo = Path(tmp)
            tests_dir = ns_repo / "tests"
            tests_dir.mkdir()
            (tests_dir / "test_ns.py").write_text(
                "import unittest\n\n"
                "class TestNs(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertEqual(1 + 1, 2)\n",
                encoding="utf-8",
            )
            results = run_repo_checks(ns_repo, check_cmd=None, timeout_sec=30)
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0].passed)
            self.assertIn("discover -s tests", results[0].command)

    def test_invalid_check_cmd_and_empty_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_repo = Path(tmp)
            self.assertEqual(run_repo_checks(empty_repo, check_cmd=None), [])
            bad = run_repo_checks(empty_repo, check_cmd='python -c "unclosed')
            self.assertEqual(len(bad), 1)
            self.assertFalse(bad[0].passed)
            self.assertNotEqual(bad[0].exit_code, 0)


if __name__ == "__main__":
    unittest.main()
