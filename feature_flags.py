"""Environment-backed feature flags for safe runtime toggling."""

import os


def _is_enabled(env_var: str, default: bool = True) -> bool:
    raw = os.getenv(env_var)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def is_thinking_questions_enabled() -> bool:
    return _is_enabled("ENABLE_THINKING_QUESTIONS", default=True)


def is_markdown_export_enabled() -> bool:
    return _is_enabled("ENABLE_MARKDOWN_EXPORT", default=True)


def is_cache_enabled() -> bool:
    return _is_enabled("ENABLE_CACHE", default=True)


def is_rate_limit_enabled() -> bool:
    return _is_enabled("ENABLE_RATE_LIMIT", default=True)
