"""Thin M4 Paper Figure Library HTTP routes."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from starlette.datastructures import UploadFile

import paperflow.figures as figures_mod
from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import FigureReorderRequest, FigureUpdateRequest
from paperflow.figures import (
    FigureError,
    delete_figure,
    list_figure_records,
    read_figure_file,
    relink_figure,
    reorder_figures,
    update_figure,
    upload_figure,
    validate_figure_metadata_text,
)


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json for figure metadata updates.",
            status_code=415,
        )


def _require_multipart(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "multipart/form-data":
        raise ApiError(
            "ERR_FIGURE_CONTENT_TYPE",
            "Use multipart/form-data to upload a figure file.",
            status_code=415,
        )


def _optional_form_str(value: object) -> str | None:
    if isinstance(value, str):
        return value
    return None


def figures_router(
    binding: WorkspaceBinding,
    event_bus: WorkspaceEventBus,
) -> APIRouter:
    router = APIRouter(prefix="/api/figures", tags=["figures"])
    root = binding.workspace

    @router.get("")
    def get_figures() -> dict[str, object]:
        def _build() -> dict[str, object]:
            records = list_figure_records(root)
            return {
                "ok": True,
                "figures": [rec.model_dump(mode="json") for rec in records],
            }

        snapshot, cursor = event_bus.snapshot_with_cursor(_build)
        snapshot["event_cursor"] = cursor.model_dump(mode="json")
        return snapshot

    @router.post("", status_code=201, dependencies=[Depends(_require_multipart)])
    async def post_figure(request: Request) -> dict[str, object]:
        form = await request.form()
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise FigureError(
                "ERR_FIGURE_INVALID",
                "缺少上传图片文件字段 'file'。",
                "请通过 multipart/form-data 的 file 字段上传 PNG、JPG、SVG 或 PDF 文件。",
            )
        caption = _optional_form_str(form.get("caption")) or ""
        ai_summary = _optional_form_str(form.get("ai_summary")) or ""
        fig_key = _optional_form_str(form.get("fig_key"))
        slug = _optional_form_str(form.get("slug"))
        max_bytes = figures_mod.MAX_FIGURE_BYTES
        try:
            validate_figure_metadata_text(caption=caption, ai_summary=ai_summary)
            data = await upload.read(max_bytes + 1)
        finally:
            await upload.close()
        if len(data) > max_bytes:
            raise FigureError(
                "ERR_FIGURE_TOO_LARGE",
                f"图片文件超过大小限制 (最大 {max_bytes // (1024 * 1024)} MB).",
            )

        record = upload_figure(
            root,
            filename=upload.filename or "",
            data=data,
            caption=caption,
            ai_summary=ai_summary,
            fig_key=fig_key,
            slug=slug,
            event_bus=event_bus,
        )
        return {"ok": True, "figure": record.model_dump(mode="json")}

    @router.put("/reorder", dependencies=[Depends(_require_json)])
    def put_reorder(body: FigureReorderRequest) -> dict[str, object]:
        records = reorder_figures(root, list(body.fig_keys), event_bus=event_bus)
        return {
            "ok": True,
            "figures": [rec.model_dump(mode="json") for rec in records],
        }

    @router.post("/{key:path}/relink", dependencies=[Depends(_require_multipart)])
    async def post_relink_figure(key: str, request: Request) -> dict[str, object]:
        form = await request.form()
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise FigureError(
                "ERR_FIGURE_INVALID",
                "缺少重新关联的图片文件字段 'file'。",
                "请通过 multipart/form-data 的 file 字段上传 PNG、JPG、SVG 或 PDF 文件。",
            )
        max_bytes = figures_mod.MAX_FIGURE_BYTES
        try:
            data = await upload.read(max_bytes + 1)
        finally:
            await upload.close()
        if len(data) > max_bytes:
            raise FigureError(
                "ERR_FIGURE_TOO_LARGE",
                f"图片文件超过大小限制 (最大 {max_bytes // (1024 * 1024)} MB).",
            )
        record = relink_figure(
            root,
            key,
            filename=upload.filename or "",
            data=data,
            event_bus=event_bus,
        )
        return {"ok": True, "figure": record.model_dump(mode="json")}

    @router.get("/{key:path}/file")
    def get_figure_file(key: str) -> FileResponse:
        record, resolved_path = read_figure_file(root, key)
        headers: dict[str, str] = {}
        if record.mime_type in {"image/svg+xml", "application/pdf"}:
            headers["Content-Security-Policy"] = "sandbox"
        return FileResponse(resolved_path, media_type=record.mime_type, headers=headers)

    @router.patch("/{key:path}", dependencies=[Depends(_require_json)])
    def patch_figure(key: str, body: FigureUpdateRequest) -> dict[str, object]:
        record = update_figure(
            root,
            key,
            caption=body.caption,
            ai_summary=body.ai_summary,
            event_bus=event_bus,
        )
        return {"ok": True, "figure": record.model_dump(mode="json")}

    @router.delete("/{key:path}")
    def remove_figure(key: str) -> dict[str, object]:
        deleted_key, remaining = delete_figure(root, key, event_bus=event_bus)
        return {
            "ok": True,
            "deleted_key": deleted_key,
            "figures": [rec.model_dump(mode="json") for rec in remaining],
        }

    return router


__all__ = ["figures_router"]
