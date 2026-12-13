"""Thin Worktree Diff, Accept, Reject, Comment, and Undo HTTP routes (M2)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from paperflow.agents.tasks import TaskManager
from paperflow.annotations import (
    reanchor_review_annotations,
    release_bundled_annotations,
    resolve_annotations_after_accept,
)
from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.audit_async import AuditManager, annotation_bookkeeping, reanchor_audit_annotations
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import AgentRunnerKind, AgentSkill, AgentTaskScope, DispatchPreview
from paperflow.drafting import load_document
from paperflow.worktree import (
    accept_worktree_diff,
    add_hunk_comment,
    get_block_diff,
    list_worktree_tasks,
    persist_hunk_comment,
    read_worktree_base_file,
    reject_worktree_diff,
    undo_worktree_merge,
)


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorktreeAcceptBody(_StrictBody):
    scope: Literal["task", "hunk"]
    hunk_ids: list[str] = Field(default_factory=list)
    expected_base_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_head_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_doc_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    commit_message: str | None = None


class WorktreeRejectBody(_StrictBody):
    scope: Literal["task", "hunk"]
    hunk_ids: list[str] = Field(default_factory=list)
    reason: str = ""


class WorktreeCommentBody(DispatchPreview):
    hunk_id: str = Field(min_length=1)
    comment: StrictStr
    action: Literal["save_only", "revise_now"] = "save_only"
    runner: AgentRunnerKind | None = None
    model: str | None = None


class WorktreeUndoBody(_StrictBody):
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    expected_head_commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    expected_doc_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REQUEST_INVALID",
            "Use application/json for worktree write requests.",
            status_code=415,
        )


def worktrees_router(
    binding: WorkspaceBinding,
    event_bus: WorkspaceEventBus,
    task_manager: TaskManager,
    *,
    on_document_mutated: object | None = None,
    audit_manager: AuditManager | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/worktrees", tags=["worktrees"])
    root = binding.workspace

    @router.get("")
    def list_worktrees() -> dict[str, object]:
        def _build() -> dict[str, object]:
            tasks, pending_counts = list_worktree_tasks(root)
            return {
                "ok": True,
                "tasks": [t.model_dump(mode="json") for t in tasks],
                "pending_counts": pending_counts,
            }

        snapshot, cursor = event_bus.snapshot_with_cursor(_build)
        snapshot["event_cursor"] = cursor.model_dump(mode="json")
        return snapshot

    @router.get("/{task_id}/diff")
    def diff(task_id: str) -> dict[str, object]:
        def _build() -> dict[str, object]:
            cursor = event_bus.current_cursor()
            doc = get_block_diff(root, task_id, event_cursor=cursor)
            return doc.model_dump(mode="json")

        result, _ = event_bus.snapshot_with_cursor(_build)
        return result

    @router.post("/{task_id}/accept", dependencies=[Depends(_require_json)])
    def accept(task_id: str, body: WorktreeAcceptBody) -> dict[str, object]:
        with event_bus.barrier():
            return _accept(task_id, body)

    def _accept(task_id: str, body: WorktreeAcceptBody) -> dict[str, object]:
        pre_diff = get_block_diff(root, task_id, event_cursor=event_bus.current_cursor())
        pre_hunks_by_id = {h.hunk_id: h for h in pre_diff.hunks}

        result = accept_worktree_diff(
            root,
            task_id,
            scope=body.scope,
            hunk_ids=body.hunk_ids,
            expected_base_commit=body.expected_base_commit,
            expected_head_commit=body.expected_head_commit,
            expected_doc_sha256=body.expected_doc_sha256,
            commit_message=body.commit_message,
        )
        applied_hunks = [
            pre_hunks_by_id[hid] for hid in result.applied_hunk_ids if hid in pre_hunks_by_id
        ]
        with annotation_bookkeeping():
            post_doc = load_document(root)
            base_contents = {
                rel: read_worktree_base_file(root, pre_diff.base_commit, rel)
                for rel in {hunk.file_path for hunk in applied_hunks}
            }
            resolve_annotations_after_accept(
                root,
                task_id,
                applied_hunks=applied_hunks,
                base_contents=base_contents,
                post_accept_state=post_doc,
            )
            for rel, content in post_doc.file_contents.items():
                reanchor_audit_annotations(
                    root, rel, content, post_doc.doc_sha256, post_doc.sections
                )
        if callable(on_document_mutated):
            on_document_mutated()
        with event_bus.barrier():
            event_bus.publish_invalidated(
                [
                    "/api/document",
                    "/api/document/outline",
                    "/api/document/history",
                    "/api/worktrees",
                    f"/api/worktrees/{task_id}/diff",
                    "/api/annotations",
                    "/api/audit/annotations",
                ]
            )
        if audit_manager is not None:
            with annotation_bookkeeping():
                audit_manager.schedule_debounced()
        return {
            "ok": True,
            "task_id": result.task_id,
            "merged_commit": result.merged_commit,
            "pre_merge_commit": result.pre_merge_commit,
            "applied_hunk_ids": result.applied_hunk_ids,
            "remaining_hunk_ids": result.remaining_hunk_ids,
            "preserved_user_edits": result.preserved_user_edits,
            "worktree_cleaned": result.worktree_cleaned,
        }

    @router.post("/{task_id}/reject", dependencies=[Depends(_require_json)])
    def reject(task_id: str, body: WorktreeRejectBody) -> dict[str, object]:
        result = reject_worktree_diff(
            root,
            task_id,
            scope=body.scope,
            hunk_ids=body.hunk_ids,
            reason=body.reason,
        )
        released = 0
        if result.worktree_cleaned:
            released = release_bundled_annotations(root, task_id)
        with event_bus.barrier():
            invalidated = ["/api/worktrees", f"/api/worktrees/{task_id}/diff"]
            if released:
                invalidated.append("/api/annotations")
            event_bus.publish_invalidated(invalidated)
        return {
            "ok": True,
            "task_id": result.task_id,
            "rejected_hunk_ids": result.rejected_hunk_ids,
            "remaining_hunk_ids": result.remaining_hunk_ids,
            "status": result.status.value,
            "worktree_cleaned": result.worktree_cleaned,
        }

    @router.post("/{task_id}/comment", dependencies=[Depends(_require_json)])
    def comment(task_id: str, body: WorktreeCommentBody) -> dict[str, object]:
        if body.preview_only and body.action == "save_only":
            raise ApiError("ERR_REQUEST_INVALID", "本地保存无需预览。", status_code=422)
        comment_record, hunk = add_hunk_comment(
            root,
            task_id,
            hunk_id=body.hunk_id,
            comment=body.comment,
            persist=body.action == "save_only" and not body.preview_only,
        )
        followup_task = None
        if body.action == "revise_now":
            instruction = (
                f"Revise based on diff review comment for {hunk.file_path} "
                f"(lines {hunk.before_start_line}-{hunk.before_end_line}):\n"
                f"Comment: {comment_record.comment}\n\n"
                f"Previous candidate:\n{hunk.after_markdown or hunk.before_markdown}"
            )
            followup = task_manager.dispatch(
                body,
                skill=AgentSkill.CUSTOM,
                instruction=instruction,
                scope=AgentTaskScope(
                    file_path=hunk.file_path,
                    section_id=hunk.section_id,
                ),
                runner=body.runner,
                model=body.model,
                parent_task_id=task_id,
                on_persisted_tx=lambda conn, created: persist_hunk_comment(
                    conn, task_id, comment_record, created.task_id
                ),
            )
            if isinstance(followup, dict):
                return followup
            comment_record = comment_record.model_copy(
                update={"followup_task_id": followup.task_id}
            )
            followup_task = followup.model_dump(mode="json")

        with event_bus.barrier():
            event_bus.publish(
                "worktree.comment_added",
                {
                    "task_id": task_id,
                    "hunk_id": hunk.hunk_id,
                    "comment_id": comment_record.comment_id,
                    "followup_task_id": comment_record.followup_task_id,
                },
                task_id=task_id,
            )
            event_bus.publish_invalidated([f"/api/worktrees/{task_id}/diff"])

        return {
            "ok": True,
            "comment": comment_record.model_dump(mode="json"),
            "followup_task": followup_task,
        }

    @router.post("/undo", dependencies=[Depends(_require_json)])
    def undo(body: WorktreeUndoBody) -> dict[str, object]:
        with event_bus.barrier():
            return _undo(body)

    def _undo(body: WorktreeUndoBody) -> dict[str, object]:
        result = undo_worktree_merge(
            root,
            body.commit_sha,
            expected_head_commit=body.expected_head_commit,
            expected_doc_sha256=body.expected_doc_sha256,
        )
        with annotation_bookkeeping():
            post_doc = load_document(root)
            for rel, content in post_doc.file_contents.items():
                reanchor_review_annotations(root, rel, content, post_doc.doc_sha256)
                reanchor_audit_annotations(
                    root, rel, content, post_doc.doc_sha256, post_doc.sections
                )
        if callable(on_document_mutated):
            on_document_mutated()
        with event_bus.barrier():
            event_bus.publish_invalidated(
                [
                    "/api/document",
                    "/api/document/outline",
                    "/api/document/history",
                    "/api/worktrees",
                    "/api/annotations",
                    "/api/audit/annotations",
                ]
            )
        if audit_manager is not None:
            with annotation_bookkeeping():
                audit_manager.schedule_debounced()
        return {
            "ok": True,
            "commit_sha": result.commit_sha,
            "undo_commit": result.undo_commit,
            "reverted": result.reverted,
        }

    return router


__all__ = ["worktrees_router"]
