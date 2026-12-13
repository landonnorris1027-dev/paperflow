"""Thin M3 selection review annotation and batch dispatch HTTP routes."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from starlette.responses import Response

from paperflow.agents.tasks import TaskManager
from paperflow.annotations import (
    AnnotationError,
    bind_annotations_to_task_tx,
    build_annotations_dispatch_instruction,
    create_review_annotation,
    delete_review_annotation,
    list_review_annotations,
    select_open_annotations_for_dispatch,
    update_review_annotation,
)
from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    AgentRunnerKind,
    AgentSkill,
    AgentTaskScope,
    DispatchPreview,
    ReviewAnnotationColor,
    ReviewAnnotationStatus,
)


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateAnnotationBody(_StrictBody):
    file_path: StrictStr
    doc_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    color: ReviewAnnotationColor
    char_start: StrictInt
    char_end: StrictInt
    comment: StrictStr

class UpdateAnnotationBody(_StrictBody):
    comment: StrictStr | None = None
    color: ReviewAnnotationColor | None = None
    status: ReviewAnnotationStatus | None = None


class DispatchAnnotationsBody(DispatchPreview):
    color: ReviewAnnotationColor | None = None
    annotation_ids: list[str] = Field(default_factory=list)
    runner: AgentRunnerKind | None = None
    model: str | None = None


class _ReviewAnnotationRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def validate_annotation_request(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                if request.method in {"POST", "PATCH"}:
                    raise AnnotationError(
                        "ERR_ANNOTATION_INVALID", "请核对批注字段与选区范围。"
                    ) from exc
                raise

        return validate_annotation_request


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json for annotation write requests.",
            status_code=415,
        )


def annotations_router(
    binding: WorkspaceBinding,
    event_bus: WorkspaceEventBus,
    task_manager: TaskManager,
) -> APIRouter:
    router = APIRouter(
        prefix="/api/annotations", tags=["annotations"], route_class=_ReviewAnnotationRoute
    )
    root = binding.workspace

    @router.get("")
    def get_annotations(
        file_path: str | None = None,
        color: ReviewAnnotationColor | None = None,
        status: ReviewAnnotationStatus | None = None,
    ) -> dict[str, object]:
        def _build() -> dict[str, object]:
            items = list_review_annotations(
                root, file_path=file_path, color=color, status=status
            )
            return {
                "ok": True,
                "annotations": [item.model_dump(mode="json") for item in items],
            }

        snapshot, cursor = event_bus.snapshot_with_cursor(_build)
        snapshot["event_cursor"] = cursor.model_dump(mode="json")
        return snapshot

    @router.post("", dependencies=[Depends(_require_json)])
    def create_annotation(body: CreateAnnotationBody) -> dict[str, object]:
        with event_bus.barrier():
            item = create_review_annotation(
                root,
                file_path=body.file_path,
                doc_sha256=body.doc_sha256,
                color=body.color,
                char_start=body.char_start,
                char_end=body.char_end,
                comment=body.comment,
            )
            event_bus.publish_invalidated(["/api/annotations"])
        return {"ok": True, "annotation": item.model_dump(mode="json")}

    @router.patch("/{annotation_id}", dependencies=[Depends(_require_json)])
    def patch_annotation(annotation_id: str, body: UpdateAnnotationBody) -> dict[str, object]:
        with event_bus.barrier():
            item = update_review_annotation(
                root,
                annotation_id,
                comment=body.comment,
                color=body.color,
                status=body.status,
            )
            event_bus.publish_invalidated(["/api/annotations"])
        return {"ok": True, "annotation": item.model_dump(mode="json")}

    @router.delete("/{annotation_id}")
    def remove_annotation(annotation_id: str) -> dict[str, object]:
        with event_bus.barrier():
            deleted_id = delete_review_annotation(root, annotation_id)
            event_bus.publish_invalidated(["/api/annotations"])
        return {"ok": True, "deleted_id": deleted_id}

    @router.post("/dispatch", status_code=202, dependencies=[Depends(_require_json)])
    def dispatch(body: DispatchAnnotationsBody) -> dict[str, object]:
        items = select_open_annotations_for_dispatch(
            root,
            color=body.color,
            annotation_ids=body.annotation_ids or None,
        )
        ids = [item.annotation_id for item in items]
        files = sorted({item.file_path for item in items})
        scope = AgentTaskScope(
            file_path=files[0] if len(files) == 1 else None,
            annotation_ids=ids,
        )
        instruction = build_annotations_dispatch_instruction(items)
        task = task_manager.dispatch(
            body,
            skill=AgentSkill.CUSTOM,
            instruction=instruction,
            scope=scope,
            runner=body.runner,
            model=body.model,
            expected_doc_sha256=items[0].doc_sha256,
            on_persisted_tx=lambda conn, created_task: bind_annotations_to_task_tx(
                conn, ids, created_task.task_id
            ),
        )
        if isinstance(task, dict):
            return task
        return {"ok": True, "task": task.model_dump(mode="json")}

    return router


__all__ = ["annotations_router"]
