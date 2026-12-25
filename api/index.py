"""Vercel-native serverless API handler for HireX."""

from __future__ import annotations

import json
import os
import re
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from dotenv import load_dotenv  # noqa: E402

from api.core.cache import response_cache  # noqa: E402
from api.core.feature_flags import (  # noqa: E402
    is_markdown_export_enabled,
    is_rate_limit_enabled,
    is_thinking_questions_enabled,
)
from api.core.llm_client import (  # noqa: E402
    AVAILABLE_MODELS,
    DEFAULT_MODEL,
    CircuitBreakerOpenError,
    LLMError,
    query_llm,
)
from api.core.logging_config import get_logger, new_request_id  # noqa: E402
from api.core.observability import init_observability, latency_tracker  # noqa: E402
from api.core.prompts import (  # noqa: E402
    generate_question_only_prompt,
    generate_solution_only_prompt,
    generate_thinking_prompt,
)
from api.core.rate_limiter import RateLimitExceeded, rate_limiter  # noqa: E402

load_dotenv()
init_observability()
logger = get_logger("hirex.api")

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_PATTERN = re.compile(r"^[+\d\s().-]{7,20}$")


def _client_key(headers: dict[str, str], client_ip: str = "anonymous") -> str:
    forwarded = headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return client_ip


def _validate_candidate(body: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    name = str(body.get("name", "")).strip()
    email = str(body.get("email", "")).strip()
    phone = str(body.get("phone", "")).strip()
    tech_stack = str(body.get("tech_stack", "")).strip()

    if not name:
        errors["name"] = "Full Name is required."
    if not email or not EMAIL_PATTERN.match(email):
        errors["email"] = "Enter a valid email address."
    if phone and not PHONE_PATTERN.match(phone):
        errors["phone"] = "Enter a valid phone number."
    if not tech_stack:
        errors["tech_stack"] = "Tech Stack is required."
    return errors


def _parse_experience(value: Any) -> Optional[int]:
    """Return years of experience as an int from 0 to 50, or None if invalid."""
    try:
        years = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return years if 0 <= years <= 50 else None


def _run_llm(
    client_id: str,
    prompt: str,
    *,
    model: Optional[str],
    cache_key: str,
    bypass_cache: bool,
    api_key_override: Optional[str],
    idempotency_key: Optional[str],
) -> tuple[int, dict[str, Any], dict[str, str]]:
    req_id = new_request_id()
    if is_rate_limit_enabled():
        try:
            rate_limiter.check_and_consume(client_id)
        except RateLimitExceeded as exc:
            return (
                429,
                {"detail": str(exc)},
                {"Retry-After": str(exc.retry_after_seconds)},
            )

    resolved_model = (model or os.getenv("GROQ_MODEL") or DEFAULT_MODEL).strip()
    try:
        content = query_llm(
            prompt,
            api_key=api_key_override,
            model=resolved_model,
            cache_key=cache_key,
            bypass_cache=bypass_cache,
            idempotency_key=idempotency_key,
        )
        return 200, {"content": content, "request_id": req_id}, {}
    except CircuitBreakerOpenError as exc:
        return 503, {"detail": str(exc)}, {}
    except LLMError as exc:
        return 502, {"detail": str(exc)}, {}


def handle_api_request(
    method: str,
    raw_path: str,
    headers: dict[str, str],
    raw_body: bytes = b"",
    client_ip: str = "anonymous",
) -> tuple[int, dict[str, Any], dict[str, str]]:
    """Pure request router for HireX API (used by Vercel handler and tests)."""
    url = urlparse(raw_path)
    path = url.path.rstrip("/")
    # Vercel may pass the rewrite destination instead of the requested URL, so
    # vercel.json also sends the route name in the query string.
    if path in {"/api/index", "/api/index.py"}:
        route = parse_qs(url.query).get("route", [""])[0]
        path = f"/api/{route}"
    lower_headers = {k.lower(): v for k, v in headers.items()}

    if method == "GET":
        if path in {"/api/health", "/api/healthz", "/api/readyz"}:
            return (
                200,
                {
                    "status": "ok",
                    "environment": os.getenv("APP_ENV", "production"),
                    "latency": latency_tracker.snapshot(),
                },
                {},
            )
        if path == "/api/config":
            has_server_key = bool(
                (os.getenv("GROQ_API_KEY") or os.getenv("APII") or "").strip()
            )
            return (
                200,
                {
                    "models": AVAILABLE_MODELS,
                    "default_model": os.getenv("GROQ_MODEL", DEFAULT_MODEL),
                    "server_key_configured": has_server_key,
                    "features": {
                        "thinking_questions": is_thinking_questions_enabled(),
                        "markdown_export": is_markdown_export_enabled(),
                    },
                },
                {},
            )
        return 404, {"detail": "Not found"}, {}

    if method != "POST":
        return 405, {"detail": "Method not allowed"}, {}

    try:
        body = json.loads(raw_body.decode("utf-8") or "{}")
        if not isinstance(body, dict):
            return 400, {"detail": "JSON object expected"}, {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, {"detail": "Invalid JSON body"}, {}

    api_key_override = lower_headers.get("x-groq-api-key") or None
    idempotency_key = lower_headers.get("x-idempotency-key") or None
    client_id = _client_key(lower_headers, client_ip)
    model = (
        str(body.get("model") or "") or os.getenv("GROQ_MODEL") or DEFAULT_MODEL
    ).strip()
    bypass_cache = bool(body.get("bypass_cache", False))
    experience = _parse_experience(body.get("experience", 2))
    if experience is None:
        return 422, {"detail": "experience must be a number from 0 to 50."}, {}

    if path == "/api/questions":
        errors = _validate_candidate(body)
        if errors:
            return 422, {"detail": {"field_errors": errors}}, {}

        tech_stack = str(body["tech_stack"]).strip()
        position = str(body.get("position", "")).strip()
        prompt = generate_question_only_prompt(tech_stack, experience, position)
        cache_key = response_cache.make_key(
            "questions", model, tech_stack.lower(), str(experience), position.lower()
        )
        status, payload, extra_headers = _run_llm(
            client_id,
            prompt,
            model=model,
            cache_key=cache_key,
            bypass_cache=bypass_cache,
            api_key_override=api_key_override,
            idempotency_key=idempotency_key,
        )
        if status == 200:
            payload = {
                "questions": payload["content"],
                "request_id": payload["request_id"],
            }
        return status, payload, extra_headers

    if path == "/api/solutions":
        tech_stack = str(body.get("tech_stack", "")).strip()
        questions = str(body.get("questions", "")).strip()
        if not tech_stack or not questions:
            return 422, {"detail": "tech_stack and questions are required."}, {}

        position = str(body.get("position", "")).strip()
        prompt = generate_solution_only_prompt(
            tech_stack, experience, questions, position
        )
        cache_key = response_cache.make_key(
            "solutions", model, tech_stack.lower(), str(experience), questions
        )
        status, payload, extra_headers = _run_llm(
            client_id,
            prompt,
            model=model,
            cache_key=cache_key,
            bypass_cache=bypass_cache,
            api_key_override=api_key_override,
            idempotency_key=idempotency_key,
        )
        if status == 200:
            payload = {
                "solutions": payload["content"],
                "request_id": payload["request_id"],
            }
        return status, payload, extra_headers

    if path == "/api/thinking":
        if not is_thinking_questions_enabled():
            return 403, {"detail": "Thinking questions feature is disabled."}, {}
        tech_stack = str(body.get("tech_stack", "")).strip()
        if not tech_stack:
            return 422, {"detail": "tech_stack is required."}, {}

        position = str(body.get("position", "")).strip()
        prompt = generate_thinking_prompt(tech_stack, experience, position)
        cache_key = response_cache.make_key(
            "thinking", model, tech_stack.lower(), str(experience), position.lower()
        )
        status, payload, extra_headers = _run_llm(
            client_id,
            prompt,
            model=model,
            cache_key=cache_key,
            bypass_cache=bypass_cache,
            api_key_override=api_key_override,
            idempotency_key=idempotency_key,
        )
        if status == 200:
            payload = {
                "thinking_questions": payload["content"],
                "request_id": payload["request_id"],
            }
        return status, payload, extra_headers

    return 404, {"detail": "Not found"}, {}


class handler(BaseHTTPRequestHandler):
    """Vercel Python serverless entrypoint."""

    def _send_json(
        self, status: int, payload: dict[str, Any], extra_headers: dict[str, str]
    ) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in extra_headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self, method: str) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            client_ip = self.client_address[0] if self.client_address else "anonymous"
            status, payload, extra_headers = handle_api_request(
                method, self.path, dict(self.headers), body, client_ip
            )
            self._send_json(status, payload, extra_headers)
        except Exception as exc:
            logger.error(f"Unhandled API error: {exc}", extra={"event": "api_error"})
            self._send_json(500, {"detail": "Internal server error"}, {})

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")
