"""Thin persistent AgentTask HTTP & SSE routes (M2-M4)."""

# ruff: noqa: RUF001

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from paperflow.agents.tasks import TaskError, TaskManager
from paperflow.api.errors import ApiError
from paperflow.core.events import KEEPALIVE_INTERVAL_SECONDS, WorkspaceEventBus
from paperflow.core.models import (
    AgentPermissionChoice,
    AgentRunnerKind,
    AgentSkill,
    AgentTaskScope,
    AgentTaskStatus,
    TaskRetryRequest,
)

_TASK_ABORT_PATH = re.compile(r"/api/tasks/[0-9a-fA-F-]+/abort\Z")
_TASK_PERMISSION_PATH = re.compile(r"/api/tasks/[0-9a-fA-F-]+/permission\Z")


def is_v2_task_abort(request: Request) -> bool:
    return request.method == "POST" and _TASK_ABORT_PATH.fullmatch(request.url.path) is not None


def is_v2_task_permission(request: Request) -> bool:
    return (
        request.method == "POST" and _TASK_PERMISSION_PATH.fullmatch(request.url.path) is not None
    )


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateTaskBody(_StrictBody):
    skill: AgentSkill
    instruction: str = ""
    scope: AgentTaskScope = Field(default_factory=AgentTaskScope)
    runner: AgentRunnerKind | None = None
    model: str | None = None
    ref_keys: list[str] = Field(default_factory=list)
    metric_table_ids: list[str] = Field(default_factory=list)
    preview_sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")


class TaskPermissionBody(_StrictBody):
    request_id: str = Field(min_length=1)
    decision: AgentPermissionChoice


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json for task creation requests.",
            status_code=415,
        )


def _require_json_if_body(request: Request) -> None:
    content_length = request.headers.get("content-length")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_length and content_length != "0" and content_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json when sending a request body.",
            status_code=415,
        )
    if content_type and content_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json when specifying Content-Type.",
            status_code=415,
        )


def tasks_router(
    event_bus: WorkspaceEventBus,
    task_manager: TaskManager,
) -> APIRouter:
    router = APIRouter(prefix="/api/tasks", tags=["tasks"])

    @router.get("")
    def list_tasks(
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=200),
        runner: AgentRunnerKind | None = None,
        status: AgentTaskStatus | None = None,
        q: str | None = None,
        before_created_at: str | None = None,
        before_task_id: str | None = None,
    ) -> dict[str, object]:
        def _build() -> dict[str, object]:
            page = task_manager.list_tasks_page(
                offset=offset,
                limit=limit,
                runner=runner,
                status=status,
                q=q,
                before_created_at=before_created_at,
                before_task_id=before_task_id,
            )
            return {
                "ok": True,
                "tasks": [t.model_dump(mode="json") for t in page["tasks"]],
                "total": page["total"],
                "has_more": page["has_more"],
                "next_cursor": page["next_cursor"],
                "instance_id": task_manager.instance_id,
                "active_instances": task_manager.instance_status_summary(),
            }

        snapshot, cursor = event_bus.snapshot_with_cursor(_build)
        snapshot["event_cursor"] = cursor.model_dump(mode="json")
        return snapshot

    @router.post("/preview", dependencies=[Depends(_require_json)])
    def preview(body: CreateTaskBody) -> dict[str, object]:
        return {
            "ok": True,
            **task_manager.preview(
                skill=body.skill,
                instruction=body.instruction,
                runner=body.runner,
                model=body.model,
                scope=body.scope,
                ref_keys=body.ref_keys,
                metric_table_ids=body.metric_table_ids,
            ),
        }

    @router.post("", status_code=202, dependencies=[Depends(_require_json)])
    def create_task(request: Request, body: CreateTaskBody) -> dict[str, object]:
        browser_req = "sec-fetch-mode" in request.headers
        if browser_req and not body.preview_sha256:
            raise ApiError("ERR_TASK_PREVIEW_CHANGED", "请先确认外发预览。", status_code=409)
        task = task_manager.create_task(
            skill=body.skill,
            instruction=body.instruction,
            scope=body.scope,
            runner=body.runner,
            model=body.model,
            ref_keys=body.ref_keys,
            metric_table_ids=body.metric_table_ids,
            preview_sha256=body.preview_sha256,
            browser_request=browser_req,
        )
        return {"ok": True, "task": task.model_dump(mode="json")}

    @router.get("/{task_id}")
    def get_task(task_id: str) -> dict[str, object]:
        detail = task_manager.get_task_detail(task_id)
        return {"ok": True, **detail}

    @router.get("/{task_id}/events")
    async def stream_task_events(
        request: Request,
        task_id: str,
    ) -> StreamingResponse:
        try:
            task_manager.get_task(task_id)
        except TaskError as exc:
            if exc.code == "ERR_TASK_NOT_FOUND":
                raise ApiError(
                    "ERR_SSE_TASK_NOT_FOUND",
                    f"未找到任务事件流：{task_id}",
                    "请刷新任务列表后重试。",
                    status_code=404,
                ) from None
            raise

        loop = asyncio.get_running_loop()
        last_event_id = request.headers.get("last-event-id")
        subscriber = event_bus.subscribe(
            loop,
            last_event_id=last_event_id,
            task_id=task_id,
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

    @router.post(
        "/{task_id}/retry",
        status_code=202,
        dependencies=[Depends(_require_json_if_body)],
    )
    def retry_task(
        request: Request,
        task_id: str,
        body: TaskRetryRequest | None = None,
    ) -> dict[str, object]:
        req = body if body is not None else TaskRetryRequest()
        browser_req = "sec-fetch-mode" in request.headers
        if browser_req and not req.preview_sha256:
            raise ApiError("ERR_TASK_PREVIEW_CHANGED", "请重新确认外发预览。", status_code=409)
        task = task_manager.retry_task(
            task_id,
            runner=req.runner,
            model=req.model,
            model_provided=("model" in req.model_fields_set),
            effort=req.effort,
            effort_provided="effort" in req.model_fields_set,
            instruction=req.instruction,
            file_path=req.file_path,
            selection=req.selection,
            preview_sha256=req.preview_sha256,
            browser_request=browser_req,
        )
        return {"ok": True, "task": task.model_dump(mode="json")}

    @router.post("/{task_id}/abort", dependencies=[Depends(_require_json_if_body)])
    def abort_task(task_id: str) -> dict[str, object]:
        task = task_manager.abort_task(task_id)
        return {"ok": True, "task": task.model_dump(mode="json")}

    @router.post("/{task_id}/permission", dependencies=[Depends(_require_json)])
    def permission_reply(task_id: str, body: TaskPermissionBody) -> dict[str, object]:
        task = task_manager.reply_permission(
            task_id, request_id=body.request_id, decision=body.decision
        )
        return {"ok": True, "task": task.model_dump(mode="json")}

    return router


__all__ = ["is_v2_task_abort", "is_v2_task_permission", "tasks_router"]
