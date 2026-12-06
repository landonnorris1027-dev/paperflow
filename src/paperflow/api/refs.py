"""HTTP adapters for the workspace's imported literature."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.audit_async import AuditManager, invalidate_audit_for_evidence
from paperflow.core.events import WorkspaceEventBus
from paperflow.engines.refs import (
    import_library,
    list_references,
    read_ref_page,
    read_ref_page_image,
    render_ref_page,
)

SourcePath = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: Literal["bbt", "dir"]
    library_path: SourcePath | None = None
    bib_path: SourcePath | None = None
    pdf_dir: SourcePath | None = None


def refs_router(
    binding: WorkspaceBinding,
    *,
    event_bus: WorkspaceEventBus | None = None,
    audit_manager: AuditManager | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/refs", tags=["references"])
    root = binding.workspace

    @router.get("")
    def references(cite_key: str = "") -> dict[str, object]:
        needle = cite_key.strip().casefold()
        return {
            "ok": True,
            "references": [
                asdict(ref) for ref in list_references(root) if needle in ref.cite_key.casefold()
            ],
        }

    @router.post("/import")
    def import_references(request: Request, body: ImportRequest) -> dict[str, object]:
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/json":
            raise ApiError(
                "ERR_IMPORT_CONTENT_TYPE",
                "Use application/json for literature import.",
                status_code=415,
            )
        report = import_library(
            root,
            source=body.source,
            library_path=body.library_path,
            bib_path=body.bib_path,
            pdf_dir=body.pdf_dir,
        )
        evicted = invalidate_audit_for_evidence(root)
        if event_bus is not None and evicted > 0:
            with event_bus.barrier():
                event_bus.publish_invalidated(["/api/audit/annotations"])
        if audit_manager is not None and (report.imported > 0 or report.updated > 0 or evicted > 0):
            audit_manager.schedule_debounced()
        return {"ok": True, "report": asdict(report)}

    @router.get("/{cite_key:path}/pages/{page}")
    def page_text(cite_key: str, page: int) -> dict[str, object]:
        content = read_ref_page(root, cite_key, page)
        payload = asdict(content)
        payload.pop("image_path")
        return {"ok": True, **payload, "image_cached": content.image_path is not None}

    @router.post("/{cite_key:path}/pages/{page}/render")
    def render_page(cite_key: str, page: int) -> dict[str, object]:
        render_ref_page(root, cite_key, page)
        return {"ok": True, "cite_key": cite_key, "page_num": page}

    @router.get(
        "/{cite_key:path}/pages/{page}/image",
        response_class=Response,
        responses={200: {"content": {"image/png": {}}}},
    )
    def page_image(cite_key: str, page: int) -> Response:
        return Response(read_ref_page_image(root, cite_key, page), media_type="image/png")

    return router
