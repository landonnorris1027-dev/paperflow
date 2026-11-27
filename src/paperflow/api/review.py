"""Word review routes with workspace-bound paths and explicit decisions."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.core.models import WordProposalStatus
from paperflow.engines.word_bridge import (
    DEFAULT_BASELINE_DIRECTORY,
    export_word_docx,
    resolve_relative_docx,
)
from paperflow.engines.word_review import (
    approve_word_proposal,
    get_word_proposal,
    import_word_proposals,
    list_word_proposals,
    reject_word_proposal,
)

DocxPath = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExportRequest(DecisionRequest):
    docx_path: DocxPath | None = None


class ImportRequest(DecisionRequest):
    docx_path: DocxPath
    exported_docx_path: DocxPath | None = None


class ApprovalRequest(DecisionRequest):
    replacement: str | None = None
    acknowledge: StrictBool = False
    refresh_baseline: StrictBool = False


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError("ERR_WORD_CONTENT_TYPE", "Use application/json.", status_code=415)


def review_router(binding: WorkspaceBinding) -> APIRouter:
    router = APIRouter(prefix="/api/word", tags=["word"])
    root = binding.workspace

    @router.post("/export", dependencies=[Depends(_require_json)])
    def export(body: ExportRequest) -> dict[str, object]:
        output = resolve_relative_docx(root, body.docx_path) if body.docx_path else None
        result = export_word_docx(root, output=output)
        return {
            **result.to_dict(),
            "docx_path": result.docx_path.relative_to(root).as_posix(),
            "baseline_path": result.baseline_path.relative_to(root).as_posix(),
        }

    @router.post("/import", dependencies=[Depends(_require_json)])
    def import_review(body: ImportRequest) -> dict[str, object]:
        source = resolve_relative_docx(root, body.docx_path)
        baseline = None
        if body.exported_docx_path is not None:
            exported = resolve_relative_docx(root, body.exported_docx_path)
            baseline = DEFAULT_BASELINE_DIRECTORY / (exported.stem + ".json")
        result = import_word_proposals(root, source, baseline=baseline)
        return {
            **result.to_dict(),
            "docx_path": result.docx_path.relative_to(root).as_posix(),
            "baseline_path": result.baseline_path.relative_to(root).as_posix(),
        }

    @router.get("/proposals")
    def proposals(status: WordProposalStatus | None = None) -> dict[str, object]:
        return {
            "ok": True,
            "proposals": [
                item.model_dump(mode="json") for item in list_word_proposals(root, status=status)
            ],
        }

    @router.get("/proposals/{id}")
    def proposal(id: UUID) -> dict[str, object]:
        return {"ok": True, "proposal": get_word_proposal(root, str(id)).model_dump(mode="json")}

    @router.post("/proposals/{id}/approve", dependencies=[Depends(_require_json)])
    def approve(id: UUID, body: ApprovalRequest) -> dict[str, object]:
        return approve_word_proposal(
            root, str(id), replacement=body.replacement, acknowledge=body.acknowledge,
            refresh_baseline=body.refresh_baseline,
        ).to_dict()

    @router.post("/proposals/{id}/reject", dependencies=[Depends(_require_json)])
    def reject(id: UUID, body: DecisionRequest) -> dict[str, object]:
        return {
            "ok": True,
            "proposal": reject_word_proposal(root, str(id)).model_dump(mode="json"),
        }

    return router
