"""``shipyard_common.telemetry``: the run ID span processor on a real OpenTelemetry SDK tracer provider (NFR-06)."""

from __future__ import annotations

from opentelemetry import baggage, context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from shipyard_common import telemetry


def test_run_id_span_processor_tags_spans_that_end_cleanly() -> None:
    """Covers: NFR-06 (VAL-C05)."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(telemetry.RunIdSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")

    token = context.attach(baggage.set_baggage(telemetry.RUN_ID_ATTRIBUTE, "run-0001"))
    try:
        # Ending a span runs every hook that the SDK calls on its span processors (for example _on_ending).
        with tracer.start_as_current_span("in-run"):
            pass
    finally:
        context.detach(token)
    with tracer.start_as_current_span("outside-run"):
        pass

    spans = {span.name: span for span in exporter.get_finished_spans()}
    assert set(spans) == {"in-run", "outside-run"}
    assert spans["in-run"].attributes[telemetry.RUN_ID_ATTRIBUTE] == "run-0001"
    assert telemetry.RUN_ID_ATTRIBUTE not in spans["outside-run"].attributes
