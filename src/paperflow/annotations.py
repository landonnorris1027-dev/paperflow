"""Selection review annotations and color-grouped batch dispatch (Milestone 3).

Implements ``ReviewAnnotation`` persistence in SQLite ``review_annotations``,
version-checked creation, text re-anchoring across edits/accepts/undos, atomic
bundling onto Worktree tasks, rollback on failure/abort/reject, and partial
hunk-accept resolution per ``v2_api_contract.md`` §8.1.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from rapidfuzz import fuzz

from paperflow.core.db import PaperFlowError, connect_database, database_path, resolve_workspace
from paperflow.core.db_migrate import ensure_v2_m3_schema
from paperflow.core.models import (
    DiffHunk,
    ReviewAnnotation,
    ReviewAnnotationColor,
    ReviewAnnotationStatus,
)
from paperflow.drafting import DocumentState, load_document, normalize_lf


class AnnotationError(PaperFlowError):
    """Structured error for M3 selection annotation operations."""

    def __init__(
        self,
        code: str,
        message: str,
        hint: str = "",
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details or {}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _row_to_annotation(row: sqlite3.Row) -> ReviewAnnotation:
    return ReviewAnnotation(
        annotation_id=str(row["annotation_id"]),
        file_path=str(row["file_path"]),
        doc_sha256=str(row["doc_sha256"]),
        color=ReviewAnnotationColor(str(row["color"])),
        selected_text=str(row["selected_text"]),
        context_before=str(row["context_before"] or ""),
        context_after=str(row["context_after"] or ""),
        char_start=int(row["char_start"]),
        char_end=int(row["char_end"]),
        comment=str(row["comment"]),
        status=ReviewAnnotationStatus(str(row["status"])),
        linked_task_id=str(row["linked_task_id"]) if row["linked_task_id"] else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _has_annotations_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_annotations'"
    ).fetchone()
    return row is not None


def list_review_annotations(
    workspace: str | Path | None,
    *,
    file_path: str | None = None,
    color: ReviewAnnotationColor | None = None,
    status: ReviewAnnotationStatus | None = None,
) -> list[ReviewAnnotation]:
    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return []
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        if not _has_annotations_table(conn):
            return []
        clauses: list[str] = []
        params: list[object] = []
        if file_path is not None:
            clauses.append("file_path = ?")
            params.append(file_path)
        if color is not None:
            clauses.append("color = ?")
            params.append(color.value)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM review_annotations {where} ORDER BY file_path, char_start, created_at",
            tuple(params),
        ).fetchall()
        return [_row_to_annotation(r) for r in rows]


def create_review_annotation(
    workspace: str | Path | None,
    *,
    file_path: str,
    doc_sha256: str,
    color: ReviewAnnotationColor,
    char_start: int,
    char_end: int,
    comment: str,
) -> ReviewAnnotation:
    root = resolve_workspace(workspace)
    clean_comment = comment.strip()
    if not clean_comment:
        raise AnnotationError(
            "ERR_ANNOTATION_INVALID",
            "批注修改指令不能为空。",
            "请输入具体的修改意见后再保存。",
        )

    doc_state = load_document(root)
    if doc_state.read_only:
        raise AnnotationError(
            "ERR_DOC_READONLY_COMPAT",
            "当前工作区处于旧稿只读兼容模式，无法创建划词批注。",
            "请先确认迁徙至 manuscript/ 后重试。",
        )
    if file_path not in doc_state.file_contents:
        raise AnnotationError(
            "ERR_ANNOTATION_INVALID",
            f"批注目标文件不存在：{file_path}",
        )
    if doc_sha256 != doc_state.doc_sha256:
        raise AnnotationError(
            "ERR_DOC_VERSION_CONFLICT",
            "文稿版本已更新，请刷新当前文稿后再创建划词批注。",
            details={"current_doc_sha256": doc_state.doc_sha256},
        )

    text = normalize_lf(doc_state.file_contents[file_path])
    if char_start < 0 or char_end <= char_start or char_end > len(text):
        raise AnnotationError(
            "ERR_ANNOTATION_INVALID",
            f"划词偏移范围非法：[{char_start}, {char_end})。",
        )
    selected_text = text[char_start:char_end]
    if not selected_text.strip():
        raise AnnotationError(
            "ERR_ANNOTATION_INVALID",
            "划选文本不能为空白字符。",
        )

    ctx_before = text[max(0, char_start - 120) : char_start]
    ctx_after = text[char_end : min(len(text), char_end + 120)]
    now = _now_iso()
    record = ReviewAnnotation(
        annotation_id=uuid4().hex,
        file_path=file_path,
        doc_sha256=doc_state.doc_sha256,
        color=color,
        selected_text=selected_text,
        context_before=ctx_before,
        context_after=ctx_after,
        char_start=char_start,
        char_end=char_end,
        comment=clean_comment,
        status=ReviewAnnotationStatus.OPEN,
        linked_task_id=None,
        created_at=now,
        updated_at=now,
    )

    ensure_v2_m3_schema(root)
    with closing(connect_database(database_path(root), load_vector=False, must_exist=True)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                INSERT INTO review_annotations(
                    annotation_id, file_path, doc_sha256, color, selected_text,
                    context_before, context_after, char_start, char_end, comment,
                    status, linked_task_id, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    record.annotation_id,
                    record.file_path,
                    record.doc_sha256,
                    record.color.value,
                    record.selected_text,
                    record.context_before,
                    record.context_after,
                    record.char_start,
                    record.char_end,
                    record.comment,
                    record.status.value,
                    record.created_at,
                    record.updated_at,
                ),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return record


def update_review_annotation(
    workspace: str | Path | None,
    annotation_id: str,
    *,
    comment: str | None = None,
    color: ReviewAnnotationColor | None = None,
    status: ReviewAnnotationStatus | None = None,
) -> ReviewAnnotation:
    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        raise AnnotationError("ERR_ANNOTATION_NOT_FOUND", f"未找到划词批注：{annotation_id}")

    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        if not _has_annotations_table(conn):
            raise AnnotationError("ERR_ANNOTATION_NOT_FOUND", f"未找到划词批注：{annotation_id}")
        row = conn.execute(
            "SELECT * FROM review_annotations WHERE annotation_id = ?",
            (annotation_id,),
        ).fetchone()
        if row is None:
            raise AnnotationError("ERR_ANNOTATION_NOT_FOUND", f"未找到划词批注：{annotation_id}")
        current = _row_to_annotation(row)

        next_comment = current.comment
        if comment is not None:
            stripped = comment.strip()
            if not stripped:
                raise AnnotationError("ERR_ANNOTATION_INVALID", "批注内容不能为空。")
            next_comment = stripped

        next_color = color if color is not None else current.color
        next_status = current.status
        next_linked = current.linked_task_id
        if status is not None and status is not current.status:
            if current.status is ReviewAnnotationStatus.BUNDLED:
                raise AnnotationError(
                    "ERR_TASK_BUSY",
                    "该批注已绑定至运行中的修改任务，请等待任务结束或中止后再变更状态。",
                )
            allowed: dict[ReviewAnnotationStatus, set[ReviewAnnotationStatus]] = {
                ReviewAnnotationStatus.OPEN: {
                    ReviewAnnotationStatus.RESOLVED,
                    ReviewAnnotationStatus.ORPHANED,
                },
                ReviewAnnotationStatus.RESOLVED: {ReviewAnnotationStatus.OPEN},
                ReviewAnnotationStatus.ORPHANED: {
                    ReviewAnnotationStatus.OPEN,
                    ReviewAnnotationStatus.RESOLVED,
                },
            }
            if status not in allowed.get(current.status, set()):
                raise AnnotationError(
                    "ERR_ANNOTATION_INVALID",
                    f"不允许将批注状态从 {current.status.value} 直接变更为 {status.value}。",
                )
            next_status = status
            if status is ReviewAnnotationStatus.OPEN:
                next_linked = None

        now = _now_iso()
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                """
                UPDATE review_annotations
                SET comment = ?, color = ?, status = ?, linked_task_id = ?, updated_at = ?
                WHERE annotation_id = ?
                """,
                (
                    next_comment,
                    next_color.value,
                    next_status.value,
                    next_linked,
                    now,
                    annotation_id,
                ),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return current.model_copy(
            update={
                "comment": next_comment,
                "color": next_color,
                "status": next_status,
                "linked_task_id": next_linked,
                "updated_at": now,
            }
        )


def delete_review_annotation(workspace: str | Path | None, annotation_id: str) -> str:
    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        raise AnnotationError("ERR_ANNOTATION_NOT_FOUND", f"未找到划词批注：{annotation_id}")

    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        if not _has_annotations_table(conn):
            raise AnnotationError("ERR_ANNOTATION_NOT_FOUND", f"未找到划词批注：{annotation_id}")
        row = conn.execute(
            "SELECT status FROM review_annotations WHERE annotation_id = ?",
            (annotation_id,),
        ).fetchone()
        if row is None:
            raise AnnotationError("ERR_ANNOTATION_NOT_FOUND", f"未找到划词批注：{annotation_id}")
        if str(row["status"]) == ReviewAnnotationStatus.BUNDLED.value:
            raise AnnotationError(
                "ERR_TASK_BUSY",
                "该批注正在随任务执行中，无法删除。",
                "请等待任务结束、中止或拒绝候选后再删除。",
            )
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "DELETE FROM review_annotations WHERE annotation_id = ?",
                (annotation_id,),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
    return annotation_id


def _reanchor_span(
    text: str,
    item: ReviewAnnotation,
) -> tuple[int, int, str] | None:
    if (
        item.char_end <= len(text)
        and text[item.char_start : item.char_end] == item.selected_text
        and text[max(0, item.char_start - len(item.context_before)) : item.char_start]
        == item.context_before
        and text[item.char_end : item.char_end + len(item.context_after)] == item.context_after
    ):
        return item.char_start, item.char_end, item.selected_text

    # Exact matches may move. Do not choose one merely because it inherited
    # the old numeric offset.
    positions: list[int] = []
    search_from = 0
    while True:
        idx = text.find(item.selected_text, search_from)
        if idx == -1:
            break
        positions.append(idx)
        search_from = idx + 1

    if len(positions) == 1:
        idx = positions[0]
        return idx, idx + len(item.selected_text), item.selected_text
    if len(positions) > 1:
        left = item.context_before[-24:]
        right = item.context_after[:24]
        matching = []
        for idx in positions:
            end = idx + len(item.selected_text)
            if (
                text[max(0, idx - len(left)) : idx] == left
                and text[end : end + len(right)] == right
            ):
                matching.append(idx)
        if len(matching) == 1:
            idx = matching[0]
            return idx, idx + len(item.selected_text), item.selected_text
        return None

    # Fuzzy fallback for minor edits inside selected text
    if len(item.selected_text) >= 8:
        alignment = fuzz.partial_ratio_alignment(item.selected_text, text)
        if alignment is not None and alignment.score >= 85.0:
            s = int(alignment.dest_start)
            e = int(alignment.dest_end)
            competing = max(
                (
                    fuzz.partial_ratio(item.selected_text, chunk)
                    for chunk in (text[:s], text[e:])
                    if len(chunk) >= 0.85 * len(item.selected_text)
                ),
                default=0.0,
            )
            if 0 <= s < e <= len(text) and alignment.score - competing >= 8:
                return s, e, text[s:e]
    return None


def reanchor_review_annotations(
    workspace: str | Path | None,
    file_path: str,
    new_content: str,
    new_doc_sha256: str,
) -> tuple[int, int]:
    """Re-anchor ``open`` annotations on ``file_path``; mark lost ones ``orphaned``."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return 0, 0
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        if not _has_annotations_table(conn):
            return 0, 0
        rows = conn.execute(
            "SELECT * FROM review_annotations WHERE file_path = ? AND status = 'open'",
            (file_path,),
        ).fetchall()
        if not rows:
            return 0, 0

        text = normalize_lf(new_content)
        now = _now_iso()
        reanchored = 0
        orphaned = 0
        conn.execute("BEGIN IMMEDIATE")
        try:
            for row in rows:
                item = _row_to_annotation(row)
                hit = _reanchor_span(text, item)
                if hit is None:
                    conn.execute(
                        "UPDATE review_annotations "
                        "SET status = 'orphaned', doc_sha256 = ?, updated_at = ? "
                        "WHERE annotation_id = ?",
                        (new_doc_sha256, now, item.annotation_id),
                    )
                    orphaned += 1
                else:
                    s, e, matched_text = hit
                    ctx_before = text[max(0, s - 120) : s]
                    ctx_after = text[e : min(len(text), e + 120)]
                    conn.execute(
                        """
                        UPDATE review_annotations
                        SET doc_sha256 = ?, selected_text = ?, context_before = ?,
                            context_after = ?, char_start = ?, char_end = ?, updated_at = ?
                        WHERE annotation_id = ?
                        """,
                        (
                            new_doc_sha256,
                            matched_text,
                            ctx_before,
                            ctx_after,
                            s,
                            e,
                            now,
                            item.annotation_id,
                        ),
                    )
                    reanchored += 1
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return reanchored, orphaned


def select_open_annotations_for_dispatch(
    workspace: str | Path | None,
    *,
    color: ReviewAnnotationColor | None = None,
    annotation_ids: list[str] | None = None,
) -> list[ReviewAnnotation]:
    root = resolve_workspace(workspace)
    ensure_v2_m3_schema(root)
    document = load_document(root)
    open_items = list_review_annotations(root, status=ReviewAnnotationStatus.OPEN)
    stale_files = {
        item.file_path for item in open_items if item.doc_sha256 != document.doc_sha256
    }
    for item_path in stale_files:
        reanchor_review_annotations(
            root, item_path, document.file_contents.get(item_path, ""), document.doc_sha256
        )
    with closing(connect_database(database_path(root), load_vector=False, must_exist=True)) as conn:
        if annotation_ids:
            annotation_ids = list(dict.fromkeys(annotation_ids))
            placeholders = ",".join("?" for _ in annotation_ids)
            rows = conn.execute(
                f"SELECT * FROM review_annotations WHERE annotation_id IN ({placeholders}) "
                "ORDER BY file_path, char_start",
                tuple(annotation_ids),
            ).fetchall()
            found_map = {str(r["annotation_id"]): _row_to_annotation(r) for r in rows}
            missing = [aid for aid in annotation_ids if aid not in found_map]
            if missing:
                raise AnnotationError(
                    "ERR_ANNOTATION_NOT_FOUND",
                    f"未找到划词批注：{', '.join(missing)}",
                )
            items = [
                found_map[aid]
                for aid in annotation_ids
                if found_map[aid].status is ReviewAnnotationStatus.OPEN
                and (color is None or found_map[aid].color is color)
            ]
        elif color is not None:
            rows = conn.execute(
                "SELECT * FROM review_annotations WHERE status = 'open' AND color = ? "
                "ORDER BY file_path, char_start",
                (color.value,),
            ).fetchall()
            items = [_row_to_annotation(r) for r in rows]
        else:
            rows = conn.execute(
                "SELECT * FROM review_annotations WHERE status = 'open' "
                "ORDER BY file_path, char_start",
            ).fetchall()
            items = [_row_to_annotation(r) for r in rows]

    items = [item for item in items if item.doc_sha256 == document.doc_sha256]
    if not items:
        raise AnnotationError(
            "ERR_ANNOTATION_INVALID",
            "没有可派发的待处理（open）划词批注。",
            "请先选中正文段落并添加至少一条批注。",
        )
    return items


def bind_annotations_to_task_tx(
    conn: sqlite3.Connection,
    annotation_ids: list[str],
    task_id: str,
) -> None:
    """Bind ``open`` annotations to ``task_id`` inside an already-open DB transaction."""

    if not annotation_ids:
        return
    now = _now_iso()
    placeholders = ",".join("?" for _ in annotation_ids)
    updated = conn.execute(
        f"""
        UPDATE review_annotations
        SET status = 'bundled', linked_task_id = ?, updated_at = ?
        WHERE annotation_id IN ({placeholders}) AND status = 'open'
        """,
        (task_id, now, *annotation_ids),
    )
    if updated.rowcount != len(annotation_ids):
        raise AnnotationError(
            "ERR_ANNOTATION_INVALID", "所选批注已变更，请刷新后重新派发。"
        )


def release_bundled_annotations(workspace: str | Path | None, task_id: str) -> int:
    """Revert ``bundled`` annotations linked to ``task_id`` back to ``open``."""

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return 0
    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        if not _has_annotations_table(conn):
            return 0
        now = _now_iso()
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = conn.execute(
                """
                UPDATE review_annotations
                SET status = 'open', linked_task_id = NULL, updated_at = ?
                WHERE linked_task_id = ? AND status = 'bundled'
                """,
                (now, task_id),
            )
            conn.execute("COMMIT")
            return cur.rowcount
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise


def _line_span_for_chars(text: str, start: int, end: int) -> tuple[int, int]:
    clamped_s = max(0, min(start, len(text)))
    clamped_e = max(clamped_s, min(end, len(text)))
    start_line = text[:clamped_s].count("\n") + 1
    end_line = text[:max(clamped_s, clamped_e - 1)].count("\n") + 1
    return start_line, max(start_line, end_line)


def _annotation_hits_hunk(
    item: ReviewAnnotation,
    hunk: DiffHunk,
    base_text: str | None,
) -> bool:
    if item.file_path != hunk.file_path or base_text is None:
        return False
    span = _reanchor_span(base_text, item)
    if span is None:
        return False
    start_line, end_line = _line_span_for_chars(base_text, span[0], span[1])
    return start_line <= max(hunk.before_start_line, hunk.before_end_line) and (
        hunk.before_start_line <= end_line
    )


def resolve_annotations_after_accept(
    workspace: str | Path | None,
    task_id: str,
    *,
    applied_hunks: list[DiffHunk],
    base_contents: dict[str, str | None],
    post_accept_state: DocumentState,
) -> tuple[int, int]:
    """Update bundled annotations after Accept (full or partial hunk scope).

    Matching annotations become resolved. All other bundled annotations
    reopen and are re-anchored to the new manuscript.
    """

    root = resolve_workspace(workspace)
    db_file = database_path(root)
    if not db_file.is_file():
        return 0, 0
    resolved_count = 0
    reopened_count = 0
    now = _now_iso()

    with closing(connect_database(db_file, load_vector=False, must_exist=True)) as conn:
        if not _has_annotations_table(conn):
            return 0, 0
        rows = conn.execute(
            "SELECT * FROM review_annotations WHERE linked_task_id = ? AND status = 'bundled'",
            (task_id,),
        ).fetchall()
        if rows:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for row in rows:
                    item = _row_to_annotation(row)
                    hit = any(
                        _annotation_hits_hunk(
                            item, hunk, base_contents.get(item.file_path)
                        )
                        for hunk in applied_hunks
                    )
                    if hit:
                        conn.execute(
                            """
                            UPDATE review_annotations
                            SET status = 'resolved', doc_sha256 = ?, updated_at = ?
                            WHERE annotation_id = ?
                            """,
                            (post_accept_state.doc_sha256, now, item.annotation_id),
                        )
                        resolved_count += 1
                    else:
                        conn.execute(
                            """
                            UPDATE review_annotations
                            SET status = 'open', linked_task_id = NULL, updated_at = ?
                            WHERE annotation_id = ?
                            """,
                            (now, item.annotation_id),
                        )
                        reopened_count += 1
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    for rel, content in post_accept_state.file_contents.items():
        reanchor_review_annotations(root, rel, content, post_accept_state.doc_sha256)
    return resolved_count, reopened_count


def build_annotations_dispatch_instruction(annotations: list[ReviewAnnotation]) -> str:
    lines = [
        "Apply all of the following grouped selection review annotations together "
        "in a single coherent revision:",
        "",
    ]
    for idx, ann in enumerate(annotations, start=1):
        lines.append(
            f"{idx}. [{ann.color.value}] {ann.file_path} (chars {ann.char_start}..{ann.char_end}):"
        )
        lines.append(f"   Selected excerpt: {ann.selected_text}")
        lines.append(f"   Author instruction: {ann.comment}")
    return "\n".join(lines)


__all__ = [
    "AnnotationError",
    "bind_annotations_to_task_tx",
    "build_annotations_dispatch_instruction",
    "create_review_annotation",
    "delete_review_annotation",
    "list_review_annotations",
    "reanchor_review_annotations",
    "release_bundled_annotations",
    "resolve_annotations_after_accept",
    "select_open_annotations_for_dispatch",
    "update_review_annotation",
]
