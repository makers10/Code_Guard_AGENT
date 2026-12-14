import subprocess
import tempfile
import unittest
from pathlib import Path

from ai_code_guard.checks import analyze_complexity
from ai_code_guard.diff_collector import collect_diff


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


class TestDiffCollector(unittest.TestCase):
    def test_finds_reinvented_helper_in_git_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "utils.py").write_text(
                "def slugify_text(value: str) -> str:\n"
                "    return value.strip().lower().replace(' ', '-')\n",
                encoding="utf-8",
            )
            (repo / "app.py").write_text(
                "def main() -> str:\n    return 'ok'\n",
                encoding="utf-8",
            )
            _run_git(repo, "add", ".")
            _run_git(repo, "commit", "-m", "initial")

            (repo / "app.py").write_text(
                "def slugify_text(text: str) -> str:\n"
                "    return text.lower()\n\n"
                "def main() -> str:\n    return slugify_text('Hi')\n",
                encoding="utf-8",
            )

            bundle = collect_diff(repo, target="working")
            self.assertTrue(bundle.is_git_repo)
            self.assertTrue(bundle.has_head)
            self.assertTrue(any(f.path == "app.py" for f in bundle.files))
            self.assertTrue(
                any(
                    m.symbol == "slugify_text" and "utils.py" in m.existing_file
                    for m in bundle.helper_matches
                )
            )
            self.assertIn("slugify_text", bundle.raw_patch)

    def test_handles_non_git_dir_and_binary_file_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "sample.py").write_text(
                "def greet() -> str:\n    return 'hello'\n",
                encoding="utf-8",
            )
            (repo / "sample.bin").write_bytes(b"\xff\xfe\x00\x80\x81")

            bundle = collect_diff(repo, files=["sample.py", "sample.bin"])
            self.assertFalse(bundle.is_git_repo)
            self.assertFalse(bundle.has_head)
            self.assertEqual([f.path for f in bundle.files], ["sample.py"])

    def test_zero_commit_git_repo_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "main.py").write_text(
                "def parse_rows(raw: str) -> list[str]:\n    return raw.splitlines()\n",
                encoding="utf-8",
            )
            (repo / "extra.py").write_text(
                "class HelperBox:\n    pass\n",
                encoding="utf-8",
            )
            (repo / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\xff")
            _run_git(repo, "add", "main.py")

            bundle = collect_diff(repo, target="working")
            self.assertTrue(bundle.is_git_repo)
            self.assertFalse(bundle.has_head)
            collected_paths = sorted(f.path for f in bundle.files)
            self.assertEqual(collected_paths, ["extra.py", "main.py"])

    def test_staged_commit_range_and_skips_ignored_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "helpers.js").write_text(
                "export function formatDate(d) { return String(d); }\n"
                "export const normalizeId = (id) => id.trim();\n",
                encoding="utf-8",
            )
            (repo / "node_modules" / "pkg").mkdir(parents=True)
            (repo / "node_modules" / "pkg" / "index.js").write_text(
                "function formatDate(d) { return d; }\n",
                encoding="utf-8",
            )
            (repo / ".review-backups").mkdir()
            (repo / ".review-backups" / "old.js").write_text(
                "function formatDate(d) { return d; }\n",
                encoding="utf-8",
            )
            (repo / "__pycache__").mkdir()
            (repo / "__pycache__" / "cached.py").write_text(
                "def formatDate(d):\n    return d\n",
                encoding="utf-8",
            )
            _run_git(repo, "add", "helpers.js")
            _run_git(repo, "commit", "-m", "commit 1")

            (repo / "feature.js").write_text(
                "function formatDate(x) {\n  return x;\n}\n",
                encoding="utf-8",
            )
            _run_git(repo, "add", "feature.js")
            _run_git(repo, "commit", "-m", "commit 2")

            (repo / "staged.js").write_text(
                "const normalizeId = (x) => x;\n",
                encoding="utf-8",
            )
            _run_git(repo, "add", "staged.js")

            range_bundle = collect_diff(repo, target="HEAD~1..HEAD")
            self.assertEqual([f.path for f in range_bundle.files], ["feature.js"])
            self.assertTrue(
                any(
                    m.symbol == "formatDate" and m.existing_file == "helpers.js"
                    for m in range_bundle.helper_matches
                )
            )
            self.assertFalse(
                any(
                    any(
                        skip in m.existing_file
                        for skip in ("node_modules", ".review-backups", "__pycache__")
                    )
                    for m in range_bundle.helper_matches
                )
            )

            staged_bundle = collect_diff(repo, target="staged")
            self.assertEqual([f.path for f in staged_bundle.files], ["staged.js"])
            self.assertTrue(
                any(
                    m.symbol == "normalizeId" and m.existing_file == "helpers.js"
                    for m in staged_bundle.helper_matches
                )
            )

    def test_zero_commit_empty_or_outside_files_filter_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")

            empty_bundle = collect_diff(repo, target="working", files=[])
            self.assertEqual(empty_bundle.files, [])

            outside_bundle = collect_diff(repo, target="working", files=["../outside.py"])
            self.assertEqual(outside_bundle.files, [])

    def test_git_diff_handles_noprefix_and_mnemonic_prefix_configs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "utils.py").write_text(
                "def slugify_text(v: str) -> str:\n    return v.lower()\n",
                encoding="utf-8",
            )
            (repo / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
            _run_git(repo, "add", ".")
            _run_git(repo, "commit", "-m", "init")

            (repo / "app.py").write_text(
                "def slugify_text(v: str) -> str:\n    return v.strip()\n",
                encoding="utf-8",
            )

            _run_git(repo, "config", "diff.noprefix", "true")
            noprefix_bundle = collect_diff(repo, target="working")
            self.assertEqual([f.path for f in noprefix_bundle.files], ["app.py"])
            self.assertTrue(
                any(m.symbol == "slugify_text" for m in noprefix_bundle.helper_matches)
            )

            _run_git(repo, "config", "diff.noprefix", "false")
            _run_git(repo, "config", "diff.mnemonicPrefix", "true")
            mnemonic_bundle = collect_diff(repo, target="working")
            self.assertEqual([f.path for f in mnemonic_bundle.files], ["app.py"])
            self.assertTrue(
                any(m.symbol == "slugify_text" for m in mnemonic_bundle.helper_matches)
            )

    def test_monorepo_subdirectory_scoping_committed_and_zero_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1) Zero-commit monorepo subdirectory
            zero_root = Path(tmp) / "zero_monorepo"
            zero_root.mkdir()
            _init_git_repo(zero_root)
            zero_app = zero_root / "packages" / "app"
            zero_other = zero_root / "packages" / "other"
            zero_app.mkdir(parents=True)
            zero_other.mkdir(parents=True)
            (zero_other / "outside.py").write_text("x = 1\n", encoding="utf-8")
            (zero_app / "staged.py").write_text("def a():\n    return 1\n", encoding="utf-8")
            (zero_app / "untracked.py").write_text("def b():\n    return 2\n", encoding="utf-8")
            _run_git(zero_root, "add", "packages/app/staged.py", "packages/other/outside.py")

            zero_bundle = collect_diff(zero_app, target="working")
            self.assertTrue(zero_bundle.is_git_repo)
            self.assertFalse(zero_bundle.has_head)
            self.assertEqual(sorted(f.path for f in zero_bundle.files), ["staged.py", "untracked.py"])

            zero_filtered = collect_diff(zero_app, target="working", files=["staged.py"])
            self.assertEqual([f.path for f in zero_filtered.files], ["staged.py"])

            # 2) Committed-HEAD monorepo subdirectory
            monorepo = Path(tmp) / "monorepo"
            monorepo.mkdir()
            _init_git_repo(monorepo)
            app_dir = monorepo / "packages" / "app"
            other_dir = monorepo / "packages" / "other"
            app_dir.mkdir(parents=True)
            other_dir.mkdir(parents=True)

            (other_dir / "other.py").write_text("OUT = 1\n", encoding="utf-8")
            (app_dir / "utils.py").write_text(
                "def slugify_text(v: str) -> str:\n    return v.lower()\n",
                encoding="utf-8",
            )
            (app_dir / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
            _run_git(monorepo, "add", ".")
            _run_git(monorepo, "commit", "-m", "initial monorepo")

            # Modify both packages/other and packages/app
            (other_dir / "other.py").write_text("OUT = 2\n", encoding="utf-8")
            (app_dir / "app.py").write_text(
                "def deep_nested(x: int) -> int:\n"
                "    if x > 0:\n"
                "        if x > 1:\n"
                "            if x > 2:\n"
                "                if x > 3:\n"
                "                    return x\n"
                "    return 0\n",
                encoding="utf-8",
            )

            bundle = collect_diff(app_dir, target="working")
            self.assertTrue(bundle.is_git_repo)
            self.assertTrue(bundle.has_head)
            self.assertEqual([f.path for f in bundle.files], ["app.py"])

            signals = analyze_complexity(app_dir, bundle)
            self.assertEqual(len(signals), 1)
            self.assertEqual(signals[0].path, "app.py")
            self.assertGreaterEqual(signals[0].max_nesting, 4)
            self.assertTrue(any(flag.startswith("deep_nesting") for flag in signals[0].flags))

    def test_helper_search_ignores_markdown_and_docs(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _init_git_repo(repo)
            (repo / "plan.md").write_text(
                "```python\ndef helper_fn(x: int) -> int:\n    return x\n```\n",
                encoding="utf-8",
            )
            (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
            _run_git(repo, "add", ".")
            _run_git(repo, "commit", "-m", "initial")

            (repo / "app.py").write_text(
                "def helper_fn(x: int) -> int:\n    return x + 1\n",
                encoding="utf-8",
            )
            bundle = collect_diff(repo, target="working")
            self.assertEqual(bundle.helper_matches, [])


if __name__ == "__main__":
    unittest.main()
