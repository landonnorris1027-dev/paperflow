"""Word review routes with workspace-bound paths and explicit decisions."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, StrictBool, StringConstraints

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.core.models import (
    AgentRunnerKind,
    AgentSkill,
    AgentTask,
    AgentTaskScope,
    DispatchPreview,
    WordProposalStatus,
)
from paperflow.drafting import workspace_publish_lock
from paperflow.engines.word_bridge import (
    DEFAULT_BASELINE_DIRECTORY,
    export_word_docx,
    resolve_relative_docx,
)
from paperflow.engines.word_review import (
    approve_word_proposal,
    comment_word_proposal,
    get_word_proposal,
    import_word_proposals,
    list_word_proposals,
    reject_word_proposal,
)
from paperflow.worktree import _recover_pending_publish

if TYPE_CHECKING:
    from paperflow.agents.tasks import TaskManager
    from paperflow.audit_async import AuditManager
    from paperflow.core.events import WorkspaceEventBus

DocxPath = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Sha256Hex = Annotated[
    str, StringConstraints(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
]


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ExportRequest(DecisionRequest):
    docx_path: DocxPath | None = None
    expected_doc_sha256: Sha256Hex | None = None
    force: StrictBool = False
    allow_missing_figures: StrictBool = False


class ImportRequest(DecisionRequest):
    docx_path: DocxPath
    exported_docx_path: DocxPath | None = None


class ApprovalRequest(DecisionRequest):
    replacement: str | None = None
    acknowledge: StrictBool = False
    refresh_baseline: StrictBool = False
    expected_doc_sha256: str | None = None
    target_block_id: str | None = None
    after_markdown: str | None = None


class CommentRequest(DispatchPreview):
    comment: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    action: Literal["save_only", "revise_now"] = "save_only"
    runner: AgentRunnerKind | None = None
    model: str | None = None


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError("ERR_WORD_CONTENT_TYPE", "Use application/json.", status_code=415)


def review_router(
    binding: WorkspaceBinding,
    event_bus: WorkspaceEventBus | None = None,
    task_manager: TaskManager | None = None,
    on_document_mutated: Callable[[], None] | None = None,
    audit_manager: AuditManager | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/word", tags=["word"])
    root = binding.workspace

    def _emit(*paths: str) -> None:
        if event_bus is not None:
            event_bus.publish("resource.invalidated", {"paths": list(paths)})

    @router.post("/export", dependencies=[Depends(_require_json)])
    def export(body: ExportRequest) -> dict[str, object]:
        output = resolve_relative_docx(root, body.docx_path) if body.docx_path else None
        result = export_word_docx(
            root,
            output=output,
            force=body.force,
            expected_doc_sha256=body.expected_doc_sha256,
            allow_missing_figures=body.allow_missing_figures,
        )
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
        _emit("/api/word/proposals")
        return {
            **result.to_dict(),
            "docx_path": result.docx_path.relative_to(root).as_posix(),
            "baseline_path": result.baseline_path.relative_to(root).as_posix(),
        }

    @router.get("/proposals")
    def proposals(status: WordProposalStatus | None = None) -> dict[str, object]:
        status_str = status.value if status is not None else None
        items = list_word_proposals(root, status=status_str)
        return {
            "ok": True,
            "proposals": [item.model_dump(mode="json") for item in items],
        }

    @router.get("/proposals/{id}")
    def proposal(id: UUID) -> dict[str, object]:
        return {"ok": True, "proposal": get_word_proposal(root, str(id)).model_dump(mode="json")}

    @router.post("/proposals/{id}/approve", dependencies=[Depends(_require_json)])
    def approve(id: UUID, body: ApprovalRequest) -> dict[str, object]:
        res = approve_word_proposal(
            root,
            str(id),
            replacement=body.replacement,
            acknowledge=body.acknowledge,
            refresh_baseline=body.refresh_baseline,
            expected_doc_sha256=body.expected_doc_sha256,
            target_block_id=body.target_block_id,
            after_markdown=body.after_markdown,
        )
        paths = ["/api/word/proposals"]
        if res.draft_changed:
            paths.extend(["/api/document", "/api/document/outline", "/api/document/history"])
            if on_document_mutated is not None:
                on_document_mutated()
            if audit_manager is not None:
                audit_manager.schedule_debounced()
        _emit(*paths)
        return res.to_dict()

    @router.post("/proposals/{id}/reject", dependencies=[Depends(_require_json)])
    def reject(id: UUID, body: DecisionRequest) -> dict[str, object]:
        del body
        rejected = reject_word_proposal(root, str(id))
        _emit("/api/word/proposals")
        return {
            "ok": True,
            "proposal": rejected.model_dump(mode="json"),
        }

    @router.post("/proposals/{id}/comment", dependencies=[Depends(_require_json)])
    def comment(id: UUID, body: CommentRequest) -> dict[str, Any]:
        if body.preview_only and body.action == "save_only":
            raise ApiError("ERR_REQUEST_INVALID", "本地保存无需预览。", status_code=422)
        task_payload: dict[str, Any] | None = None
        if body.action == "save_only":
            updated = comment_word_proposal(root, str(id), comment=body.comment)
        else:
            with workspace_publish_lock(root):
                _recover_pending_publish(root)
                existing = get_word_proposal(root, str(id))
                if existing.status is not WordProposalStatus.PENDING:
                    raise ApiError(
                        "ERR_WORD_PROPOSAL_NOT_PENDING", "Only pending proposals can be revised.",
                        status_code=409,
                    )
                if task_manager is None or not existing.file_path:
                    raise ApiError(
                        "ERR_WORD_PROPOSAL_UNMAPPED", "Locate the review proposal before dispatch.",
                        status_code=422,
                    )

                def save_comment(conn: sqlite3.Connection, task: AgentTask) -> None:
                    comment_word_proposal(
                        root, str(id), comment=body.comment, followup_task_id=task.task_id,
                        transaction=conn,
                    )

                created = task_manager.dispatch(
                    body,
                    skill=AgentSkill.DRAFT_SECTION,
                    scope=AgentTaskScope(
                        file_path=existing.file_path, section_id=existing.section_id,
                    ),
                    instruction=(
                        "Revise the manuscript based on the Word review and author instruction.\n"
                        f"Source passage: {existing.anchor_text}\n"
                        f"Word review: {existing.proposed_text}\n"
                        f"Author instruction: {body.comment}\n"
                        f"Original block:\n{existing.before_markdown or ''}"
                    ),
                    runner=body.runner,
                    model=body.model,
                    on_persisted_tx=save_comment,
                )
                if isinstance(created, dict):
                    return created
                task_payload = created.model_dump(mode="json")
                updated = get_word_proposal(root, str(id))
        _emit("/api/word/proposals")
        return {
            "ok": True,
            "proposal": updated.model_dump(mode="json"),
            "task": task_payload,
        }

    return router
