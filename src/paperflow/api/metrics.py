"""Thin HTTP adapters for M4 experiment metrics tables."""

# ruff: noqa: RUF001

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from starlette.responses import Response

from paperflow.agents.tasks import TaskManager
from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.audit_async import AuditManager, invalidate_audit_for_evidence
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import (
    MetricsImportResponse,
    MetricsPatchRequest,
    MetricsSyncDiffRequest,
    MetricsTablesListResponse,
)
from paperflow.metrics import (
    MAX_METRICS_FILE_BYTES,
    MetricsError,
    get_metrics_table,
    import_metrics_file,
    list_metrics_tables,
    patch_metrics_table,
    trigger_metrics_sync_diff,
)


class _MetricsRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()

        async def validate_metrics_request(request: Request) -> Response:
            try:
                return await handler(request)
            except RequestValidationError as exc:
                if request.method == "PATCH":
                    for err in exc.errors():
                        loc = err.get("loc", ())
                        if "updates" in loc and (
                            "value" in loc or "unit" in loc or "stat_method" in loc
                        ):
                            raise MetricsError(
                                "ERR_METRICS_CELL_INVALID",
                                "实验表单元格数值或列元数据格式非法。",
                                "数值必须为有限实数，单位与统计口径必须为字符串。",
                            ) from exc
                raise

        return validate_metrics_request


def _require_multipart(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "multipart/form-data":
        raise ApiError(
            "ERR_METRICS_CONTENT_TYPE",
            "Use multipart/form-data to import a metrics table.",
            "Send the file using multipart/form-data with field name 'file'.",
            status_code=415,
        )


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json for metrics write requests.",
            status_code=415,
        )


def metrics_router(
    binding: WorkspaceBinding,
    event_bus: WorkspaceEventBus,
    task_manager: TaskManager,
    audit_manager: AuditManager | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/metrics", tags=["metrics"], route_class=_MetricsRoute)
    root = binding.workspace

    @router.get("/tables")
    def list_tables() -> dict[str, object]:
        def _build() -> tuple[list[Any], str | None]:
            return list_metrics_tables(root)

        (tables, manifest_sha), cursor = event_bus.snapshot_with_cursor(_build)
        return MetricsTablesListResponse(
            tables=tables,
            manifest_sha256=manifest_sha,
            event_cursor=cursor,
        ).model_dump(mode="json")

    @router.get("/tables/{table_id}")
    def get_table(table_id: str) -> dict[str, object]:
        res = get_metrics_table(root, table_id)
        return MetricsImportResponse(
            table=res.table,
            manifest_sha256=res.manifest_sha256,
            projection_pending=res.projection_pending,
            affected_references=res.affected_references,
            readiness=res.readiness,
        ).model_dump(mode="json")

    @router.post("/import", dependencies=[Depends(_require_multipart)])
    async def import_table(
        file: Annotated[UploadFile | None, File()] = None,
        table_id: Annotated[str | None, Form()] = None,
        primary_key_column: Annotated[str | None, Form()] = None,
        expected_manifest_sha256: Annotated[str | None, Form()] = None,
        column_metadata: Annotated[str | None, Form()] = None,
    ) -> dict[str, object]:
        if file is None or not (file.filename or "").strip():
            raise MetricsError(
                "ERR_METRICS_PARSE_FAILED",
                "缺少上传的实验数据表文件（file 字段）。",
            )
        raw_bytes = await file.read(MAX_METRICS_FILE_BYTES + 1)
        if len(raw_bytes) > MAX_METRICS_FILE_BYTES:
            raise MetricsError(
                "ERR_METRICS_FILE_TOO_LARGE",
                f"导入文件超过 20MB 上限（>{MAX_METRICS_FILE_BYTES} 字节）。",
                "请精简表格数据后重试。",
            )

        parsed_col_meta: dict[str, dict[str, str]] | None = None
        if column_metadata is not None and column_metadata.strip():
            try:
                loaded_meta = json.loads(column_metadata)
            except json.JSONDecodeError as exc:
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    f"column_metadata 不是有效的 JSON：{exc.msg}",
                ) from exc
            if not isinstance(loaded_meta, dict):
                raise MetricsError(
                    "ERR_METRICS_PARSE_FAILED",
                    "column_metadata 必须为 JSON 对象。",
                )
            parsed_col_meta = loaded_meta

        res = await asyncio.to_thread(
            import_metrics_file,
            root,
            filename=file.filename or "",
            content=raw_bytes,
            table_id=table_id,
            primary_key_column=primary_key_column,
            expected_manifest_sha256=expected_manifest_sha256,
            column_metadata=parsed_col_meta,
            event_bus=event_bus,
        )
        invalidate_audit_for_evidence(root, invalidate_metrics=True)
        if audit_manager is not None:
            audit_manager.schedule_debounced(delay_seconds=0.01)
        return MetricsImportResponse(
            table=res.table,
            manifest_sha256=res.manifest_sha256,
            projection_pending=res.projection_pending,
            affected_references=res.affected_references,
            readiness=res.readiness,
        ).model_dump(mode="json")

    @router.patch("/tables/{table_id}", dependencies=[Depends(_require_json)])
    def patch_table(table_id: str, body: MetricsPatchRequest) -> dict[str, object]:
        res = patch_metrics_table(
            root,
            table_id,
            expected_manifest_sha256=body.expected_manifest_sha256,
            updates=body.updates,
            event_bus=event_bus,
        )
        invalidate_audit_for_evidence(root, invalidate_metrics=True)
        if audit_manager is not None:
            audit_manager.schedule_debounced(delay_seconds=0.01)
        return MetricsImportResponse(
            table=res.table,
            manifest_sha256=res.manifest_sha256,
            projection_pending=res.projection_pending,
            affected_references=res.affected_references,
            readiness=res.readiness,
        ).model_dump(mode="json")

    @router.post("/sync-diff", status_code=202, dependencies=[Depends(_require_json)])
    def sync_diff(body: MetricsSyncDiffRequest) -> dict[str, object]:
        task = trigger_metrics_sync_diff(
            root,
            task_manager,
            body,
            table_id=body.table_id,
            runner=body.runner,
            model=body.model,
        )
        if isinstance(task, dict):
            return task
        return {"ok": True, "task": task.model_dump(mode="json")}

    return router


__all__ = ["metrics_router"]
