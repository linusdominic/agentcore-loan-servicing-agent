"""OpenTelemetry tracing with one of two exporters.

    otlp   OTLP over HTTP to whatever OTEL_EXPORTER_OTLP_ENDPOINT names (CloudWatch
           through the AWS Distro collector in production)
    jsonl  one JSON object per finished span, appended to a file, for the local stack

Strands creates the spans for the agent invocation, each model call and each tool call.
The gateway creates its own for authentication, policy evaluation and the Lambda call.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SimpleSpanProcessor,
    SpanExporter,
    SpanExportResult,
)


class JsonlSpanExporter(SpanExporter):
    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _record(span: ReadableSpan) -> dict[str, Any]:
        context = span.get_span_context()
        start, end = span.start_time or 0, span.end_time or 0
        return {
            "name": span.name,
            "trace_id": f"{context.trace_id:032x}" if context else None,
            "span_id": f"{context.span_id:016x}" if context else None,
            "parent_span_id": f"{span.parent.span_id:016x}" if span.parent else None,
            "service": span.resource.attributes.get("service.name"),
            "start_unix_nano": start,
            "duration_ms": round((end - start) / 1_000_000, 3),
            "status": span.status.status_code.name,
            "attributes": dict(span.attributes or {}),
            "events": [{"name": event.name, "attributes": dict(event.attributes or {})} for event in span.events],
        }

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        lines = "".join(json.dumps(self._record(span), default=str) + "\n" for span in spans)
        with self._lock, self._path.open("a", encoding="utf-8") as handle:
            handle.write(lines)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


def configure_tracing(service_name: str, exporter: str, trace_file: Path | None = None) -> TracerProvider:
    """Install the global tracer provider. `exporter` is "jsonl", "otlp" or "none"."""
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if exporter == "jsonl":
        if trace_file is None:
            raise ValueError("the jsonl exporter needs a trace file")
        provider.add_span_processor(SimpleSpanProcessor(JsonlSpanExporter(trace_file)))
    elif exporter == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    elif exporter != "none":
        raise ValueError(f"unknown trace exporter {exporter!r}")
    trace.set_tracer_provider(provider)
    return provider
