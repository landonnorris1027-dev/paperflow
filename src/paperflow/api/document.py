"""Thin Document-First HTTP adapters (M2)."""

# ruff: noqa: RUF001

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from paperflow.annotations import reanchor_review_annotations
from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.audit_async import AuditManager, annotation_bookkeeping, reanchor_audit_annotations
from paperflow.core.events import WorkspaceEventBus
from paperflow.drafting import (
    get_document_outline,
    get_document_section,
    list_document_history,
    load_document,
    migrate_v1_to_v2,
    save_document,
    workspace_publish_lock,
)
from paperflow.worktree import list_pending_diff_count


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DocumentSaveBody(_StrictBody):
    content: StrictStr
    file_path: str | None = None
    expected_doc_sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class DocumentMigrateBody(_StrictBody):
    confirm: str = ""
    target_layout: Literal["single_file", "by_section"] = "single_file"


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json for document write requests.",
            status_code=415,
        )


def document_router(
    binding: WorkspaceBinding,
    event_bus: WorkspaceEventBus,
    *,
    on_document_mutated: object | None = None,
    audit_manager: AuditManager | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/document", tags=["document"])
    root = binding.workspace

    @router.get("")
    def get_document(file_path: str | None = None) -> dict[str, object]:
        def _build() -> dict[str, object]:
            state = load_document(root)
            resolved_file_path = state.file_path
            resolved_content = state.content
            if file_path is not None:
                from paperflow.drafting import DocumentError, validate_manuscript_rel_path

                target_rel = validate_manuscript_rel_path(root, file_path)
                if target_rel not in state.file_contents:
                    raise DocumentError(
                        "ERR_DOC_NOT_FOUND",
                        f"目标章节文件不存在：{target_rel}",
                        "请刷新文稿列表后重试。",
                    )
                resolved_file_path = target_rel
                resolved_content = state.file_contents[target_rel]
            return {
                "ok": True,
                "source_mode": state.source_mode.value,
                "read_only": state.read_only or resolved_file_path is None,
                "migration_available": state.migration_available,
                "file_path": resolved_file_path,
                "files": state.files,
                "content": resolved_content,
                "doc_sha256": state.doc_sha256,
                "head_commit": state.head_commit,
                "pending_diff_count": list_pending_diff_count(root),
                "sections": [sec.model_dump(mode="json") for sec in state.sections],
            }

        snapshot, cursor = event_bus.snapshot_with_cursor(_build)
        snapshot["event_cursor"] = cursor.model_dump(mode="json")
        return snapshot

    @router.put("", dependencies=[Depends(_require_json)])
    def put_document(body: DocumentSaveBody, request: Request) -> dict[str, object]:
        expected_workspace = request.headers.get("X-PaperFlow-Workspace")
        if expected_workspace is not None and expected_workspace != event_bus.workspace_id:
            raise ApiError("ERR_WORKSPACE_SWITCH_PENDING", "工作区已切换。", status_code=409)
        result = save_document(
            root,
            content=body.content,
            expected_doc_sha256=body.expected_doc_sha256,
            file_path=body.file_path,
        )
        with annotation_bookkeeping(), workspace_publish_lock(root):
            doc_after = load_document(root)
            for rel, content in doc_after.file_contents.items():
                reanchor_review_annotations(root, rel, content, doc_after.doc_sha256)
                reanchor_audit_annotations(
                    root, rel, content, doc_after.doc_sha256, doc_after.sections
                )

        with event_bus.barrier():
            event_bus.publish_invalidated(
                [
                    "/api/document",
                    "/api/document/outline",
                    "/api/annotations",
                    "/api/audit/annotations",
                ]
            )
            cursor = event_bus.current_cursor()
        if audit_manager is not None:
            with annotation_bookkeeping():
                audit_manager.schedule_debounced(file_path=result.file_path)
        return {
            "ok": True,
            "file_path": result.file_path,
            "doc_sha256": result.doc_sha256,
            "updated_at": result.updated_at,
            "event_cursor": cursor.model_dump(mode="json"),
        }

    @router.post("/migrate", status_code=201, dependencies=[Depends(_require_json)])
    def migrate_document(body: DocumentMigrateBody) -> dict[str, object]:
        with event_bus.barrier():
            result = migrate_v1_to_v2(
                root,
                confirm=body.confirm,
                target_layout=body.target_layout,
            )
            if callable(on_document_mutated):
                on_document_mutated()
            event_bus.publish_invalidated(
                [
                    "/api/document",
                    "/api/document/outline",
                    "/api/document/history",
                    "/api/audit/annotations",
                ]
            )
            cursor = event_bus.current_cursor()
        if audit_manager is not None:
            with annotation_bookkeeping():
                audit_manager.schedule_debounced()
        return {
            "ok": True,
            "source_mode": result.source_mode.value,
            "files": result.files,
            "doc_sha256": result.doc_sha256,
            "event_cursor": cursor.model_dump(mode="json"),
        }

    @router.get("/outline")
    def outline() -> dict[str, object]:
        sections = get_document_outline(root)
        return {
            "ok": True,
            "sections": [sec.model_dump(mode="json") for sec in sections],
        }

    @router.get("/sections/{section_id}")
    def section(section_id: str) -> dict[str, object]:
        sec, content, word_count = get_document_section(root, section_id)
        return {
            "ok": True,
            "section": sec.model_dump(mode="json"),
            "content": content,
            "word_count": word_count,
        }

    @router.get("/history")
    def history() -> dict[str, object]:
        commits = list_document_history(root)
        return {
            "ok": True,
            "commits": [
                {
                    "commit_sha": c.commit_sha,
                    "subject": c.subject,
                    "can_undo": c.can_undo,
                }
                for c in commits
            ],
        }

    return router


__all__ = ["document_router"]
