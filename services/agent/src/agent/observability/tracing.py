"""OpenTelemetry provider construction for the API and synthetic eval drivers."""

import os

from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanProcessor


def trace_provider(project: str, *processors: SpanProcessor) -> TracerProvider:
    resource = Resource.create(
        {
            "service.name": os.getenv("OTEL_SERVICE_NAME") or project,
            "openinference.project.name": project,
        }
    )
    provider = TracerProvider(resource=resource, shutdown_on_exit=False)
    for processor in processors:
        provider.add_span_processor(processor)
    return provider


def otlp_provider(project: str) -> TracerProvider | None:
    if os.getenv("OTEL_SDK_DISABLED", "").strip().lower() == "true":
        return None
    if not (
        os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    ):
        return None

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    return trace_provider(project, BatchSpanProcessor(OTLPSpanExporter()))
