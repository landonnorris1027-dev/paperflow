"""SSE stream router for workspace-scoped real-time events (M2)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from paperflow.core.events import (
    KEEPALIVE_INTERVAL_SECONDS,
    WorkspaceEventBus,
    parse_topics_query,
)


def events_router(event_bus: WorkspaceEventBus) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["events"])

    @router.get("/events")
    async def stream_events(
        request: Request,
        topics: str | None = None,
    ) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        selected_topics = parse_topics_query(topics)
        last_event_id = request.headers.get("last-event-id")
        subscriber = event_bus.subscribe(
            loop,
            topics=selected_topics,
            last_event_id=last_event_id,
        )

        async def _generator() -> AsyncIterator[str]:
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        frame = await asyncio.wait_for(
                            subscriber.queue.get(),
                            timeout=KEEPALIVE_INTERVAL_SECONDS,
                        )
                    except TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if frame is None:
                        break
                    yield frame
            finally:
                event_bus.unsubscribe(subscriber)

        return StreamingResponse(
            _generator(),
            media_type="text/event-stream; charset=utf-8",
            headers={
                "Cache-Control": "no-cache, no-store",
                "X-Accel-Buffering": "no",
            },
        )

    return router


__all__ = ["events_router"]
