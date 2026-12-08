"""Activity events streamed to the UI over server-sent events (FR-14, Specification/06-interfaces.md section 6)."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from typing import Any

from .contracts import ActivityEvent, EventType, EvidenceItem, Stage

TERMINAL_EVENTS = {"run.completed", "run.failed"}


class EventBus:
    """In-process publish/subscribe with per-run history, so late subscribers can replay a run.

    ``persist`` (optional) is called for every event, e.g. to write it to the Cosmos DB ``runs`` container.
    """

    def __init__(self, persist: Callable[[ActivityEvent], None] | None = None) -> None:
        self._history: dict[str, list[ActivityEvent]] = defaultdict(list)
        self._subscribers: dict[str, list[asyncio.Queue[ActivityEvent]]] = defaultdict(list)
        self._persist = persist

    def emit(
        self,
        run_id: str,
        type: EventType,
        agent: str,
        stage: Stage,
        title: str,
        detail: str = "",
        *,
        level: str = "info",
        evidence: list[EvidenceItem] | None = None,
        data: dict[str, Any] | None = None,
        trace_id: str | None = None,
    ) -> ActivityEvent:
        event = ActivityEvent(
            type=type,
            run_id=run_id,
            seq=len(self._history[run_id]),
            ts=datetime.now(UTC),
            agent=agent,
            level=level,  # type: ignore[arg-type]
            stage=stage,
            title=title[:200],
            detail=detail[:4000],
            evidence=evidence or [],
            data=data or {},
            trace_id=trace_id,
        )
        self.publish(event)
        return event

    def publish(self, event: ActivityEvent) -> None:
        self._history[event.run_id].append(event)
        if self._persist:
            self._persist(event)
        for queue in list(self._subscribers[event.run_id]):
            queue.put_nowait(event)

    def history(self, run_id: str) -> list[ActivityEvent]:
        return list(self._history.get(run_id, []))

    def load_history(self, run_id: str, events: list[ActivityEvent]) -> None:
        """Restores the history of a run after a process restart (FR-11)."""
        if not self._history.get(run_id):
            self._history[run_id] = sorted(events, key=lambda e: e.seq)

    async def subscribe(self, run_id: str, after_seq: int = -1) -> AsyncIterator[ActivityEvent]:
        """Yields past events with ``seq > after_seq`` and then live events until the run ends."""
        queue: asyncio.Queue[ActivityEvent] = asyncio.Queue()
        self._subscribers[run_id].append(queue)
        try:
            last = after_seq
            for event in self.history(run_id):
                if event.seq > last:
                    last = event.seq
                    yield event
                    if event.type in TERMINAL_EVENTS:
                        return
            while True:
                event = await queue.get()
                if event.seq <= last:
                    continue
                last = event.seq
                yield event
                if event.type in TERMINAL_EVENTS:
                    return
        finally:
            self._subscribers[run_id].remove(queue)


def to_sse(event: ActivityEvent) -> str:
    """Formats one event as an SSE frame; ``id`` is the sequence number (used with ``Last-Event-ID``)."""
    return f"id: {event.seq}\nevent: {event.type}\ndata: {json.dumps(event.dump(), separators=(',', ':'))}\n\n"


def event_document(event: ActivityEvent) -> dict[str, Any]:
    """Cosmos DB ``runs`` container document for one event."""
    return {"id": f"{event.run_id}:evt:{event.seq:04d}", "runId": event.run_id, "docType": "event", **event.dump()}
