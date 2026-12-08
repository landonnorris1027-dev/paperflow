"""Workspace-scoped SSE event bus with composite cursors and atomic snapshot barriers."""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar
from uuid import uuid4

from paperflow.core.db import resolve_workspace
from paperflow.core.models import EventCursor

T = TypeVar("T")

ALL_SSE_TOPICS: frozenset[str] = frozenset(
    {"document", "task", "worktree", "audit", "annotations", "metrics", "figures"}
)
DEFAULT_BUFFER_MAX_EVENTS = 500
DEFAULT_BUFFER_TTL_SECONDS = 600.0
KEEPALIVE_INTERVAL_SECONDS = 15.0


def compute_workspace_id(workspace: Path) -> str:
    """Return the canonical 16-hex workspace fingerprint."""

    canonical = str(resolve_workspace(workspace))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _path_topic(path: str) -> str | None:
    stripped = path.strip()
    if stripped.startswith("/api/"):
        rest = stripped[len("/api/") :]
    elif stripped.startswith("/"):
        rest = stripped[1:]
    else:
        rest = stripped
    head = rest.split("/", 1)[0].split("?", 1)[0]
    if head == "worktrees":
        return "worktree"
    if head == "tasks":
        return "task"
    if head in {"document", "audit", "annotations", "metrics", "figures"}:
        return head
    return None


def _event_topics(event_name: str, payload: dict[str, Any]) -> set[str]:
    if event_name == "resource.invalidated":
        paths = payload.get("paths")
        if not isinstance(paths, list):
            return set()
        found = set()
        for entry in paths:
            if isinstance(entry, str):
                topic = _path_topic(entry)
                if topic is not None:
                    found.add(topic)
        return found
    prefix = event_name.split(".", 1)[0]
    if prefix in ALL_SSE_TOPICS:
        return {prefix}
    return set()


@dataclass(frozen=True)
class SseEventRecord:
    workspace_id: str
    server_epoch: str
    event_id: int
    event: str
    timestamp: str
    task_id: str | None
    payload: dict[str, Any]
    monotonic_ts: float

    @property
    def cursor_id(self) -> str:
        return f"{self.workspace_id}:{self.server_epoch}:{self.event_id}"

    def to_data_dict(self) -> dict[str, Any]:
        return {
            "workspace_id": self.workspace_id,
            "server_epoch": self.server_epoch,
            "event_id": self.event_id,
            "timestamp": self.timestamp,
            "task_id": self.task_id,
            "payload": self.payload,
        }

    def format_sse(self) -> str:
        body = json.dumps(self.to_data_dict(), ensure_ascii=False, separators=(",", ":"))
        return f"id: {self.cursor_id}\nevent: {self.event}\ndata: {body}\n\n"


@dataclass(frozen=True)
class SseControlFrame:
    event: str
    payload: dict[str, Any]

    def format_sse(self) -> str:
        body = json.dumps(self.payload, ensure_ascii=False, separators=(",", ":"))
        return f"event: {self.event}\ndata: {body}\n\n"


class _Subscriber:
    def __init__(
        self,
        topics: frozenset[str],
        loop: asyncio.AbstractEventLoop,
        *,
        task_id: str | None = None,
    ) -> None:
        self.topics = topics
        self.loop = loop
        self.task_id = task_id
        self.queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=1024)
        self.closed = False

    def matches(self, record: SseEventRecord) -> bool:
        if self.task_id is not None and record.task_id != self.task_id:
            return False
        return bool(_event_topics(record.event, record.payload) & self.topics)

    def push_frame(self, frame_text: str) -> None:
        if self.closed:
            return
        try:
            current_loop = asyncio.get_running_loop()
        except RuntimeError:
            current_loop = None

        if current_loop is self.loop:
            self._enqueue_nowait(frame_text)
        else:
            try:
                self.loop.call_soon_threadsafe(self._enqueue_nowait, frame_text)
            except RuntimeError:
                self.closed = True

    def _enqueue_nowait(self, frame_text: str | None) -> None:
        if self.closed:
            return
        try:
            self.queue.put_nowait(frame_text)
        except asyncio.QueueFull:
            # Close slow subscriber so the client reconnects and re-syncs cleanly
            # via Last-Event-ID or stream.reset instead of silently dropping frames.
            self.closed = True
            while not self.queue.empty():
                try:
                    self.queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            with suppress(asyncio.QueueFull):
                self.queue.put_nowait(None)


class WorkspaceEventBus:
    """Single publisher per workspace binding SSE stream and REST snapshot watermarks."""

    def __init__(
        self,
        workspace: str | Path | None,
        *,
        server_epoch: str | None = None,
        max_events: int = DEFAULT_BUFFER_MAX_EVENTS,
        ttl_seconds: float = DEFAULT_BUFFER_TTL_SECONDS,
    ) -> None:
        self.workspace = resolve_workspace(workspace)
        self.workspace_id = compute_workspace_id(self.workspace)
        self.server_epoch = server_epoch or str(uuid4())
        self.max_events = max(1, max_events)
        self.ttl_seconds = max(1.0, ttl_seconds)
        self._lock = threading.RLock()
        self._seq = 0
        self._buffer: deque[SseEventRecord] = deque()
        self._subscribers: list[_Subscriber] = []

    @contextmanager
    def barrier(self) -> Iterator[None]:
        """Acquire the workspace version barrier shared by publishers and snapshot readers."""

        with self._lock:
            yield

    def current_cursor(self) -> EventCursor:
        with self._lock:
            return EventCursor(
                workspace_id=self.workspace_id,
                server_epoch=self.server_epoch,
                event_id=self._seq,
            )

    def snapshot_with_cursor(self, builder: Callable[[], T]) -> tuple[T, EventCursor]:
        """Build a snapshot and sample its ``event_cursor`` inside the same barrier."""

        with self._lock:
            snapshot = builder()
            cursor = EventCursor(
                workspace_id=self.workspace_id,
                server_epoch=self.server_epoch,
                event_id=self._seq,
            )
            return snapshot, cursor

    def _prune_locked(self, now_mono: float) -> None:
        cutoff = now_mono - self.ttl_seconds
        while self._buffer and self._buffer[0].monotonic_ts < cutoff:
            self._buffer.popleft()
        while len(self._buffer) > self.max_events:
            self._buffer.popleft()

    def publish(
        self,
        event: str,
        payload: dict[str, Any],
        *,
        task_id: str | None = None,
    ) -> SseEventRecord:
        """Append one versioned event to the ring buffer and fan out to live subscribers."""

        with self._lock:
            now_mono = time.monotonic()
            self._prune_locked(now_mono)
            self._seq += 1
            record = SseEventRecord(
                workspace_id=self.workspace_id,
                server_epoch=self.server_epoch,
                event_id=self._seq,
                event=event,
                timestamp=_now_iso(),
                task_id=task_id,
                payload=dict(payload),
                monotonic_ts=now_mono,
            )
            self._buffer.append(record)
            self._prune_locked(now_mono)
            for sub in list(self._subscribers):
                if sub.closed:
                    self._subscribers.remove(sub)
                    continue
                if sub.matches(record):
                    sub.push_frame(self._format_for_subscriber(record, sub))
            return record

    def publish_invalidated(
        self,
        paths: list[str],
        *,
        task_id: str | None = None,
    ) -> SseEventRecord:
        unique_paths = list(dict.fromkeys(paths))
        return self.publish("resource.invalidated", {"paths": unique_paths}, task_id=task_id)

    def _format_for_subscriber(self, record: SseEventRecord, sub: _Subscriber) -> str:
        if record.event != "resource.invalidated" or sub.topics == ALL_SSE_TOPICS:
            return record.format_sse()
        filtered = [
            p
            for p in record.payload.get("paths", [])
            if isinstance(p, str) and (_path_topic(p) in sub.topics)
        ]
        scoped = SseEventRecord(
            workspace_id=record.workspace_id,
            server_epoch=record.server_epoch,
            event_id=record.event_id,
            event=record.event,
            timestamp=record.timestamp,
            task_id=record.task_id,
            payload={"paths": filtered},
            monotonic_ts=record.monotonic_ts,
        )
        return scoped.format_sse()

    def subscribe(
        self,
        loop: asyncio.AbstractEventLoop,
        *,
        topics: frozenset[str] | None = None,
        last_event_id: str | None = None,
        task_id: str | None = None,
    ) -> _Subscriber:
        """Atomically register a subscriber, compute replay/reset, and queue initial frames."""

        selected_topics = topics if topics else ALL_SSE_TOPICS
        sub = _Subscriber(selected_topics, loop, task_id=task_id)
        with self._lock:
            now_mono = time.monotonic()
            self._prune_locked(now_mono)
            latest = self._seq
            initial_frames: list[str] = []

            if last_event_id is None or not last_event_id.strip():
                initial_frames.append(
                    SseControlFrame(
                        "stream.connected",
                        {
                            "workspace_id": self.workspace_id,
                            "server_epoch": self.server_epoch,
                            "latest_event_id": latest,
                        },
                    ).format_sse()
                )
            else:
                reset_reason, parsed_seq = self._validate_cursor_locked(last_event_id.strip())
                if reset_reason is not None:
                    initial_frames.append(
                        SseControlFrame(
                            "stream.reset",
                            {
                                "reason": reset_reason,
                                "workspace_id": self.workspace_id,
                                "server_epoch": self.server_epoch,
                                "latest_event_id": latest,
                            },
                        ).format_sse()
                    )
                else:
                    assert parsed_seq is not None
                    for record in self._buffer:
                        if record.event_id > parsed_seq and sub.matches(record):
                            initial_frames.append(self._format_for_subscriber(record, sub))
                    initial_frames.append(
                        SseControlFrame(
                            "stream.connected",
                            {
                                "workspace_id": self.workspace_id,
                                "server_epoch": self.server_epoch,
                                "latest_event_id": latest,
                            },
                        ).format_sse()
                    )

            for frame in initial_frames:
                sub.push_frame(frame)
            self._subscribers.append(sub)
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        sub.closed = True
        with self._lock:
            if sub in self._subscribers:
                self._subscribers.remove(sub)

    def close_all(self) -> None:
        with self._lock:
            for sub in self._subscribers:
                sub.closed = True
                with suppress(RuntimeError):
                    sub.loop.call_soon_threadsafe(sub._enqueue_nowait, None)
            self._subscribers.clear()

    def _validate_cursor_locked(self, cursor: str) -> tuple[str | None, int | None]:
        parts = cursor.split(":")
        if len(parts) != 3:
            return "invalid_cursor", None
        ws_id, epoch, raw_seq = parts
        if not ws_id or not epoch or not raw_seq.isdigit():
            return "invalid_cursor", None
        seq = int(raw_seq)
        if seq < 0:
            return "invalid_cursor", None
        if ws_id != self.workspace_id:
            return "workspace_changed", None
        if epoch != self.server_epoch:
            return "server_restarted", None
        if seq > self._seq:
            return "invalid_cursor", None
        if not self._buffer:
            if seq == self._seq:
                return None, seq
            return "buffer_overflow", None
        oldest_seq = self._buffer[0].event_id
        if seq < oldest_seq - 1:
            return "buffer_overflow", None
        return None, seq


def parse_topics_query(raw: str | None) -> frozenset[str]:
    if raw is None or not raw.strip():
        return ALL_SSE_TOPICS
    requested = {item.strip() for item in raw.split(",") if item.strip()}
    valid = requested & ALL_SSE_TOPICS
    return frozenset(valid) if valid else ALL_SSE_TOPICS


__all__ = [
    "ALL_SSE_TOPICS",
    "DEFAULT_BUFFER_MAX_EVENTS",
    "DEFAULT_BUFFER_TTL_SECONDS",
    "KEEPALIVE_INTERVAL_SECONDS",
    "SseControlFrame",
    "SseEventRecord",
    "WorkspaceEventBus",
    "compute_workspace_id",
    "parse_topics_query",
]
