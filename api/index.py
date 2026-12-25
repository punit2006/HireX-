"""Vercel-compatible FastAPI serverless entrypoint for HireX."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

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

app = FastAPI(title="HireX API", version=os.getenv("APP_VERSION", "1.0.0"))


class CandidateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    email: str = Field(..., min_length=3, max_length=254)
    phone: str = Field("", max_length=30)
    experience: int = Field(2, ge=0, le=50)
    position: str = Field("", max_length=120)
    location: str = Field("", max_length=120)
    tech_stack: str = Field(..., min_length=1, max_length=1000)
    model: Optional[str] = None
    bypass_cache: bool = False


class SolutionRequest(BaseModel):
    tech_stack: str = Field(..., min_length=1, max_length=1000)
    experience: int = Field(2, ge=0, le=50)
    position: str = Field("", max_length=120)
    questions: str = Field(..., min_length=1, max_length=8000)
    model: Optional[str] = None
    bypass_cache: bool = False


class ThinkingRequest(BaseModel):
    tech_stack: str = Field(..., min_length=1, max_length=1000)
    experience: int = Field(2, ge=0, le=50)
    position: str = Field("", max_length=120)
    model: Optional[str] = None
    bypass_cache: bool = False


def _client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "anonymous"


def _validate_candidate(body: CandidateRequest) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not body.name.strip():
        errors["name"] = "Full Name is required."
    if not EMAIL_PATTERN.match(body.email.strip()):
        errors["email"] = "Enter a valid email address."
    if body.phone.strip() and not PHONE_PATTERN.match(body.phone.strip()):
        errors["phone"] = "Enter a valid phone number."
    if not body.tech_stack.strip():
        errors["tech_stack"] = "Tech Stack is required."
    return errors


def _run_llm(
    request: Request,
    prompt: str,
    *,
    model: Optional[str],
    cache_key: str,
    bypass_cache: bool,
    api_key_override: Optional[str],
    idempotency_key: Optional[str],
) -> tuple[str, str]:
    req_id = new_request_id()
    if is_rate_limit_enabled():
        try:
            rate_limiter.check_and_consume(_client_key(request))
        except RateLimitExceeded as exc:
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": str(exc.retry_after_seconds)},
            ) from exc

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
        return content, req_id
    except CircuitBreakerOpenError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/health")
@app.get("/api/healthz")
@app.get("/api/readyz")
def health() -> JSONResponse:
    return JSONResponse(
        {
            "status": "ok",
            "environment": os.getenv("APP_ENV", "production"),
            "latency": latency_tracker.snapshot(),
        }
    )


@app.get("/api/config")
def get_config() -> JSONResponse:
    has_server_key = bool(
        (os.getenv("GROQ_API_KEY") or os.getenv("APII") or "").strip()
    )
    return JSONResponse(
        {
            "models": AVAILABLE_MODELS,
            "default_model": os.getenv("GROQ_MODEL", DEFAULT_MODEL),
            "server_key_configured": has_server_key,
            "features": {
                "thinking_questions": is_thinking_questions_enabled(),
                "markdown_export": is_markdown_export_enabled(),
            },
        }
    )


@app.post("/api/questions")
def create_questions(
    body: CandidateRequest,
    request: Request,
    x_groq_api_key: Optional[str] = Header(default=None),
    x_idempotency_key: Optional[str] = Header(default=None),
) -> JSONResponse:
    errors = _validate_candidate(body)
    if errors:
        raise HTTPException(status_code=422, detail={"field_errors": errors})

    model = (body.model or os.getenv("GROQ_MODEL") or DEFAULT_MODEL).strip()
    prompt = generate_question_only_prompt(
        body.tech_stack.strip(), body.experience, body.position.strip()
    )
    cache_key = response_cache.make_key(
        "questions",
        model,
        body.tech_stack.strip().lower(),
        str(body.experience),
        body.position.strip().lower(),
    )
    content, req_id = _run_llm(
        request,
        prompt,
        model=model,
        cache_key=cache_key,
        bypass_cache=body.bypass_cache,
        api_key_override=x_groq_api_key,
        idempotency_key=x_idempotency_key,
    )
    return JSONResponse({"questions": content, "request_id": req_id})


@app.post("/api/solutions")
def create_solutions(
    body: SolutionRequest,
    request: Request,
    x_groq_api_key: Optional[str] = Header(default=None),
    x_idempotency_key: Optional[str] = Header(default=None),
) -> JSONResponse:
    model = (body.model or os.getenv("GROQ_MODEL") or DEFAULT_MODEL).strip()
    prompt = generate_solution_only_prompt(
        body.tech_stack.strip(),
        body.experience,
        body.questions.strip(),
        body.position.strip(),
    )
    cache_key = response_cache.make_key(
        "solutions",
        model,
        body.tech_stack.strip().lower(),
        str(body.experience),
        body.questions.strip(),
    )
    content, req_id = _run_llm(
        request,
        prompt,
        model=model,
        cache_key=cache_key,
        bypass_cache=body.bypass_cache,
        api_key_override=x_groq_api_key,
        idempotency_key=x_idempotency_key,
    )
    return JSONResponse({"solutions": content, "request_id": req_id})


@app.post("/api/thinking")
def create_thinking_questions(
    body: ThinkingRequest,
    request: Request,
    x_groq_api_key: Optional[str] = Header(default=None),
    x_idempotency_key: Optional[str] = Header(default=None),
) -> JSONResponse:
    if not is_thinking_questions_enabled():
        raise HTTPException(
            status_code=403, detail="Thinking questions feature is disabled."
        )
    model = (body.model or os.getenv("GROQ_MODEL") or DEFAULT_MODEL).strip()
    prompt = generate_thinking_prompt(
        body.tech_stack.strip(), body.experience, body.position.strip()
    )
    cache_key = response_cache.make_key(
        "thinking",
        model,
        body.tech_stack.strip().lower(),
        str(body.experience),
        body.position.strip().lower(),
    )
    content, req_id = _run_llm(
        request,
        prompt,
        model=model,
        cache_key=cache_key,
        bypass_cache=body.bypass_cache,
        api_key_override=x_groq_api_key,
        idempotency_key=x_idempotency_key,
    )
    return JSONResponse({"thinking_questions": content, "request_id": req_id})
