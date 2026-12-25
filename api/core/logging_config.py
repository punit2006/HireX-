"""Structured JSON logging with automatic secret and PII redaction."""

import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-._~+/]+=*", re.IGNORECASE)
_GROQ_KEY_RE = re.compile(r"gsk_[A-Za-z0-9]{10,}")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


def redact_sensitive(value: str) -> str:
    """Redact API keys, bearer tokens, and email addresses from log strings."""
    masked = _BEARER_RE.sub(r"\1[REDACTED]", value)
    masked = _GROQ_KEY_RE.sub("[REDACTED_GROQ_KEY]", masked)
    masked = _EMAIL_RE.sub("[REDACTED_EMAIL]", masked)
    return masked


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON with redacted sensitive fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive(record.getMessage()),
        }
        for attr in (
            "request_id",
            "event",
            "latency_ms",
            "model",
            "status_code",
            "cached",
        ):
            val = getattr(record, attr, None)
            if val is not None:
                payload[attr] = val
        if record.exc_info:
            payload["exception"] = redact_sensitive(
                self.formatException(record.exc_info)
            )
        return json.dumps(payload, default=str)


def get_logger(name: str = "hirex") -> logging.Logger:
    """Return a configured JSON logger without duplicating handlers."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        logger.addHandler(handler)
        level_name = os.getenv("LOG_LEVEL", "INFO").upper()
        logger.setLevel(getattr(logging, level_name, logging.INFO))
        logger.propagate = False
    return logger


def new_request_id() -> str:
    """Generate a short correlation ID for tracing an action across logs."""
    return uuid.uuid4().hex[:12]
