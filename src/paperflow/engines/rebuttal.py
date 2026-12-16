"""Persistent reviewer rounds, items, and author decisions for R1."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import UUID4, TypeAdapter

from paperflow.core.db import (
    SCHEMA_VERSION,
    DatabaseError,
    PaperFlowError,
    connect_database,
    database_path,
    ensure_rebuttal_r3_schema,
    ensure_rebuttal_schema,
    resolve_workspace,
)
from paperflow.core.models import (
    RebuttalAnchorInput,
    RebuttalAnchorRecord,
    RebuttalDiffReport,
    RebuttalDraftRecord,
    RebuttalItemHistory,
    RebuttalItemInput,
    RebuttalItemRecord,
    RebuttalItemUpdate,
    RebuttalLetterExportRecord,
    RebuttalLetterMode,
    RebuttalLocationConfirmInput,
    RebuttalLocationRefreshResult,
    RebuttalLocationView,
    RebuttalRoundInput,
    RebuttalRoundRecord,
    RebuttalStatus,
)
from paperflow.drafting import atomic_write_bytes, normalize_lf

_ITEM_COLUMNS = """
item_id, round_id, reviewer, reviewer_order AS "order", comment, reply, treatment,
status, anchors_json, version, created_at, updated_at
"""
_UUID4 = TypeAdapter(UUID4)


class RebuttalError(PaperFlowError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        current_version: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.current_version = current_version
        self.details = details


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?", (table,)
    ).fetchone() is not None


@contextmanager
def _connection(workspace: Path, *, write: bool = False) -> Iterator[sqlite3.Connection]:
    path = database_path(resolve_workspace(workspace))
    if not path.is_file():
        raise RebuttalError("ERR_REBUTTAL_WORKSPACE", "Initialize the workspace with pf init.")
    try:
        if write:
            connection = connect_database(path, load_vector=False, must_exist=True)
        else:
            connection = sqlite3.connect(
                f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0, isolation_level=None
            )
            connection.row_factory = sqlite3.Row
        with closing(connection), connection:
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            version = None
            if _table_exists(connection, "system_meta"):
                version = connection.execute(
                    "SELECT value FROM system_meta WHERE key = 'schema_version'"
                ).fetchone()
            if version is None or version[0] != SCHEMA_VERSION:
                raise RebuttalError(
                    "ERR_REBUTTAL_WORKSPACE", "An initialized PaperFlow v1 workspace is required."
                )
            if write:
                ensure_rebuttal_schema(connection)
            yield connection
    except (sqlite3.Error, DatabaseError) as exc:
        raise RebuttalError("ERR_REBUTTAL_STORAGE", str(exc)) from exc


def create_round(workspace: Path, request: RebuttalRoundInput) -> RebuttalRoundRecord:
    record = RebuttalRoundRecord(
        round_id=uuid4(), display_name=request.display_name, created_at=datetime.now(UTC)
    )
    with _connection(workspace, write=True) as connection:
        connection.execute(
            "INSERT INTO rebuttal_rounds (round_id, display_name, created_at) VALUES (?, ?, ?)",
            (str(record.round_id), record.display_name, record.created_at.isoformat()),
        )
    return record


def list_rounds(workspace: Path) -> list[RebuttalRoundRecord]:
    with _connection(workspace) as connection:
        if not _table_exists(connection, "rebuttal_rounds"):
            return []
        return [
            RebuttalRoundRecord(
                round_id=UUID(row["round_id"]),
                display_name=row["display_name"],
                created_at=datetime.fromisoformat(row["created_at"]),
            )
            for row in connection.execute(
                "SELECT round_id, display_name, created_at FROM rebuttal_rounds "
                "ORDER BY created_at, round_id"
            )
        ]


def show_round(workspace: Path, round_id: UUID) -> RebuttalRoundRecord:
    round_id = _UUID4.validate_python(round_id)
    with _connection(workspace) as connection:
        row = None
        if _table_exists(connection, "rebuttal_rounds"):
            row = connection.execute(
                "SELECT round_id, display_name, created_at FROM rebuttal_rounds WHERE round_id = ?",
                (str(round_id),),
            ).fetchone()
        if row is None:
            raise RebuttalError("ERR_REBUTTAL_ROUND_NOT_FOUND", f"Round {round_id} was not found.")
        return RebuttalRoundRecord(
            round_id=UUID(row["round_id"]),
            display_name=row["display_name"],
            created_at=datetime.fromisoformat(row["created_at"]),
        )


def _require_round(connection: sqlite3.Connection, round_id: UUID) -> None:
    exists = connection.execute(
        "SELECT 1 FROM rebuttal_rounds WHERE round_id = ?", (str(round_id),)
    ).fetchone()
    if exists is None:
        raise RebuttalError("ERR_REBUTTAL_ROUND_NOT_FOUND", f"Round {round_id} was not found.")


def _anchors(inputs: list[RebuttalAnchorInput]) -> list[RebuttalAnchorRecord]:
    return [
        RebuttalAnchorRecord.model_validate(
            {**anchor.model_dump(), "anchor_id": anchor.anchor_id or uuid4()}
        )
        for anchor in inputs
    ]


def _item_from_row(row: sqlite3.Row) -> RebuttalItemRecord:
    fields = dict(row)
    fields["anchors"] = json.loads(fields.pop("anchors_json"))
    fields["created_at"] = datetime.fromisoformat(fields["created_at"])
    fields["updated_at"] = datetime.fromisoformat(fields["updated_at"])
    return RebuttalItemRecord.model_validate(fields)


def _get_item(connection: sqlite3.Connection, item_id: UUID) -> RebuttalItemRecord:
    row = None
    if _table_exists(connection, "rebuttal_items"):
        row = connection.execute(
            f"SELECT {_ITEM_COLUMNS} FROM rebuttal_items WHERE item_id = ?", (str(item_id),)
        ).fetchone()
    if row is None:
        raise RebuttalError("ERR_REBUTTAL_ITEM_NOT_FOUND", f"Item {item_id} was not found.")
    return _item_from_row(row)


def _append_history(connection: sqlite3.Connection, record: RebuttalItemRecord) -> None:
    connection.execute(
        """
        INSERT INTO rebuttal_item_history (item_id, version, changed_at, snapshot_json)
        VALUES (?, ?, ?, ?)
        """,
        (
            str(record.item_id), record.version, record.updated_at.isoformat(),
            record.model_dump_json(),
        ),
    )


def _encode_anchors(record: RebuttalItemRecord) -> str:
    return json.dumps(record.model_dump(mode="json")["anchors"], ensure_ascii=False)


def add_item(workspace: Path, request: RebuttalItemInput) -> RebuttalItemRecord:
    now = datetime.now(UTC)
    record = RebuttalItemRecord.model_validate({
        **request.model_dump(),
        "item_id": uuid4(),
        "status": RebuttalStatus.PENDING,
        "version": 1,
        "created_at": now,
        "updated_at": now,
        "anchors": _anchors(request.anchors),
    })
    with _connection(workspace, write=True) as connection:
        _require_round(connection, record.round_id)
        identity = (str(record.round_id), record.reviewer, record.order)
        if connection.execute(
            "SELECT 1 FROM rebuttal_items "
            "WHERE round_id = ? AND reviewer = ? AND reviewer_order = ?",
            identity,
        ).fetchone():
            raise RebuttalError(
                "ERR_REBUTTAL_DUPLICATE_ORDER",
                "That reviewer already has this number in the round.",
            )
        connection.execute(
            """
            INSERT INTO rebuttal_items (
                item_id, round_id, reviewer, reviewer_order, comment, reply, treatment,
                status, anchors_json, version, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(record.item_id), *identity, record.comment, record.reply, record.treatment,
                record.status, _encode_anchors(record), record.version, now.isoformat(),
                now.isoformat(),
            ),
        )
        _append_history(connection, record)
    return record


def list_items(workspace: Path, round_id: UUID) -> list[RebuttalItemRecord]:
    round_id = _UUID4.validate_python(round_id)
    with _connection(workspace) as connection:
        if not _table_exists(connection, "rebuttal_items"):
            return []
        _require_round(connection, round_id)
        return [
            _item_from_row(row)
            for row in connection.execute(
                f"SELECT {_ITEM_COLUMNS} FROM rebuttal_items "
                "WHERE round_id = ? ORDER BY reviewer, reviewer_order",
                (str(round_id),),
            )
        ]


def show_item(workspace: Path, item_id: UUID) -> RebuttalItemRecord:
    item_id = _UUID4.validate_python(item_id)
    with _connection(workspace) as connection:
        return _get_item(connection, item_id)


def item_history(workspace: Path, item_id: UUID) -> list[RebuttalItemHistory]:
    item_id = _UUID4.validate_python(item_id)
    with _connection(workspace) as connection:
        if not _table_exists(connection, "rebuttal_item_history"):
            # A pre-R1 workspace has no history to return.
            return []
        _get_item(connection, item_id)
        return [
            RebuttalItemHistory(
                item_id=item_id,
                version=row["version"],
                changed_at=datetime.fromisoformat(row["changed_at"]),
                snapshot=RebuttalItemRecord.model_validate_json(row["snapshot_json"]),
            )
            for row in connection.execute(
                "SELECT version, changed_at, snapshot_json FROM rebuttal_item_history "
                "WHERE item_id = ? ORDER BY version",
                (str(item_id),),
            )
        ]


def _revised_item(current: RebuttalItemRecord, request: RebuttalItemUpdate) -> RebuttalItemRecord:
    edits = request.model_dump(exclude_none=True, exclude={"expected_version", "status", "anchors"})
    if request.anchors is not None:
        edits["anchors"] = _anchors(request.anchors)
    changed = any(getattr(current, field) != value for field, value in edits.items())
    status = request.status or current.status
    if current.status is RebuttalStatus.COMPLETED and changed:
        status = RebuttalStatus.DRAFTING
    if not changed and status == current.status:
        raise RebuttalError("ERR_REBUTTAL_NO_CHANGES", "No item changes were supplied.")
    return RebuttalItemRecord.model_validate({
        **current.model_dump(),
        **edits,
        "status": status,
        "version": current.version + 1,
        "updated_at": max(datetime.now(UTC), current.updated_at),
    })


def update_item(
    workspace: Path, item_id: UUID, request: RebuttalItemUpdate
) -> RebuttalItemRecord:
    item_id = _UUID4.validate_python(item_id)
    with _connection(workspace, write=True) as connection:
        current = _get_item(connection, item_id)
        if current.version != request.expected_version:
            raise RebuttalError(
                "ERR_REBUTTAL_VERSION_CONFLICT",
                f"Expected version {request.expected_version}; "
                f"current version is {current.version}.",
                current_version=current.version,
            )
        revised = _revised_item(current, request)
        connection.execute(
            """
            UPDATE rebuttal_items SET comment = ?, reply = ?, treatment = ?, status = ?,
                anchors_json = ?, version = ?, updated_at = ?
            WHERE item_id = ?
            """,
            (
                revised.comment, revised.reply, revised.treatment, revised.status,
                _encode_anchors(revised), revised.version, revised.updated_at.isoformat(),
                str(item_id),
            ),
        )
        _append_history(connection, revised)
    return revised


def _draft_from_row(row: sqlite3.Row) -> RebuttalDraftRecord:
    return RebuttalDraftRecord(
        draft_id=str(row["draft_id"]),
        task_id=str(row["task_id"]),
        round_id=str(row["round_id"]) if row["round_id"] else None,
        item_id=str(row["item_id"]) if row["item_id"] else None,
        mode="item" if str(row["mode"]) == "item" else "standalone",
        status=(
            "linked"
            if str(row["status"]) == "linked"
            else "conflict_preserved"
            if str(row["status"]) == "conflict_preserved"
            else "unlinked"
        ),
        draft_path=str(row["draft_path"]),
        content=str(row["content"]),
        content_sha256=str(row["content_sha256"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def save_rebuttal_draft(
    workspace: Path,
    *,
    task_id: str,
    content: str,
    round_id: str | None = None,
    item_id: str | None = None,
    mode: Literal["item", "standalone"] = "standalone",
    status: Literal["unlinked", "linked", "conflict_preserved"] = "unlinked",
    draft_id: str | None = None,
) -> RebuttalDraftRecord:
    """Persist full generated reply draft both on disk (rebuttal/drafts/) and in SQLite."""

    root = resolve_workspace(workspace)
    clean_task_id = task_id.strip()
    if not clean_task_id or "/" in clean_task_id or "\\" in clean_task_id or ".." in clean_task_id:
        raise RebuttalError("ERR_REBUTTAL_STORAGE", f"Invalid draft task_id: {task_id!r}")
    normalized_content = normalize_lf(content)
    rel_path = f"rebuttal/drafts/{clean_task_id}.md"
    disk_path = root / "rebuttal" / "drafts" / f"{clean_task_id}.md"
    disk_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(disk_path, normalized_content.encode("utf-8"))
    content_sha256 = hashlib.sha256(normalized_content.encode("utf-8")).hexdigest()
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    chosen_draft_id = draft_id or uuid4().hex

    with _connection(root, write=True) as connection:
        ensure_rebuttal_r3_schema(connection)
        connection.execute(
            """
            INSERT INTO ai_rebuttal_drafts (
                draft_id, task_id, round_id, item_id, mode, status,
                draft_path, content, content_sha256, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                round_id = excluded.round_id,
                item_id = excluded.item_id,
                mode = excluded.mode,
                status = excluded.status,
                draft_path = excluded.draft_path,
                content = excluded.content,
                content_sha256 = excluded.content_sha256,
                updated_at = excluded.updated_at
            """,
            (
                chosen_draft_id,
                clean_task_id,
                round_id,
                item_id,
                mode,
                status,
                rel_path,
                normalized_content,
                content_sha256,
                now,
                now,
            ),
        )
        row = connection.execute(
            "SELECT * FROM ai_rebuttal_drafts WHERE task_id = ?",
            (clean_task_id,),
        ).fetchone()
        assert row is not None
        return _draft_from_row(row)


def list_rebuttal_drafts(
    workspace: Path,
    *,
    status: Literal["unlinked", "linked", "conflict_preserved"] | None = None,
) -> list[RebuttalDraftRecord]:
    with _connection(workspace) as connection:
        if not _table_exists(connection, "ai_rebuttal_drafts"):
            return []
        if status is not None:
            rows = connection.execute(
                "SELECT * FROM ai_rebuttal_drafts WHERE status = ? ORDER BY created_at DESC",
                (status,),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT * FROM ai_rebuttal_drafts ORDER BY created_at DESC"
            ).fetchall()
        return [_draft_from_row(row) for row in rows]


def get_rebuttal_draft(workspace: Path, draft_id: str) -> RebuttalDraftRecord:
    with _connection(workspace) as connection:
        if not _table_exists(connection, "ai_rebuttal_drafts"):
            raise RebuttalError("ERR_REBUTTAL_DRAFT_NOT_FOUND", f"Draft {draft_id} was not found.")
        row = connection.execute(
            "SELECT * FROM ai_rebuttal_drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()
        if row is None:
            raise RebuttalError("ERR_REBUTTAL_DRAFT_NOT_FOUND", f"Draft {draft_id} was not found.")
        return _draft_from_row(row)


def get_rebuttal_draft_by_task(workspace: Path, task_id: str) -> RebuttalDraftRecord | None:
    with _connection(workspace) as connection:
        if not _table_exists(connection, "ai_rebuttal_drafts"):
            return None
        row = connection.execute(
            "SELECT * FROM ai_rebuttal_drafts WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return _draft_from_row(row) if row is not None else None


def assign_rebuttal_draft(
    workspace: Path,
    draft_id: str,
    *,
    item_id: UUID,
    expected_version: int,
    mode: Literal["replace", "append"] = "replace",
) -> tuple[RebuttalDraftRecord, RebuttalItemRecord]:
    """Associate a preserved or standalone draft with a rebuttal item safely under version lock."""

    item_id = _UUID4.validate_python(item_id)
    with _connection(workspace, write=True) as connection:
        if not _table_exists(connection, "ai_rebuttal_drafts"):
            raise RebuttalError("ERR_REBUTTAL_DRAFT_NOT_FOUND", f"Draft {draft_id} was not found.")
        draft_row = connection.execute(
            "SELECT * FROM ai_rebuttal_drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()
        if draft_row is None:
            raise RebuttalError("ERR_REBUTTAL_DRAFT_NOT_FOUND", f"Draft {draft_id} was not found.")
        draft_rec = _draft_from_row(draft_row)

        current = _get_item(connection, item_id)
        if current.version != expected_version:
            raise RebuttalError(
                "ERR_REBUTTAL_VERSION_CONFLICT",
                f"Expected version {expected_version}; current version is {current.version}.",
                current_version=current.version,
            )

        next_reply = (
            f"{current.reply.rstrip()}\n\n{draft_rec.content}"
            if mode == "append" and current.reply.strip()
            else draft_rec.content
        )
        if next_reply != current.reply:
            revised = _revised_item(
                current,
                RebuttalItemUpdate(expected_version=expected_version, reply=next_reply),
            )
            connection.execute(
                """
                UPDATE rebuttal_items SET comment = ?, reply = ?, treatment = ?, status = ?,
                    anchors_json = ?, version = ?, updated_at = ?
                WHERE item_id = ?
                """,
                (
                    revised.comment,
                    revised.reply,
                    revised.treatment,
                    revised.status,
                    _encode_anchors(revised),
                    revised.version,
                    revised.updated_at.isoformat(),
                    str(item_id),
                ),
            )
            _append_history(connection, revised)
        else:
            revised = current

        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        connection.execute(
            """
            UPDATE ai_rebuttal_drafts
            SET round_id = ?, item_id = ?, mode = 'item', status = 'linked', updated_at = ?
            WHERE draft_id = ?
            """,
            (str(revised.round_id), str(revised.item_id), now, draft_id),
        )
        updated_row = connection.execute(
            "SELECT * FROM ai_rebuttal_drafts WHERE draft_id = ?",
            (draft_id,),
        ).fetchone()
        assert updated_row is not None
        return _draft_from_row(updated_row), revised


def build_diff(
    workspace: Path, round_id: UUID, migration_id: UUID, base_ref: str, revised_ref: str,
) -> RebuttalDiffReport:
    from paperflow.engines.rebuttal_diff import build_diff as build

    return build(workspace, round_id, migration_id, base_ref, revised_ref)


def show_diff(workspace: Path, run_id: UUID) -> RebuttalDiffReport:
    from paperflow.engines.rebuttal_diff import show_diff as show

    return show(workspace, run_id)


def list_diffs(workspace: Path, round_id: UUID | None = None) -> list[RebuttalDiffReport]:
    from paperflow.engines.rebuttal_diff import list_diffs as listing

    return listing(workspace, round_id)


def read_diff_artifact_path(workspace: Path, run_id: UUID, artifact_key: str) -> Path:
    from paperflow.engines.rebuttal_diff import read_diff_artifact_path as read_artifact

    return read_artifact(workspace, run_id, artifact_key)


def read_diff_log(workspace: Path, run_id: UUID, relative_log_path: str) -> str:
    from paperflow.engines.rebuttal_diff import read_diff_log as read_log

    return read_log(workspace, run_id, relative_log_path)


def read_export_markdown_path(
    workspace: Path, export_id: UUID
) -> tuple[RebuttalLetterExportRecord, Path]:
    from paperflow.engines.rebuttal_locations import read_export_markdown_path as read_export

    return read_export(workspace, export_id)


def refresh_locations(
    workspace: Path, round_id: UUID, run_id: UUID, *, force: bool = False
) -> RebuttalLocationRefreshResult:
    from paperflow.engines.rebuttal_locations import refresh_locations as refresh

    return refresh(workspace, round_id, run_id, force=force)


def list_locations(
    workspace: Path,
    round_id: UUID,
    *,
    run_id: UUID | None = None,
    include_stale: bool = False,
) -> list[RebuttalLocationView]:
    from paperflow.engines.rebuttal_locations import list_locations as listing

    return listing(workspace, round_id, run_id=run_id, include_stale=include_stale)


def confirm_location(
    workspace: Path, round_id: UUID, request: RebuttalLocationConfirmInput
) -> RebuttalLocationView:
    from paperflow.engines.rebuttal_locations import confirm_location as confirm

    return confirm(workspace, round_id, request)


def export_letter(
    workspace: Path,
    round_id: UUID,
    mode: RebuttalLetterMode,
    *,
    run_id: UUID | None = None,
    output: Path | None = None,
) -> RebuttalLetterExportRecord:
    from paperflow.engines.rebuttal_locations import export_letter as export

    return export(workspace, round_id, mode, run_id=run_id, output=output)


def list_exports(workspace: Path, round_id: UUID) -> list[RebuttalLetterExportRecord]:
    from paperflow.engines.rebuttal_locations import list_exports as listing

    return listing(workspace, round_id)


def show_export(workspace: Path, export_id: UUID) -> RebuttalLetterExportRecord:
    from paperflow.engines.rebuttal_locations import show_export as show

    return show(workspace, export_id)

