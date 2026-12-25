"""Groq LLM API client with connection pooling, retries, circuit breaker, and caching."""

from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Optional

import requests
from requests.adapters import HTTPAdapter

from api.core.cache import response_cache
from api.core.feature_flags import is_cache_enabled
from api.core.logging_config import get_logger, new_request_id
from api.core.observability import latency_tracker

logger = get_logger("hirex.llm")

GROQ_API_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_MODEL = "llama-3.3-70b-versatile"
AVAILABLE_MODELS = [
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
]
TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}


class LLMError(Exception):
    """Raised when querying the LLM fails."""


class CircuitBreakerOpenError(LLMError):
    """Raised when the circuit breaker is open due to repeated upstream failures."""


class CircuitBreaker:
    """Simple thread-safe circuit breaker for downstream LLM calls."""

    def __init__(
        self, failure_threshold: int = 5, recovery_seconds: float = 30.0
    ) -> None:
        self.failure_threshold = failure_threshold
        self.recovery_seconds = recovery_seconds
        self._failures = 0
        self._opened_at: Optional[float] = None
        self._lock = threading.Lock()

    def allow_request(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if time.monotonic() - self._opened_at >= self.recovery_seconds:
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold and self._opened_at is None:
                self._opened_at = time.monotonic()
                logger.warning(
                    "LLM circuit breaker opened",
                    extra={"event": "circuit_breaker_open"},
                )

    def reset(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None


_session_lock = threading.Lock()
_http_session: Optional[requests.Session] = None
llm_circuit_breaker = CircuitBreaker()


def get_http_session() -> requests.Session:
    """Return a shared requests.Session with HTTP connection pooling."""
    global _http_session
    with _session_lock:
        if _http_session is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20)
            session.mount("https://", adapter)
            session.mount("http://", adapter)
            _http_session = session
        return _http_session


def resolve_api_key(override_key: Optional[str] = None) -> str:
    """Return the Groq API key from override, GROQ_API_KEY, or legacy APII env var."""
    key = (override_key or os.getenv("GROQ_API_KEY") or os.getenv("APII") or "").strip()
    if not key:
        raise LLMError(
            "Missing Groq API key. Set GROQ_API_KEY (or APII) in your .env file "
            "or enter it in the sidebar."
        )
    return key


def query_llm(
    prompt: str,
    *,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    temperature: float = 0.7,
    timeout: tuple[float, float] | float = (5.0, 30.0),
    max_retries: int = 2,
    cache_key: Optional[str] = None,
    bypass_cache: bool = False,
    idempotency_key: Optional[str] = None,
) -> str:
    """Send a prompt to the Groq chat completions API with pooling, retries, and caching."""
    resolved_key = resolve_api_key(api_key)
    resolved_model = (model or os.getenv("GROQ_MODEL") or DEFAULT_MODEL).strip()
    request_id = new_request_id()

    if cache_key and is_cache_enabled() and not bypass_cache:
        cached_value = response_cache.get(cache_key)
        if cached_value is not None:
            logger.info(
                "LLM cache hit",
                extra={
                    "request_id": request_id,
                    "event": "llm_cache_hit",
                    "model": resolved_model,
                    "cached": True,
                },
            )
            return cached_value

    if not llm_circuit_breaker.allow_request():
        raise CircuitBreakerOpenError(
            "Groq service is temporarily unavailable (circuit breaker open). "
            "Please retry in 30 seconds."
        )

    headers = {
        "Authorization": f"Bearer {resolved_key}",
        "Content-Type": "application/json",
        "X-Request-ID": request_id,
        "X-Idempotency-Key": idempotency_key or uuid.uuid4().hex,
    }
    payload = {
        "model": resolved_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": temperature,
    }

    session = get_http_session()
    start = time.perf_counter()
    last_error: Optional[Exception] = None

    for attempt in range(max_retries + 1):
        try:
            response = session.post(
                GROQ_API_URL, headers=headers, json=payload, timeout=timeout
            )
            if response.status_code in TRANSIENT_STATUS_CODES and attempt < max_retries:
                time.sleep(0.5 * (2**attempt))
                continue
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"]

            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            latency_tracker.record(latency_ms)
            llm_circuit_breaker.record_success()
            logger.info(
                "LLM request succeeded",
                extra={
                    "request_id": request_id,
                    "event": "llm_success",
                    "model": resolved_model,
                    "latency_ms": latency_ms,
                    "status_code": response.status_code,
                    "cached": False,
                },
            )
            if cache_key and is_cache_enabled():
                response_cache.set(cache_key, content)
            return content

        except requests.exceptions.HTTPError as exc:
            last_error = exc
            status_code = exc.response.status_code if exc.response is not None else 0
            detail = ""
            if exc.response is not None:
                try:
                    detail = (
                        exc.response.json()
                        .get("error", {})
                        .get("message", exc.response.text)
                    )
                except ValueError:
                    detail = exc.response.text
            if status_code >= 500 or status_code == 429:
                llm_circuit_breaker.record_failure()
            logger.error(
                f"Groq API HTTP error {status_code}: {detail}",
                extra={
                    "request_id": request_id,
                    "event": "llm_http_error",
                    "model": resolved_model,
                    "status_code": status_code,
                },
            )
            raise LLMError(f"Groq API error ({status_code}): {detail}") from exc

        except requests.exceptions.RequestException as exc:
            last_error = exc
            if attempt < max_retries:
                time.sleep(0.5 * (2**attempt))
                continue
            llm_circuit_breaker.record_failure()
            logger.error(
                f"Network error contacting Groq API: {exc}",
                extra={
                    "request_id": request_id,
                    "event": "llm_network_error",
                    "model": resolved_model,
                },
            )
            raise LLMError(f"Network error contacting Groq API: {exc}") from exc

        except (KeyError, IndexError, TypeError, ValueError) as exc:
            llm_circuit_breaker.record_failure()
            raise LLMError(f"Unexpected response format from Groq API: {exc}") from exc

    llm_circuit_breaker.record_failure()
    raise LLMError(f"Failed after {max_retries + 1} attempts: {last_error}")
