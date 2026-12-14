import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from ai_code_guard.reviewer import CrossCheckResult
from harness.run_harness import CaseResult, main, run_all_cases


class TestHarness(unittest.TestCase):
    def test_offline_harness_passes_all_four_cases(self):
        cases_dir = Path(__file__).resolve().parent.parent / "harness" / "cases"
        results = run_all_cases(cases_dir, live=False)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(isinstance(r, CaseResult) for r in results))
        self.assertTrue(
            all(r.passed for r in results),
            msg=[r for r in results if not r.passed],
        )

        by_name = {r.name: r for r in results}
        self.assertFalse(by_name["01_correctness_bug"].checks_passed)
        self.assertTrue(by_name["02_unnecessary_bloat"].complexity_flags)
        self.assertTrue(by_name["02_unnecessary_bloat"].reverted_cleanly)
        self.assertIn("normalize_email", by_name["03_reinvented_helper"].helper_matches)
        self.assertTrue(by_name["04_clean_negative_control"].checks_passed)
        self.assertEqual(by_name["04_clean_negative_control"].complexity_flags, [])
        self.assertEqual(by_name["04_clean_negative_control"].helper_matches, [])
        self.assertTrue(all(r.diff_viewed for r in results))

    def test_case_filter_runs_single_case(self):
        cases_dir = Path(__file__).resolve().parent.parent / "harness" / "cases"
        results = run_all_cases(cases_dir, live=False, case_filter="02_unnecessary_bloat")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].name, "02_unnecessary_bloat")
        self.assertTrue(results[0].passed)

    def test_cli_runs_from_different_cwd_without_pythonpath(self):
        repo_root = Path(__file__).resolve().parent.parent
        script_path = repo_root / "harness" / "run_harness.py"
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        with tempfile.TemporaryDirectory() as tmpdir:
            proc = subprocess.run(
                [sys.executable, str(script_path)],
                cwd=tmpdir,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout + "\n" + proc.stderr)
        self.assertIn("01_correctness_bug", proc.stdout)
        self.assertIn("04_clean_negative_control", proc.stdout)
        self.assertIn("4/4", proc.stdout)

    def test_unknown_case_filter_returns_exit_code_2(self):
        err_buf = io.StringIO()
        with redirect_stderr(err_buf):
            code = main(["--case", "does_not_exist"])
        self.assertEqual(code, 2)
        self.assertIn("No harness case matched", err_buf.getvalue())

    def test_live_flag_invokes_cross_check_review(self):
        cases_dir = Path(__file__).resolve().parent.parent / "harness" / "cases"
        fake_cc = CrossCheckResult(
            inspection={"files": ["pricing.py"]},
            provider_results=[],
            mode="local-only",
            host_instructions="review locally",
        )
        with patch("harness.run_harness.cross_check_review", return_value=fake_cc) as mock_cc:
            results = run_all_cases(
                cases_dir, live=True, case_filter="04_clean_negative_control"
            )
        mock_cc.assert_called_once()
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0].passed)
        self.assertEqual(results[0].live_mode, "local-only")


if __name__ == "__main__":
    unittest.main()
