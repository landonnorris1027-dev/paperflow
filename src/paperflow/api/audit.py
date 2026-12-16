"""Thin M3 asynchronous audit HTTP routes."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.audit_async import (
    AuditManager,
    compute_metric_coverage,
    get_audit_annotation,
    list_audit_annotations,
)
from paperflow.core.events import WorkspaceEventBus


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AuditRunBody(_StrictBody):
    file_path: str | None = None
    section_id: str | None = None
    mode: Literal["fact_check", "reviewer_attack"] = "fact_check"


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json for audit run requests.",
            status_code=415,
        )


def audit_router(
    binding: WorkspaceBinding,
    event_bus: WorkspaceEventBus,
    audit_manager: AuditManager,
) -> APIRouter:
    router = APIRouter(prefix="/api/audit", tags=["audit"])
    root = binding.workspace

    @router.get("/annotations")
    def list_annotations(
        file_path: str | None = None,
        section_id: str | None = None,
    ) -> dict[str, object]:
        def _build() -> tuple[dict[str, object], bool]:
            items, counts, stale_evicted = list_audit_annotations(
                root, file_path=file_path, section_id=section_id
            )
            coverage = compute_metric_coverage(
                root, items, file_path=file_path, section_id=section_id
            )
            return (
                {
                    "ok": True,
                    "annotations": [item.model_dump(mode="json") for item in items],
                    "counts": counts.model_dump(mode="json"),
                    "metric_coverage": coverage.model_dump(mode="json"),
                },
                stale_evicted,
            )

        (snapshot, stale_evicted), cursor = event_bus.snapshot_with_cursor(_build)
        snapshot["event_cursor"] = cursor.model_dump(mode="json")
        if stale_evicted:
            audit_manager.schedule_debounced(file_path=file_path, section_id=section_id)
        return snapshot

    @router.get("/annotations/{annotation_id}")
    def get_annotation(annotation_id: str) -> dict[str, object]:
        with event_bus.barrier():
            item = get_audit_annotation(
                root, annotation_id, on_stale=audit_manager.schedule_debounced
            )
        return {"ok": True, "annotation": item.model_dump(mode="json")}

    @router.post("/run", status_code=202, dependencies=[Depends(_require_json)])
    def run_audit(body: AuditRunBody) -> dict[str, object]:
        task = audit_manager.start_manual_run(
            file_path=body.file_path,
            section_id=body.section_id,
            mode=body.mode,
        )
        return {"ok": True, "task": task.model_dump(mode="json")}

    return router


__all__ = ["audit_router"]
