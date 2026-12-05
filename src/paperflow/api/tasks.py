"""Thin persistent AgentTask HTTP routes (M2 minimal set)."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from paperflow.agents.tasks import TaskManager
from paperflow.api.errors import ApiError
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentPermissionChoice,
    AgentRunnerKind,
    AgentSkill,
    AgentTaskScope,
)

_TASK_ABORT_PATH = re.compile(r"/api/tasks/[0-9a-fA-F-]+/abort\Z")
_TASK_PERMISSION_PATH = re.compile(r"/api/tasks/[0-9a-fA-F-]+/permission\Z")


def is_v2_task_abort(request: Request) -> bool:
    return request.method == "POST" and _TASK_ABORT_PATH.fullmatch(request.url.path) is not None


def is_v2_task_permission(request: Request) -> bool:
    return (
        request.method == "POST"
        and _TASK_PERMISSION_PATH.fullmatch(request.url.path) is not None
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
    ) -> dict[str, object]:
        def _build() -> dict[str, object]:
            tasks, total = task_manager.list_tasks(offset=offset, limit=limit)
            return {
                "ok": True,
                "tasks": [t.model_dump(mode="json") for t in tasks],
                "total": total,
            }

        snapshot, cursor = event_bus.snapshot_with_cursor(_build)
        snapshot["event_cursor"] = cursor.model_dump(mode="json")
        return snapshot

    @router.post("", status_code=202, dependencies=[Depends(_require_json)])
    def create_task(body: CreateTaskBody) -> dict[str, object]:
        task = task_manager.create_task(
            skill=body.skill,
            instruction=body.instruction,
            scope=body.scope,
            runner=body.runner,
            model=body.model,
            ref_keys=body.ref_keys,
            metric_table_ids=body.metric_table_ids,
        )
        return {"ok": True, "task": task.model_dump(mode="json")}

    @router.get("/{task_id}")
    def get_task(task_id: str) -> dict[str, object]:
        task = task_manager.get_task(task_id)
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
