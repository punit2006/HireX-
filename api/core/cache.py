"""Cache-aside layer (Redis with thread-safe in-memory TTL fallback)."""

import hashlib
import os
import threading
import time
from typing import Optional

from api.core.logging_config import get_logger

logger = get_logger("hirex.cache")


class ResponseCache:
    """Caches non-PII LLM responses keyed by hashed prompt parameters."""

    def __init__(self, ttl_seconds: Optional[int] = None) -> None:
        self.ttl_seconds = ttl_seconds or int(os.getenv("CACHE_TTL_SECONDS", "3600"))
        self._memory: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()
        self._redis = self._connect_redis()

    @staticmethod
    def _connect_redis():
        redis_url = os.getenv("REDIS_URL", "").strip()
        if not redis_url:
            return None
        try:
            import redis

            client = redis.Redis.from_url(
                redis_url,
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
            )
            client.ping()
            logger.info("Connected to Redis cache", extra={"event": "redis_connected"})
            return client
        except Exception as exc:
            logger.warning(
                f"Redis unavailable, falling back to in-memory cache: {exc}",
                extra={"event": "redis_fallback"},
            )
            return None

    @staticmethod
    def make_key(namespace: str, *parts: str) -> str:
        digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:32]
        return f"hirex:{namespace}:{digest}"

    def get(self, key: str) -> Optional[str]:
        if self._redis is not None:
            try:
                return self._redis.get(key)
            except Exception as exc:
                logger.warning(
                    f"Redis get failed: {exc}", extra={"event": "redis_error"}
                )

        now = time.monotonic()
        with self._lock:
            entry = self._memory.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if now >= expires_at:
                del self._memory[key]
                return None
            return value

    def set(self, key: str, value: str) -> None:
        if self._redis is not None:
            try:
                self._redis.setex(key, self.ttl_seconds, value)
                return
            except Exception as exc:
                logger.warning(
                    f"Redis set failed: {exc}", extra={"event": "redis_error"}
                )

        expires_at = time.monotonic() + self.ttl_seconds
        with self._lock:
            self._memory[key] = (expires_at, value)

    def clear(self) -> None:
        with self._lock:
            self._memory.clear()


response_cache = ResponseCache()
