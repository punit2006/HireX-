"""Unit and integration tests for HireX."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from api.core import llm_client, prompts
from api.core.cache import ResponseCache
from api.core.logging_config import redact_sensitive
from api.core.observability import LatencyTracker
from api.core.rate_limiter import RateLimitExceeded, SlidingWindowRateLimiter

ROOT = Path(__file__).resolve().parent.parent


class TestPrompts:
    def test_intro_and_info_prompts_non_empty(self):
        assert "HireX" in prompts.get_intro_prompt()
        assert "Tech Stack" in prompts.get_info_prompt()

    def test_question_prompt_includes_stack_experience_and_position(self):
        prompt = prompts.generate_question_only_prompt(
            "Python, FastAPI", 4, "Backend Engineer"
        )
        assert "Python, FastAPI" in prompt
        assert "4 years" in prompt
        assert "Backend Engineer" in prompt

    def test_solution_prompt_has_balanced_code_fences(self):
        prompt = prompts.generate_solution_only_prompt(
            "Python", 3, "1. **Question:** Reverse a list."
        )
        assert "Reverse a list." in prompt
        assert prompt.count("```") % 2 == 0

    def test_thinking_prompt_includes_context(self):
        prompt = prompts.generate_thinking_prompt(
            "React, TypeScript", 5, "Frontend Lead"
        )
        assert "React, TypeScript" in prompt
        assert "5 years" in prompt
        assert "Frontend Lead" in prompt


class TestLLMClient:
    def setup_method(self):
        llm_client.llm_circuit_breaker.reset()
        llm_client.response_cache.clear()

    def test_resolve_api_key_precedence(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "groq_key")
        monkeypatch.setenv("APII", "legacy_key")

        assert llm_client.resolve_api_key("override_key") == "override_key"
        assert llm_client.resolve_api_key() == "groq_key"

        monkeypatch.delenv("GROQ_API_KEY")
        assert llm_client.resolve_api_key() == "legacy_key"

    def test_resolve_api_key_missing_raises(self, monkeypatch):
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        monkeypatch.delenv("APII", raising=False)
        with pytest.raises(llm_client.LLMError, match="Missing Groq API key"):
            llm_client.resolve_api_key()

    @patch("api.core.llm_client.get_http_session")
    def test_query_llm_success_and_cache_hit(self, mock_get_session, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "test_key")
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "choices": [{"message": {"content": "1. **Question:** Test?"}}]
        }
        mock_session = MagicMock()
        mock_session.post.return_value = mock_response
        mock_get_session.return_value = mock_session

        result = llm_client.query_llm("Hello", cache_key="hirex:test:1")
        assert result == "1. **Question:** Test?"
        assert mock_session.post.call_count == 1
        _, kwargs = mock_session.post.call_args
        assert kwargs["headers"]["Authorization"] == "Bearer test_key"
        assert kwargs["timeout"] == (5.0, 30.0)
        assert "X-Idempotency-Key" in kwargs["headers"]

        # Second call with same cache_key should hit cache without HTTP call
        cached = llm_client.query_llm("Hello", cache_key="hirex:test:1")
        assert cached == "1. **Question:** Test?"
        assert mock_session.post.call_count == 1

    @patch("api.core.llm_client.get_http_session")
    def test_query_llm_http_error(self, mock_get_session, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "bad_key")
        mock_response = MagicMock()
        mock_response.status_code = 401
        mock_response.json.return_value = {"error": {"message": "Invalid API Key"}}
        mock_response.raise_for_status.side_effect = requests.exceptions.HTTPError(
            response=mock_response
        )
        mock_session = MagicMock()
        mock_session.post.return_value = mock_response
        mock_get_session.return_value = mock_session

        with pytest.raises(llm_client.LLMError, match="401.*Invalid API Key"):
            llm_client.query_llm("Hello")

    @patch("api.core.llm_client.time.sleep", return_value=None)
    @patch("api.core.llm_client.get_http_session")
    def test_query_llm_circuit_breaker_opens(
        self, mock_get_session, _mock_sleep, monkeypatch
    ):
        monkeypatch.setenv("GROQ_API_KEY", "test_key")
        mock_session = MagicMock()
        mock_session.post.side_effect = requests.exceptions.Timeout("timed out")
        mock_get_session.return_value = mock_session

        for _ in range(5):
            with pytest.raises(llm_client.LLMError, match="Network error"):
                llm_client.query_llm("Hello", max_retries=0)

        with pytest.raises(llm_client.CircuitBreakerOpenError):
            llm_client.query_llm("Hello", max_retries=0)


class TestCacheRateLimiterAndObservability:
    def test_in_memory_cache_set_get_and_clear(self):
        cache = ResponseCache(ttl_seconds=60)
        key = cache.make_key("q", "python", "3")
        assert cache.get(key) is None
        cache.set(key, "cached-output")
        assert cache.get(key) == "cached-output"
        cache.clear()
        assert cache.get(key) is None

    def test_rate_limiter_enforces_quota(self):
        limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=60)
        limiter.check_and_consume("sess-1")
        limiter.check_and_consume("sess-1")
        with pytest.raises(RateLimitExceeded) as exc:
            limiter.check_and_consume("sess-1")
        assert exc.value.retry_after_seconds >= 1

    def test_log_redaction_masks_secrets_and_emails(self):
        raw = (
            "Authorization: Bearer abc.def.ghi "
            "key=gsk_1234567890abcdef user=alex@example.com"
        )
        masked = redact_sensitive(raw)
        assert "abc.def.ghi" not in masked
        assert "gsk_1234567890abcdef" not in masked
        assert "alex@example.com" not in masked

    def test_latency_tracker_p95(self):
        tracker = LatencyTracker(maxlen=100)
        for ms in range(10, 210, 10):
            tracker.record(float(ms))
        snap = tracker.snapshot()
        assert snap["count"] == 20
        assert snap["p50_ms"] is not None
        assert snap["p95_ms"] >= snap["p50_ms"]


class TestAppIntegration:
    @patch("api.core.llm_client.get_http_session")
    def test_full_interview_flow_validation_and_undo(
        self, mock_get_session, monkeypatch
    ):
        from streamlit.testing.v1 import AppTest

        monkeypatch.setenv("GROQ_API_KEY", "test_key")
        llm_client.llm_circuit_breaker.reset()
        llm_client.response_cache.clear()

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "choices": [
                {"message": {"content": "1. **Question:** Implement LRU cache."}}
            ]
        }
        mock_session = MagicMock()
        mock_session.post.return_value = mock_response
        mock_get_session.return_value = mock_session

        def by_label(widgets, text):
            return next(w for w in widgets if text in w.label)

        # Step 0: Welcome
        app_path = Path(__file__).resolve().parent.parent / "app.py"
        at = AppTest.from_file(str(app_path)).run()
        assert not at.exception
        assert at.session_state["step"] == 0

        # Transition to Step 1
        by_label(at.button, "🚀 Start").click().run()
        assert not at.exception
        assert at.session_state["step"] == 1

        # Fill the form, then submit once, as a browser does. Do not call run()
        # between inputs: unsubmitted form values may not survive a rerun.
        def submit(**values):
            by_label(at.text_input, "Full Name").input(values["name"])
            by_label(at.text_input, "Email").input(values["email"])
            by_label(at.text_input, "Desired Position").input(values["position"])
            by_label(at.text_area, "Tech Stack").input(values["tech_stack"])
            by_label(at.button, "Generate Interview Questions").click().run()

        valid = {
            "name": "Alex",
            "email": "alex@example.com",
            "position": "Backend Engineer",
            "tech_stack": "Python, FastAPI, Redis",
        }

        # An invalid email is the only error, and the form stays on Step 1
        submit(**{**valid, "email": "invalid-email"})
        assert at.session_state["step"] == 1
        assert [e.value for e in at.error] == [
            "Enter a valid email address (e.g., alex@example.com)."
        ]

        # A valid form moves to Step 2
        submit(**valid)
        assert not at.exception
        assert not [e.value for e in at.error]
        assert at.session_state["step"] == 2
        assert "Implement LRU cache" in at.session_state["questions"]


class TestVercelAPIIntegration:
    @patch("api.core.llm_client.get_http_session")
    def test_api_health_config_and_generation_endpoints(
        self, mock_get_session, monkeypatch
    ):
        import json

        from api.index import handle_api_request

        monkeypatch.setenv("GROQ_API_KEY", "test_key")
        llm_client.llm_circuit_breaker.reset()
        llm_client.response_cache.clear()

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "choices": [
                {"message": {"content": "1. **Question:** Build a rate limiter."}}
            ]
        }
        mock_session = MagicMock()
        mock_session.post.return_value = mock_response
        mock_get_session.return_value = mock_session

        status, health, _ = handle_api_request("GET", "/api/health", {})
        assert status == 200
        assert health["status"] == "ok"

        status, cfg, _ = handle_api_request("GET", "/api/config", {})
        assert status == 200
        assert cfg["server_key_configured"] is True

        status, _, _ = handle_api_request(
            "POST",
            "/api/questions",
            {},
            json.dumps(
                {"name": "Alex", "email": "not-an-email", "tech_stack": "Python"}
            ).encode(),
        )
        assert status == 422

        status, ok, _ = handle_api_request(
            "POST",
            "/api/questions",
            {},
            json.dumps(
                {
                    "name": "Alex",
                    "email": "alex@example.com",
                    "experience": 4,
                    "position": "Backend Engineer",
                    "tech_stack": "Python, FastAPI",
                }
            ).encode(),
        )
        assert status == 200
        assert "Build a rate limiter" in ok["questions"]

        status, sol, _ = handle_api_request(
            "POST",
            "/api/solutions",
            {},
            json.dumps(
                {
                    "tech_stack": "Python, FastAPI",
                    "experience": 4,
                    "questions": ok["questions"],
                }
            ).encode(),
        )
        assert status == 200
        assert "solutions" in sol

        status, think, _ = handle_api_request(
            "POST",
            "/api/thinking",
            {},
            json.dumps({"tech_stack": "Python, FastAPI", "experience": 4}).encode(),
        )
        assert status == 200
        assert "thinking_questions" in think

    @pytest.mark.parametrize("experience", ["two", None, -1, 51])
    def test_api_rejects_bad_experience(self, experience):
        import json

        from api.index import handle_api_request

        body = {
            "name": "Alex",
            "email": "alex@example.com",
            "tech_stack": "Python",
            "questions": "1. Test",
            "experience": experience,
        }
        for path in ("/api/questions", "/api/solutions", "/api/thinking"):
            status, _, _ = handle_api_request(
                "POST", path, {}, json.dumps(body).encode()
            )
            assert status == 422


class TestDeploymentConfig:
    @pytest.mark.parametrize(
        "path",
        [
            "/api/health",
            "/api/index?route=health",
            "/api/index.py?route=health",
        ],
    )
    def test_routes_resolve_before_and_after_rewrite(self, path):
        from api.index import handle_api_request

        status, body, _ = handle_api_request("GET", path, {})
        assert status == 200
        assert body["status"] == "ok"

    def test_rewrite_passes_route_name(self):
        config = (ROOT / "vercel.json").read_text(encoding="utf-8")
        assert "/api/index.py?route=:route" in config

    def test_no_pyproject_without_dependencies(self):
        """Vercel installs from pyproject.toml, if present, over requirements.txt."""
        pyproject = ROOT / "pyproject.toml"
        if pyproject.exists():
            assert "dependencies = [" in pyproject.read_text(encoding="utf-8")

    def test_runtime_requirements_cover_api_imports(self):
        text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
        assert "requests" in text
        assert "python-dotenv" in text
