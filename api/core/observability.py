"""Observability helpers: optional Sentry, OpenTelemetry, and p95 latency tracking."""

from __future__ import annotations

import os
import threading
from collections import deque
from typing import Optional

from api.core.logging_config import get_logger

logger = get_logger("hirex.observability")

_initialized = False
_init_lock = threading.Lock()


class LatencyTracker:
    """Thread-safe rolling window tracker for p50/p95 latency metrics."""

    def __init__(self, maxlen: int = 200) -> None:
        self._samples: deque[float] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def record(self, latency_ms: float) -> None:
        with self._lock:
            self._samples.append(latency_ms)

    def snapshot(self) -> dict[str, Optional[float] | int]:
        with self._lock:
            if not self._samples:
                return {"count": 0, "p50_ms": None, "p95_ms": None}
            ordered = sorted(self._samples)
            n = len(ordered)
            p50 = ordered[int(0.50 * (n - 1))]
            p95 = ordered[int(0.95 * (n - 1))]
            return {
                "count": n,
                "p50_ms": round(p50, 2),
                "p95_ms": round(p95, 2),
            }


latency_tracker = LatencyTracker()


def init_observability() -> None:
    """Initialize optional Sentry error tracking and OpenTelemetry tracing once."""
    global _initialized
    with _init_lock:
        if _initialized:
            return
        _initialized = True

        sentry_dsn = os.getenv("SENTRY_DSN", "").strip()
        if sentry_dsn:
            try:
                import sentry_sdk

                sentry_sdk.init(
                    dsn=sentry_dsn,
                    environment=os.getenv("APP_ENV", "production"),
                    release=os.getenv("APP_VERSION", "1.0.0"),
                    traces_sample_rate=float(os.getenv("SENTRY_TRACES_RATE", "0.1")),
                    send_default_pii=False,
                )
                logger.info("Sentry initialized", extra={"event": "sentry_init"})
            except ImportError:
                logger.warning(
                    "SENTRY_DSN is set but sentry-sdk is not installed",
                    extra={"event": "sentry_missing"},
                )

        otel_endpoint = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
        if otel_endpoint:
            try:
                from opentelemetry import trace
                from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                    OTLPSpanExporter,
                )
                from opentelemetry.sdk.resources import Resource
                from opentelemetry.sdk.trace import TracerProvider
                from opentelemetry.sdk.trace.export import BatchSpanProcessor

                provider = TracerProvider(
                    resource=Resource.create({"service.name": "hirex"})
                )
                provider.add_span_processor(
                    BatchSpanProcessor(OTLPSpanExporter(endpoint=otel_endpoint))
                )
                trace.set_tracer_provider(provider)
                logger.info("OpenTelemetry initialized", extra={"event": "otel_init"})
            except ImportError:
                logger.warning(
                    "OTEL_EXPORTER_OTLP_ENDPOINT is set but opentelemetry is not installed",
                    extra={"event": "otel_missing"},
                )
