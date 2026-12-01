"""In-process job registry for long-running workbench tasks.

Phase 1B uses a single worker so SQLite writes and the FastEmbed model are
serialised.  Jobs live only for the lifetime of the server process; callers
poll ``GET /api/jobs/{job_id}`` and read the structured result or error.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from paperflow.api.errors import payload_for_exception
from paperflow.core.db import PaperFlowError
from paperflow.core.models import AgentPermissionChoice, AgentPermissionPrompt, AgentPermissionReply

logger = logging.getLogger("paperflow.api.jobs")

JobStatus = Literal["queued", "running", "succeeded", "failed"]
JobResult = dict[str, object]
JobRunner = Callable[["Job"], JobResult | None]


class JobConflict(Exception):
    def __init__(self, job_id: str) -> None:
        super().__init__("An exclusive job is already queued or running.")
        self.job_id = job_id


@dataclass
class _PendingPermission:
    prompt: AgentPermissionPrompt
    deadline: float
    answered: threading.Event = field(default_factory=threading.Event)
    decision: AgentPermissionChoice | None = None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _elapsed(start: str | None, end: str | None) -> float | None:
    if start is None:
        return None
    try:
        begun = datetime.fromisoformat(start)
        finished = datetime.fromisoformat(end) if end is not None else datetime.now(UTC)
    except ValueError:
        return None
    return round(max(0.0, (finished - begun).total_seconds()), 3)


@dataclass(eq=False)
class Job:
    """Mutable job state guarded by its own lock."""

    job_id: str
    kind: str
    status: JobStatus = "queued"
    created_at: str = field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    result: JobResult | None = None
    error: dict[str, object] | None = None
    logs: list[str] = field(default_factory=list)
    exclusive_key: str | None = None
    cancellation: threading.Event = field(default_factory=threading.Event, repr=False)
    confirmation: Callable[[], None] | None = field(default=None, repr=False)
    _permission: _PendingPermission | None = field(default=None, init=False, repr=False)
    _lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def log(self, message: str) -> None:
        with self._lock:
            self.logs.append(message)
            if len(self.logs) > 200:
                del self.logs[: len(self.logs) - 200]

    def start(self) -> None:
        with self._lock:
            self.status = "running"
            self.started_at = _now()
            self.logs.append("作业开始。")

    def succeed(self, result: JobResult | None) -> None:
        with self._lock:
            if self.cancellation.is_set():
                self.fail({
                    "ok": False, "error_code": "ERR_AGENT_CANCELLED",
                    "message": "The Agent task was cancelled.",
                })
                return
            self.status = "succeeded"
            self.finished_at = _now()
            self.result = result
            self.logs.append("作业完成。")

    def fail(self, error: dict[str, object]) -> None:
        with self._lock:
            self.confirmation = None
            self.status = "failed"
            self.finished_at = _now()
            self.error = error
            code = error.get("error_code")
            self.logs.append(f"作业失败: {code if isinstance(code, str) else 'ERR_INTERNAL'}")

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            available = self._permission
            return {
                "job_id": self.job_id,
                "kind": self.kind,
                "status": self.status,
                "created_at": self.created_at,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "elapsed_seconds": _elapsed(self.started_at, self.finished_at),
                "result": self.result.copy() if self.result is not None else None,
                "error": self.error,
                "logs": list(self.logs),
                **({"permission": available.prompt.model_dump(mode="json")}
                   if available and available.decision is None and not self.cancellation.is_set()
                   and time.monotonic() < available.deadline else {}),
            }

    def cancel(self) -> bool:
        with self._lock:
            if self.status not in {"queued", "running"}:
                return False
            self.cancellation.set()
            if self._permission is not None:
                self._permission.answered.set()
            return True

    def wait_for_permission(
        self, prompt: AgentPermissionPrompt, deadline: float,
    ) -> AgentPermissionChoice | None:
        pending = _PendingPermission(prompt, deadline)
        with self._lock:
            if self.cancellation.is_set():
                return None
            self._permission = pending
        try:
            pending.answered.wait(max(0.0, deadline - time.monotonic()))
            with self._lock:
                return pending.decision
        finally:
            with self._lock:
                self._permission = None

    def answer_permission(self, reply: AgentPermissionReply) -> bool:
        with self._lock:
            pending = self._permission
            if (
                pending is None or pending.prompt.request_id != reply.request_id
                or pending.decision is not None or self.cancellation.is_set()
                or time.monotonic() >= pending.deadline
                or (
                    reply.decision is AgentPermissionChoice.ALLOW_ONCE
                    and not pending.prompt.read_paths
                )
            ):
                return False
            pending.decision = reply.decision
            pending.answered.set()
            return True

    def confirm(self) -> bool:
        with self._lock:
            if self.status != "succeeded" or self.confirmation is None or self.result is None:
                return False
            self.confirmation()
            self.confirmation = None
            self.result["published"] = True
            return True


class JobManager:
    """A single-worker executor with a thread-safe, bounded job history."""

    def __init__(self, *, max_workers: int = 1, history: int = 100) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max_workers, thread_name_prefix="paperflow-job"
        )
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []
        self._history = max(1, history)
        self._lock = threading.RLock()
        self._shutdown = False
        self._paused = False
        self._active_writes = 0

    def submit(
        self, kind: str, runner: JobRunner, *, exclusive_key: str | None = None
    ) -> dict[str, object]:
        with self._lock:
            if self._shutdown:
                raise RuntimeError("The job manager is shutting down.")
            if exclusive_key is not None:
                for existing in self._jobs.values():
                    if existing.exclusive_key == exclusive_key and existing.snapshot()[
                        "status"
                    ] in {"queued", "running"}:
                        raise JobConflict(existing.job_id)
            job = Job(job_id=uuid.uuid4().hex, kind=kind, exclusive_key=exclusive_key)
            self._jobs[job.job_id] = job
            self._order.append(job.job_id)
            self._trim()
            snapshot = job.snapshot()
            self._executor.submit(self._run, job, runner)
        return snapshot

    def get(self, job_id: str) -> dict[str, object] | None:
        with self._lock:
            job = self._jobs.get(job_id)
        return job.snapshot() if job is not None else None

    def find(self, job_id: str, kind: str) -> Job | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job if job is not None and job.kind == kind else None

    def latest(
        self, kind: str | None = None, *, exclusive_key: str | None = None
    ) -> dict[str, object] | None:
        with self._lock:
            for job_id in reversed(self._order):
                job = self._jobs[job_id]
                if exclusive_key is not None and job.exclusive_key != exclusive_key:
                    continue
                if kind is None or job.kind == kind:
                    return job.snapshot()
        return None

    def try_begin_write(self, *, allow_paused: bool = False) -> bool:
        """Keep in-flight writes visible while the desktop drains a workspace."""
        with self._lock:
            if self._paused and not allow_paused:
                return False
            self._active_writes += 1
            return True

    def end_write(self) -> None:
        with self._lock:
            self._active_writes -= 1

    def pause(self) -> int:
        """Block new writes while leaving pending work and history readable."""
        with self._lock:
            self._paused = True
            return self._active_writes + sum(
                job.snapshot()["status"] in {"queued", "running"} for job in self._jobs.values()
            )

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def shutdown(self) -> None:
        with self._lock:
            self._shutdown = True
            for job in self._jobs.values():
                if job.kind == "protocol_expand":
                    job.cancel()
        self._executor.shutdown(wait=True, cancel_futures=True)

    def _trim(self) -> None:
        while len(self._order) > self._history:
            oldest = self._order[0]
            job = self._jobs.get(oldest)
            if job is not None and job.status in {"queued", "running"}:
                break
            self._order.pop(0)
            self._jobs.pop(oldest, None)

    def _run(self, job: Job, runner: JobRunner) -> None:
        job.start()
        try:
            result = runner(job)
        except PaperFlowError as exc:
            body, _status = payload_for_exception(exc)
            job.fail(body)
        except Exception as exc:  # pragma: no cover - unexpected wiring failure
            logger.exception("Unhandled job failure", exc_info=exc)
            body, _status = payload_for_exception(exc)
            job.fail(body)
        else:
            job.succeed(result)


__all__ = ["Job", "JobManager", "JobRunner", "JobStatus"]
