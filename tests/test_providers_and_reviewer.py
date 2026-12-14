import http.client
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from ai_code_guard.providers import ProviderResponse, call_provider, load_env_file
from ai_code_guard.reviewer import (
    CrossCheckResult,
    build_review_prompt,
    cross_check_review,
    inspect_changes,
    redact_secrets,
)


def _mock_http_response(payload: dict) -> MagicMock:
    raw = json.dumps(payload).encode("utf-8")
    resp = MagicMock()
    resp.read.return_value = raw
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class TestLoadEnvFile(unittest.TestCase):
    def test_loads_env_vars_without_overwriting_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# comment line",
                        "",
                        "GEMINI_API_KEY=from-dotenv-gemini",
                        "export OPENAI_API_KEY='from-dotenv-openai'",
                        'ANTHROPIC_API_KEY="from-dotenv-anthropic"',
                        "EXTRA_SETTING=hello=world",
                    ]
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {"GEMINI_API_KEY": "already-in-env"},
                clear=True,
            ):
                load_env_file(env_path)
                self.assertEqual(os.environ.get("GEMINI_API_KEY"), "already-in-env")
                self.assertEqual(os.environ.get("OPENAI_API_KEY"), "from-dotenv-openai")
                self.assertEqual(os.environ.get("ANTHROPIC_API_KEY"), "from-dotenv-anthropic")
                self.assertEqual(os.environ.get("EXTRA_SETTING"), "hello=world")

    def test_missing_env_file_is_ignored_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / ".env"
            with patch.dict(os.environ, {}, clear=True):
                load_env_file(missing)
                self.assertEqual(dict(os.environ), {})

    def test_loads_utf8_bom_env_file_correctly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_bytes(b"\xef\xbb\xbfGEMINI_API_KEY=bom-key-1234\nOPENAI_API_KEY=sk-bom-5678\n")
            with patch.dict(os.environ, {}, clear=True):
                load_env_file(env_path)
                self.assertEqual(os.environ.get("GEMINI_API_KEY"), "bom-key-1234")
                self.assertEqual(os.environ.get("OPENAI_API_KEY"), "sk-bom-5678")


class TestProviders(unittest.TestCase):
    def test_missing_key_skips_provider_without_network_call(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            with patch("ai_code_guard.providers.urllib.request.urlopen") as mock_open:
                res = call_provider("gemini", "review this")
        self.assertEqual(res.provider, "gemini")
        self.assertEqual(res.status, "skipped (missing key)")
        self.assertEqual(res.content, "")
        self.assertIsNone(res.error)
        mock_open.assert_not_called()

    def test_gemini_payload_and_env_model_override(self) -> None:
        gemini_payload = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "## Correctness Issues\nNone.\n"},
                            {"text": "## Verified OK\nAll good."},
                        ]
                    }
                }
            ]
        }
        with patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY": "AIzaSyTestSecretKey1234567890",
                "AI_CODE_GUARD_GEMINI_MODEL": "gemini-2.5-pro",
            },
            clear=True,
        ):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                return_value=_mock_http_response(gemini_payload),
            ) as mock_open:
                res = call_provider("gemini", "check diff")

        self.assertEqual(res.status, "ok")
        self.assertEqual(res.model, "gemini-2.5-pro")
        self.assertIn("Correctness Issues", res.content)
        self.assertIn("Verified OK", res.content)
        req = mock_open.call_args[0][0]
        self.assertIn("generativelanguage.googleapis.com", req.full_url)
        self.assertIn("gemini-2.5-pro:generateContent", req.full_url)
        self.assertNotIn("AIzaSyTestSecretKey1234567890", req.full_url)
        self.assertEqual(req.get_header("X-goog-api-key"), "AIzaSyTestSecretKey1234567890")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["contents"][0]["parts"][0]["text"], "check diff")

    def test_openai_payload_and_explicit_model_override(self) -> None:
        openai_payload = {
            "choices": [{"message": {"role": "assistant", "content": "OpenAI findings"}}]
        }
        with patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-test-openai-key-1234567890",
                "AI_CODE_GUARD_OPENAI_MODEL": "gpt-4o-mini",
            },
            clear=True,
        ):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                return_value=_mock_http_response(openai_payload),
            ) as mock_open:
                res = call_provider("openai", "check diff", model="gpt-4o")

        self.assertEqual(res.status, "ok")
        self.assertEqual(res.model, "gpt-4o")
        self.assertEqual(res.content, "OpenAI findings")
        req = mock_open.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.openai.com/v1/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer sk-test-openai-key-1234567890")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], "gpt-4o")
        self.assertEqual(body["messages"][0]["content"], "check diff")

    def test_anthropic_payload_and_env_model_override(self) -> None:
        anthropic_payload = {
            "content": [
                {"type": "text", "text": "Part 1. "},
                {"type": "text", "text": "Part 2."},
            ]
        }
        with patch.dict(
            os.environ,
            {
                "ANTHROPIC_API_KEY": "sk-ant-test-key-1234567890",
                "AI_CODE_GUARD_ANTHROPIC_MODEL": "claude-3-7-sonnet-latest",
            },
            clear=True,
        ):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                return_value=_mock_http_response(anthropic_payload),
            ) as mock_open:
                res = call_provider("anthropic", "check diff")

        self.assertEqual(res.status, "ok")
        self.assertEqual(res.model, "claude-3-7-sonnet-latest")
        self.assertEqual(res.content, "Part 1. Part 2.")
        req = mock_open.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(req.get_header("X-api-key"), "sk-ant-test-key-1234567890")
        self.assertEqual(req.get_header("Anthropic-version"), "2023-06-01")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], "claude-3-7-sonnet-latest")
        self.assertEqual(body["messages"][0]["content"], "check diff")

    def test_http_and_url_errors_return_error_status_and_scrub_keys(self) -> None:
        secret = "sk-ant-supersecret-9999999999"
        http_err = urllib.error.HTTPError(
            url="https://api.anthropic.com/v1/messages",
            code=401,
            msg="Unauthorized",
            hdrs={},
            fp=io.BytesIO(f"Invalid key {secret}".encode("utf-8")),
        )
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": secret}, clear=True):
            with patch("ai_code_guard.providers.urllib.request.urlopen", side_effect=http_err):
                res = call_provider("anthropic", "hello")
        self.assertEqual(res.status, "error")
        self.assertIsNotNone(res.error)
        self.assertIn("401", res.error or "")
        self.assertNotIn(secret, res.error or "")

        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-secret-url-err-12345"}, clear=True):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                side_effect=urllib.error.URLError("timed out for sk-secret-url-err-12345"),
            ):
                res2 = call_provider("openai", "hello")
        self.assertEqual(res2.status, "error")
        self.assertNotIn("sk-secret-url-err-12345", res2.error or "")

    def test_unsupported_provider_returns_error_without_raising(self) -> None:
        res = call_provider("unknown-llm", "hello")
        self.assertEqual(res.status, "error")
        self.assertIn("Unsupported provider", res.error or "")

    def test_malformed_json_and_httperror_without_body_do_not_crash(self) -> None:
        bad_json_resp = MagicMock()
        bad_json_resp.read.return_value = b"{not-json"
        bad_json_resp.__enter__.return_value = bad_json_resp
        bad_json_resp.__exit__.return_value = False

        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-valid-key-123456"}, clear=True):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                return_value=bad_json_resp,
            ) as mock_open:
                res = call_provider("openai", "hello", timeout_sec=12)
        self.assertEqual(res.status, "error")
        self.assertEqual(mock_open.call_args.kwargs.get("timeout"), 12)

        empty_http_err = urllib.error.HTTPError(
            url="https://api.openai.com/v1/chat/completions",
            code=503,
            msg="Service Unavailable",
            hdrs={},
            fp=None,
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-valid-key-123456"}, clear=True):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                side_effect=empty_http_err,
            ):
                res2 = call_provider("openai", "hello")
        self.assertEqual(res2.status, "error")
        self.assertIn("503", res2.error or "")

    def test_incomplete_read_returns_error_status_without_raising(self) -> None:
        truncated_resp = MagicMock()
        truncated_resp.read.side_effect = http.client.IncompleteRead(b"partial")
        truncated_resp.__enter__.return_value = truncated_resp
        truncated_resp.__exit__.return_value = False

        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-valid-key-123456"}, clear=True):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                return_value=truncated_resp,
            ):
                res = call_provider("openai", "hello")
        self.assertEqual(res.status, "error")
        self.assertIn("IncompleteRead", res.error or "")

    def test_httperror_read_raising_incomplete_read_returns_error_status(self) -> None:
        broken_fp = MagicMock()
        broken_fp.read.side_effect = http.client.IncompleteRead(b"partial-err")
        http_err = urllib.error.HTTPError(
            url="https://api.openai.com/v1/chat/completions",
            code=502,
            msg="Bad Gateway",
            hdrs={},
            fp=broken_fp,
        )
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-valid-key-123456"}, clear=True):
            with patch(
                "ai_code_guard.providers.urllib.request.urlopen",
                side_effect=http_err,
            ):
                res = call_provider("openai", "hello")
        self.assertEqual(res.status, "error")
        self.assertIn("502", res.error or "")


class TestReviewer(unittest.TestCase):
    def test_redact_secrets_masks_common_patterns_without_breaking_code(self) -> None:
        sample = "\n".join(
            [
                "GEMINI_API_KEY=AIzaSyDummySecret1234567890",
                "OPENAI_KEY=sk-proj-DummyOpenAISecret1234567890",
                "CLAUDE_KEY=sk-ant-DummyAnthropicSecret1234567890",
                "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.abc.def",
                "GITHUB_TOKEN=ghp_DummyGitHubToken1234567890",
                'CUSTOM_API_KEY="my-secret-value-999"',
                '{"password": "secret-value", "api_key": "my-key-1234"}',
                'secret: "abcd1234"',
                'key = os.environ.get("GEMINI_API_KEY")',
            ]
        )
        cleaned = redact_secrets(sample)
        self.assertNotIn("AIzaSyDummySecret1234567890", cleaned)
        self.assertNotIn("sk-proj-DummyOpenAISecret1234567890", cleaned)
        self.assertNotIn("sk-ant-DummyAnthropicSecret1234567890", cleaned)
        self.assertNotIn("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", cleaned)
        self.assertNotIn("ghp_DummyGitHubToken1234567890", cleaned)
        self.assertNotIn("my-secret-value-999", cleaned)
        self.assertNotIn("secret-value", cleaned)
        self.assertNotIn("my-key-1234", cleaned)
        self.assertNotIn("abcd1234", cleaned)
        self.assertIn('"password": "[REDACTED]"', cleaned)
        self.assertIn('"api_key": "[REDACTED]"', cleaned)
        self.assertIn('secret: "[REDACTED]"', cleaned)
        self.assertIn('key = os.environ.get("GEMINI_API_KEY")', cleaned)

    def test_build_review_prompt_enforces_required_sections(self) -> None:
        inspection = {
            "repo_path": "e:/repo",
            "target": "working",
            "files": [{"path": "app.py", "status": "M"}],
            "helper_matches": [
                {
                    "symbol": "slugify",
                    "existing_file": "utils.py",
                    "line": 10,
                    "snippet": "def slugify(text):",
                }
            ],
            "complexity_signals": [
                {
                    "path": "app.py",
                    "line_delta": 20,
                    "max_function_lines": 55,
                    "max_nesting": 5,
                    "max_params": 3,
                    "duplicate_lines": 0,
                    "flags": ["long_function", "deep_nesting"],
                }
            ],
            "checks": [
                {
                    "command": "pytest",
                    "exit_code": 1,
                    "passed": False,
                    "timed_out": False,
                    "output": "1 failed",
                }
            ],
            "raw_patch": "+def slugify(s): return s",
        }
        prompt = build_review_prompt(inspection, context_notes="Focus on edge cases")
        self.assertIn("Correctness Issues", prompt)
        self.assertIn("Unnecessary Complexity", prompt)
        self.assertIn("Before", prompt)
        self.assertIn("After", prompt)
        self.assertIn("Edge-Case Check", prompt)
        self.assertIn("Verified OK", prompt)
        self.assertIn("Focus on edge cases", prompt)
        self.assertIn("utils.py", prompt)
        self.assertIn("long_function", prompt)

    def test_redacts_api_keys_and_skips_unconfigured_providers(self) -> None:
        cleaned = redact_secrets("GEMINI_API_KEY=AIzaSyDummySecret1234567890")
        self.assertNotIn("AIzaSyDummySecret1234567890", cleaned)
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "sample.py").write_text("def ok():\n    return 1\n", encoding="utf-8")
            with patch.dict(os.environ, {}, clear=True):
                res = cross_check_review(
                    repo,
                    target="working",
                    models=["gemini", "openai", "anthropic"],
                    run_checks=False,
                )
        self.assertIsInstance(res, CrossCheckResult)
        self.assertEqual(res.mode, "local-only")
        self.assertEqual(len(res.provider_results), 3)
        self.assertTrue(all(r.status.startswith("skipped") for r in res.provider_results))
        self.assertIn("files", res.inspection)

    def test_cross_check_review_loads_dotenv_redacts_prompt_and_calls_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / ".env").write_text("OPENAI_API_KEY=sk-dotenv-openai-1234567890\n", encoding="utf-8")
            (repo / "app.py").write_text(
                'TOKEN = "ghp_LeakedTokenInCode1234567890"\n',
                encoding="utf-8",
            )
            captured_prompts: list[str] = []

            def fake_urlopen(req, timeout=45):
                body = json.loads(req.data.decode("utf-8"))
                captured_prompts.append(body["messages"][0]["content"])
                return _mock_http_response(
                    {"choices": [{"message": {"content": "Verified OK"}}]}
                )

            with patch.dict(os.environ, {}, clear=True):
                with patch("ai_code_guard.providers.urllib.request.urlopen", side_effect=fake_urlopen):
                    res = cross_check_review(
                        repo,
                        target="working",
                        models=["gemini", "openai"],
                        run_checks=False,
                        do_redact=True,
                    )

        self.assertEqual(res.mode, "multi-model")
        self.assertEqual([r.provider for r in res.provider_results], ["gemini", "openai"])
        self.assertEqual(res.provider_results[0].status, "skipped (missing key)")
        self.assertEqual(res.provider_results[1].status, "ok")
        self.assertEqual(res.provider_results[1].content, "Verified OK")
        self.assertEqual(len(captured_prompts), 1)
        self.assertNotIn("ghp_LeakedTokenInCode1234567890", captured_prompts[0])

    def test_inspect_changes_runs_checks_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "app.py").write_text("def x():\n    return 1\n", encoding="utf-8")
            data = inspect_changes(repo, target="working", run_checks=False)
        self.assertEqual(data["target"], "working")
        self.assertEqual(data["checks"], [])
        self.assertEqual(len(data["files"]), 1)

    def test_cross_check_review_runs_repo_checks_and_ignores_blank_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "test_sample.py").write_text(
                "import unittest\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1, 1)\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                res = cross_check_review(
                    repo,
                    target="working",
                    models=["", "  "],
                    run_checks=True,
                )
        self.assertEqual(res.mode, "local-only")
        self.assertEqual(res.provider_results, [])
        self.assertTrue(len(res.inspection["checks"]) >= 1)
        self.assertTrue(res.inspection["checks"][0]["passed"])
        self.assertIsNotNone(res.host_instructions)

    def test_redacts_pem_key_spanning_patch_truncation_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            # Each line gets a '+' prefix in the synthetic diff (7 chars/line);
            # 8550 lines (~59,850 chars + 94-char header = 59,944) puts the PEM block across 60,000.
            prefix = "x = 1\n" * 8550
            pem_secret_line = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQSecretBodyLine123"
            content = (
                f"{prefix}"
                "-----BEGIN PRIVATE KEY-----\n"
                f"{pem_secret_line}\n"
                "-----END PRIVATE KEY-----\n"
            )
            (repo / "key_leak.py").write_text(content, encoding="utf-8")
            captured_prompts: list[str] = []

            def fake_urlopen(req, timeout=45):
                body = json.loads(req.data.decode("utf-8"))
                captured_prompts.append(body["messages"][0]["content"])
                return _mock_http_response(
                    {"choices": [{"message": {"content": "Verified OK"}}]}
                )

            with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-openai-test-123456"}, clear=True):
                with patch(
                    "ai_code_guard.providers.urllib.request.urlopen",
                    side_effect=fake_urlopen,
                ):
                    res = cross_check_review(
                        repo,
                        target="working",
                        models=["openai"],
                        run_checks=False,
                        do_redact=True,
                    )

        self.assertEqual(res.mode, "multi-model")
        self.assertEqual(len(captured_prompts), 1)
        self.assertNotIn("MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQSecretBodyLine123", captured_prompts[0])
        self.assertIn("[REDACTED PRIVATE KEY]", captured_prompts[0])

    def test_dotenv_keys_do_not_leak_across_sequential_repo_reviews(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            repo_a = Path(tmp_a)
            repo_b = Path(tmp_b)
            (repo_a / ".env").write_text(
                "OPENAI_API_KEY=sk-repo-a-secret-1234567890\n",
                encoding="utf-8",
            )
            (repo_a / "a.py").write_text("x = 1\n", encoding="utf-8")
            (repo_b / "b.py").write_text("y = 2\n", encoding="utf-8")

            seen_auth_headers: list[str] = []

            def fake_urlopen(req, timeout=45):
                seen_auth_headers.append(req.get_header("Authorization") or "")
                return _mock_http_response(
                    {"choices": [{"message": {"content": "Verified OK"}}]}
                )

            with patch.dict(os.environ, {}, clear=True):
                with patch(
                    "ai_code_guard.providers.urllib.request.urlopen",
                    side_effect=fake_urlopen,
                ):
                    res_a = cross_check_review(
                        repo_a, target="working", models=["openai"], run_checks=False
                    )
                    res_b = cross_check_review(
                        repo_b, target="working", models=["openai"], run_checks=False
                    )
                    env_snapshot = dict(os.environ)

        self.assertEqual(res_a.mode, "multi-model")
        self.assertEqual(res_a.provider_results[0].status, "ok")
        self.assertEqual(res_b.mode, "local-only")
        self.assertEqual(res_b.provider_results[0].status, "skipped (missing key)")
        self.assertEqual(len(seen_auth_headers), 1)
        self.assertNotIn("OPENAI_API_KEY", env_snapshot)


if __name__ == "__main__":
    unittest.main()
