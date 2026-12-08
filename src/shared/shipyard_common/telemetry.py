"""OpenTelemetry setup (NFR-06). Every span carries ``shipyard.run_id`` taken from W3C baggage,
so one trace per run spans UI, Orchestrator, A2A (through APIM), MCP tools, solver and Commit API.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .config import get_settings

try:
    from opentelemetry.sdk.trace import SpanProcessor
except ImportError:  # the telemetry extra is optional; configure() then disables export
    SpanProcessor = object  # type: ignore[assignment,misc]

RUN_ID_ATTRIBUTE = "shipyard.run_id"
_configured = False
log = logging.getLogger("shipyard.telemetry")


def configure(service_name: str) -> None:
    """Configures Azure Monitor export when ``APPLICATIONINSIGHTS_CONNECTION_STRING`` is set; no-op otherwise."""
    global _configured
    if _configured:
        return
    _configured = True
    settings = get_settings()
    if not settings.appinsights_connection_string:
        return
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
        from opentelemetry.sdk.resources import Resource

        configure_azure_monitor(
            connection_string=settings.appinsights_connection_string,
            resource=Resource.create({"service.name": service_name}),
            span_processors=[RunIdSpanProcessor()],
        )
        try:
            from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

            HTTPXClientInstrumentor().instrument()
        except ImportError:
            pass
    except ImportError:
        log.warning("azure-monitor-opentelemetry is not installed; telemetry export is disabled")


class RunIdSpanProcessor(SpanProcessor):
    """Copies the ``shipyard.run_id`` baggage entry to every span started in the context.

    Subclasses the SDK's ``SpanProcessor``: the SDK also calls private hooks such as ``_on_ending`` on every span
    processor when a span ends, and only the base class provides them.
    """

    def on_start(self, span: Any, parent_context: Any = None) -> None:
        from opentelemetry import baggage

        run_id = baggage.get_baggage(RUN_ID_ATTRIBUTE, parent_context)
        if run_id:
            span.set_attribute(RUN_ID_ATTRIBUTE, str(run_id))

    def on_end(self, span: Any) -> None:
        return None

    def shutdown(self) -> None:
        return None

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


@contextmanager
def run_context(run_id: str, span_name: str, **attributes: Any) -> Iterator[Any]:
    """Starts a span with the run ID and puts the run ID in baggage for downstream calls."""
    from opentelemetry import baggage, context, trace

    token = context.attach(baggage.set_baggage(RUN_ID_ATTRIBUTE, run_id))
    try:
        tracer = trace.get_tracer("shipyard")
        with tracer.start_as_current_span(span_name, attributes={RUN_ID_ATTRIBUTE: run_id, **attributes}) as span:
            yield span
    finally:
        context.detach(token)


def current_trace_id() -> str | None:
    from opentelemetry import trace

    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx and ctx.trace_id else None
