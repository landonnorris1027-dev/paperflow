"""Incremental SQLite v2 schema migration, WAL-consistent backup, and rollback.

Per v2_api_contract.md §3.2:
- ``system_meta.schema_version`` stays ``"1"`` across v2 milestones so all v1
  CLI/MCP commands continue operating on the 14 core v1 tables.
- Incremental v2 tables are tracked via ``system_meta.v2_schema_version``:
  - M2 (``"2"``): ``agent_tasks``, ``worktree_tasks``, ``merge_history``,
    ``worktree_diff_comments``.
  - M3 (``"3"``): ``audit_annotations``, ``review_annotations``.
  - M4 (``"4"``): ``metrics_tables``, ``metrics_manifest_state``, ``figures``.
- Upgrades/downgrades run inside an exclusive maintenance window with
  autocommit WAL checkpointing, ``sqlite3.Connection.backup`` verification,
  row-count + ``sqlite-vec`` + FTS5 integrity checks, and lossless v2 archival
  on downgrade.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from paperflow.core.db import (
    SCHEMA_VERSION,
    DatabaseError,
    PaperFlowError,
    connect_database,
    database_path,
    load_sqlite_vec,
    resolve_workspace,
)

V2_SCHEMA_VERSION_M2 = "2"
V2_SCHEMA_VERSION_M3 = "3"
V2_SCHEMA_VERSION_M4 = "4"

V2_M2_TABLES: tuple[str, ...] = (
    "agent_tasks",
    "worktree_tasks",
    "merge_history",
    "worktree_diff_comments",
)
V2_M3_TABLES: tuple[str, ...] = (
    "audit_annotations",
    "review_annotations",
)
V2_M4_TABLES: tuple[str, ...] = (
    "metrics_tables",
    "metrics_manifest_state",
    "figures",
)

_V2_M2_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS agent_tasks (
        task_id TEXT PRIMARY KEY,
        skill TEXT NOT NULL,
        instruction TEXT NOT NULL,
        runner TEXT NOT NULL,
        model TEXT,
        status TEXT NOT NULL CHECK (
            status IN ('queued', 'running', 'waiting_permission', 'succeeded', 'failed', 'aborted')
        ),
        permission_prompt_json TEXT,
        scope_json TEXT NOT NULL,
        ref_keys_json TEXT NOT NULL,
        metric_table_ids_json TEXT NOT NULL,
        worktree_task_id TEXT,
        parent_task_id TEXT,
        error_json TEXT,
        logs_json TEXT NOT NULL DEFAULT '[]',
        summary TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        finished_at TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_agent_tasks_created
        ON agent_tasks(created_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_agent_tasks_status
        ON agent_tasks(status)
    """,
    """
    CREATE TABLE IF NOT EXISTS worktree_tasks (
        task_id TEXT PRIMARY KEY,
        branch_name TEXT NOT NULL,
        worktree_path TEXT NOT NULL,
        base_commit TEXT NOT NULL,
        head_commit TEXT,
        status TEXT NOT NULL CHECK (
            status IN (
                'running', 'diff_ready', 'merged', 'partial', 'rejected', 'aborted', 'failed'
            )
        ),
        target_files_json TEXT NOT NULL,
        hunks_json TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL,
        cleaned_at TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_worktree_tasks_status
        ON worktree_tasks(status, created_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS merge_history (
        commit_sha TEXT PRIMARY KEY,
        op_id TEXT NOT NULL UNIQUE,
        task_id TEXT NOT NULL,
        pre_merge_commit TEXT,
        base_commit TEXT NOT NULL,
        subject TEXT NOT NULL,
        target_files_json TEXT NOT NULL,
        hunk_ids_json TEXT NOT NULL,
        reverted INTEGER NOT NULL DEFAULT 0 CHECK (reverted IN (0, 1)),
        undo_commit_sha TEXT,
        created_at TEXT NOT NULL,
        reverted_at TEXT
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_merge_history_created
        ON merge_history(created_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS worktree_diff_comments (
        comment_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES worktree_tasks(task_id) ON DELETE CASCADE,
        hunk_id TEXT NOT NULL,
        comment TEXT NOT NULL,
        followup_task_id TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_worktree_diff_comments_task
        ON worktree_diff_comments(task_id, hunk_id, created_at)
    """,
)

_V2_M3_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS audit_annotations (
        annotation_id TEXT PRIMARY KEY,
        file_path TEXT NOT NULL,
        section_id TEXT,
        block_id TEXT NOT NULL,
        doc_sha256 TEXT NOT NULL,
        evidence_version_key TEXT NOT NULL,
        claim_key TEXT NOT NULL,
        target_text TEXT NOT NULL,
        context_before TEXT NOT NULL DEFAULT '',
        context_after TEXT NOT NULL DEFAULT '',
        char_start INTEGER NOT NULL CHECK (char_start >= 0),
        char_end INTEGER NOT NULL CHECK (char_end >= char_start),
        fact_fingerprint TEXT NOT NULL,
        recheck_recommended INTEGER NOT NULL DEFAULT 0 CHECK (recheck_recommended IN (0, 1)),
        kind TEXT NOT NULL CHECK (kind IN ('citation', 'metric', 'synthesis_risk')),
        status TEXT NOT NULL CHECK (status IN ('verified', 'warning', 'mismatch', 'risk')),
        summary TEXT NOT NULL,
        cite_key TEXT,
        physical_page INTEGER,
        pdf_sha256 TEXT,
        matched_pdf_excerpt TEXT,
        match_score REAL,
        page_image_url TEXT,
        page_image_cached INTEGER NOT NULL DEFAULT 0 CHECK (page_image_cached IN (0, 1)),
        highlight_boxes_json TEXT NOT NULL DEFAULT '[]',
        metric_ref_json TEXT,
        risk_detail_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_audit_annotations_file_doc
        ON audit_annotations(file_path, doc_sha256)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_audit_annotations_cite
        ON audit_annotations(cite_key, pdf_sha256)
    """,
    """
    CREATE TABLE IF NOT EXISTS review_annotations (
        annotation_id TEXT PRIMARY KEY,
        file_path TEXT NOT NULL,
        doc_sha256 TEXT NOT NULL,
        color TEXT NOT NULL CHECK (color IN ('yellow', 'blue', 'green', 'red', 'purple')),
        selected_text TEXT NOT NULL,
        context_before TEXT NOT NULL DEFAULT '',
        context_after TEXT NOT NULL DEFAULT '',
        char_start INTEGER NOT NULL CHECK (char_start >= 0),
        char_end INTEGER NOT NULL CHECK (char_end > char_start),
        comment TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('open', 'bundled', 'resolved', 'orphaned')),
        linked_task_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_annotations_file_status
        ON review_annotations(file_path, status, color)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_review_annotations_task
        ON review_annotations(linked_task_id)
    """,
)

_V2_M4_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS metrics_tables (
        table_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        source_filename TEXT,
        columns_json TEXT NOT NULL,
        rows_json TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_metrics_tables_updated
        ON metrics_tables(updated_at DESC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_metrics_tables_source
        ON metrics_tables(source_filename)
    """,
    """
    CREATE TABLE IF NOT EXISTS metrics_manifest_state (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        manifest_json TEXT NOT NULL,
        manifest_sha256 TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 1,
        pending_publish INTEGER NOT NULL DEFAULT 0 CHECK (pending_publish IN (0, 1)),
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS figures (
        fig_key TEXT PRIMARY KEY,
        file_path TEXT NOT NULL,
        original_filename TEXT NOT NULL,
        caption TEXT NOT NULL DEFAULT '',
        mime_type TEXT NOT NULL,
        width INTEGER,
        height INTEGER,
        dpi_x REAL,
        dpi_y REAL,
        file_size INTEGER NOT NULL,
        gallery_order INTEGER NOT NULL,
        ai_summary TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_figures_gallery_order
        ON figures(gallery_order ASC, created_at ASC)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_figures_file_path
        ON figures(file_path)
    """,
)

_WORKSPACE_MAINTENANCE_LOCKS: dict[Path, threading.RLock] = {}
_GLOBAL_LOCK = threading.Lock()


class DbMigrationError(PaperFlowError):
    """Structured error for SQLite v2 migration, backup, and rollback."""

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


@dataclass(frozen=True)
class DbMigrationResult:
    workspace: Path
    database_path: Path
    schema_version: str
    v2_schema_version: str | None
    already_upgraded: bool
    backup_path: Path | None
    meta_path: Path | None
    tables_created: tuple[str, ...]


@dataclass(frozen=True)
class DbDowngradeResult:
    workspace: Path
    database_path: Path
    schema_version: str
    v2_schema_version: str | None
    backup_path: Path
    archive_path: Path
    dropped_tables: tuple[str, ...]


@dataclass(frozen=True)
class DbRestoreResult:
    workspace: Path
    database_path: Path
    restored_from: Path
    damaged_backup_path: Path
    backup_at: str


def _workspace_lock(root: Path) -> threading.RLock:
    with _GLOBAL_LOCK:
        lock = _WORKSPACE_MAINTENANCE_LOCKS.get(root)
        if lock is None:
            lock = threading.RLock()
            _WORKSPACE_MAINTENANCE_LOCKS[root] = lock
        return lock


@contextmanager
def _maintenance_file_lock(root: Path) -> Iterator[None]:
    lock_dir = root / ".paperflow" / "cache"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / "db_maintenance.lock"
    handle = lock_path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise DbMigrationError(
                    "ERR_DB_MIGRATION_BUSY",
                    "另一个进程正在执行数据库维护或迁移操作。",
                    "请稍后重试，或关闭占用工作区数据库的其他 CLI/MCP 进程。",
                ) from exc
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise DbMigrationError(
                    "ERR_DB_MIGRATION_BUSY",
                    "另一个进程正在执行数据库维护或迁移操作。",
                    "请稍后重试，或关闭占用工作区数据库的其他 CLI/MCP 进程。",
                ) from exc
        try:
            yield
        finally:
            if sys.platform == "win32":
                import msvcrt

                handle.seek(0)
                with suppress(OSError):
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                with suppress(OSError):
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _journal_path(root: Path) -> Path:
    return root / ".paperflow" / "cache" / "db_migration_journal.json"


_ACTIVE_SCHEMA_UPGRADES_LOCK = threading.Lock()
_ACTIVE_SCHEMA_UPGRADES: dict[Path, threading.Event] = {}


@contextmanager
def _track_active_schema_upgrade(root: Path) -> Iterator[None]:
    key = root.resolve()
    done = threading.Event()
    with _ACTIVE_SCHEMA_UPGRADES_LOCK:
        prev = _ACTIVE_SCHEMA_UPGRADES.get(key)
        _ACTIVE_SCHEMA_UPGRADES[key] = done
    try:
        yield
    finally:
        done.set()
        with _ACTIVE_SCHEMA_UPGRADES_LOCK:
            if _ACTIVE_SCHEMA_UPGRADES.get(key) is done:
                if prev is not None:
                    _ACTIVE_SCHEMA_UPGRADES[key] = prev
                else:
                    _ACTIVE_SCHEMA_UPGRADES.pop(key, None)


def wait_for_active_schema_upgrade(workspace: Path, timeout: float = 0.5) -> bool:
    """Wait briefly for an in-process automatic schema upgrade to finish, if any.

    Returns ``False`` immediately when no in-process upgrade is registered
    (for example an external process lock or a leftover migration journal).
    """

    key = workspace.resolve()
    with _ACTIVE_SCHEMA_UPGRADES_LOCK:
        event = _ACTIVE_SCHEMA_UPGRADES.get(key)
    if event is None:
        return False
    return event.wait(timeout=timeout)


def database_maintenance_pending(workspace: Path) -> bool:
    if _journal_path(workspace).is_file():
        return True
    lock_path = workspace / ".paperflow" / "cache" / "db_maintenance.lock"
    if not lock_path.is_file():
        return False
    with _GLOBAL_LOCK:
        try:
            with _maintenance_file_lock(workspace):
                return False
        except DbMigrationError:
            return True


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        with tmp.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _read_meta(connection: sqlite3.Connection, key: str) -> str | None:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'system_meta'"
    ).fetchone()
    if row is None:
        return None
    found = connection.execute("SELECT value FROM system_meta WHERE key = ?", (key,)).fetchone()
    return str(found[0]) if found is not None else None


def _open_exclusive_maintenance_connection(db_path: Path) -> sqlite3.Connection:
    if not db_path.is_file():
        raise DbMigrationError(
            "ERR_WORKSPACE_NOT_INITIALIZED",
            f"Workspace database not found: {db_path}",
            "Run `pf init` first.",
        )
    conn = sqlite3.connect(
        f"{db_path.resolve().as_uri()}?mode=rw",
        timeout=0.5,
        isolation_level=None,
        uri=True,
    )
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 500")
        load_sqlite_vec(conn)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("COMMIT")
        conn.execute("PRAGMA busy_timeout = 5000")
    except sqlite3.OperationalError as exc:
        conn.close()
        raise DbMigrationError(
            "ERR_DB_MIGRATION_BUSY",
            f"无法获取数据库排他维护锁：{exc}",
            "请关闭占用的 CLI / MCP / Web 进程后重试。",
        ) from exc
    except BaseException:
        conn.close()
        raise
    return conn


def _table_names(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "AND name NOT LIKE '%_fts_%' AND name NOT LIKE '%_vec_%' "
        "ORDER BY name"
    ).fetchall()
    return [str(r[0]) for r in rows]


def _collect_table_counts(connection: sqlite3.Connection) -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in _table_names(connection):
        if name.endswith("_fts") or name.endswith("_vec"):
            # Query base / shadow row counts safely; virtual tables still support count(*)
            pass
        quoted = '"' + name.replace('"', '""') + '"'
        counts[name] = int(connection.execute(f"SELECT count(*) FROM {quoted}").fetchone()[0])
    return counts


def _checkpoint_wal_truncate(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        raise DbMigrationError(
            "ERR_DB_BACKUP_INVALID",
            "WAL checkpoint cannot run inside an active transaction.",
        )
    row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if row is None:
        raise DbMigrationError("ERR_DB_BACKUP_INVALID", "WAL checkpoint returned no result.")
    busy = int(row[0])
    if busy != 0:
        raise DbMigrationError(
            "ERR_DB_MIGRATION_BUSY",
            "仍有其他连接正在读取或写入 WAL 日志，无法完成一致性检查点。",
            "请关闭其他占用工作区数据库的进程后重试。",
        )


def _create_verified_backup(
    source_conn: sqlite3.Connection,
    backup_path: Path,
    meta_path: Path | None = None,
) -> dict[str, int]:
    _checkpoint_wal_truncate(source_conn)
    source_counts = _collect_table_counts(source_conn)
    source_schema_ver = _read_meta(source_conn, "schema_version")
    source_v2_ver = _read_meta(source_conn, "v2_schema_version")

    backup_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = backup_path.with_name(f"{backup_path.name}.{os.getpid()}.tmp")
    tmp_path.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(str(tmp_path), isolation_level=None)) as dst_conn:
            source_conn.backup(dst_conn)

        with closing(sqlite3.connect(str(tmp_path), isolation_level=None)) as verify_conn:
            load_sqlite_vec(verify_conn)
            verify_conn.row_factory = sqlite3.Row
            integrity = str(verify_conn.execute("PRAGMA integrity_check").fetchone()[0])
            if integrity.lower() != "ok":
                raise DbMigrationError(
                    "ERR_DB_BACKUP_INVALID",
                    f"Backup integrity check failed: {integrity}",
                    "Do not upgrade until the source database is healthy.",
                )
            backup_counts = _collect_table_counts(verify_conn)
            if backup_counts != source_counts:
                raise DbMigrationError(
                    "ERR_DB_BACKUP_INVALID",
                    "Backup table row counts do not match the source database.",
                    "Aborting upgrade to keep v1 database intact.",
                    details={"source": source_counts, "backup": backup_counts},
                )

        os.replace(tmp_path, backup_path)
        if meta_path is not None:
            _write_json_atomic(
                meta_path,
                {
                    "backup_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "schema_version": source_schema_ver,
                    "v2_schema_version": source_v2_ver,
                    "table_counts": source_counts,
                },
            )
    except DbMigrationError:
        tmp_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise DbMigrationError(
            "ERR_DB_BACKUP_INVALID",
            f"WAL backup verification failed: {exc}",
            "Upgrade aborted; the workspace database remains unchanged.",
        ) from exc
    return source_counts


def read_v2_schema_version(workspace: str | Path | None) -> str | None:
    root = resolve_workspace(workspace)
    db_path = database_path(root)
    if not db_path.is_file():
        return None
    with closing(connect_database(db_path, load_vector=False, must_exist=True)) as conn:
        return _read_meta(conn, "v2_schema_version")


_V2_REQUIRED_TABLES: dict[str, set[str]] = {
    V2_SCHEMA_VERSION_M2: set(V2_M2_TABLES),
    V2_SCHEMA_VERSION_M3: set(V2_M2_TABLES) | set(V2_M3_TABLES),
    V2_SCHEMA_VERSION_M4: set(V2_M2_TABLES) | set(V2_M3_TABLES) | set(V2_M4_TABLES),
}
_V2_ACCEPTED_VERSIONS: dict[str, set[str]] = {
    V2_SCHEMA_VERSION_M2: {V2_SCHEMA_VERSION_M2, V2_SCHEMA_VERSION_M3, V2_SCHEMA_VERSION_M4},
    V2_SCHEMA_VERSION_M3: {V2_SCHEMA_VERSION_M3, V2_SCHEMA_VERSION_M4},
    V2_SCHEMA_VERSION_M4: {V2_SCHEMA_VERSION_M4},
}
_V2_DDL_BY_VERSION: dict[str, tuple[str, ...]] = {
    V2_SCHEMA_VERSION_M2: _V2_M2_DDL,
    V2_SCHEMA_VERSION_M3: (*_V2_M2_DDL, *_V2_M3_DDL),
    V2_SCHEMA_VERSION_M4: (*_V2_M2_DDL, *_V2_M3_DDL, *_V2_M4_DDL),
}


def _existing_v2_schema(
    root: Path,
    db_path: Path,
    target_version: str,
) -> DbMigrationResult | None:
    if _journal_path(root).is_file():
        return None
    accepted = _V2_ACCEPTED_VERSIONS[target_version]
    required = _V2_REQUIRED_TABLES[target_version]
    with closing(connect_database(db_path, load_vector=False, must_exist=True)) as conn:
        v1_ver = _read_meta(conn, "schema_version")
        v2_ver = _read_meta(conn, "v2_schema_version")
        if (
            v1_ver == SCHEMA_VERSION
            and v2_ver in accepted
            and required.issubset(_table_names(conn))
        ):
            return DbMigrationResult(
                workspace=root,
                database_path=db_path,
                schema_version=SCHEMA_VERSION,
                v2_schema_version=v2_ver,
                already_upgraded=True,
                backup_path=None,
                meta_path=None,
                tables_created=(),
            )
    return None


def _ensure_v2_schema(
    workspace: str | Path | None,
    *,
    target_version: str,
    quiesce_fn: Callable[[], int] | None = None,
    stage2_hook: Callable[[sqlite3.Connection], None] | None = None,
    post_commit_hook: Callable[[sqlite3.Connection], None] | None = None,
) -> DbMigrationResult:
    root = resolve_workspace(workspace)
    db_path = database_path(root)
    if not db_path.is_file():
        raise DbMigrationError(
            "ERR_WORKSPACE_NOT_INITIALIZED",
            f"Workspace database not found: {db_path}",
            "Run `pf init` first.",
        )

    accepted = _V2_ACCEPTED_VERSIONS[target_version]
    required_tables = _V2_REQUIRED_TABLES[target_version]
    ddl_statements = _V2_DDL_BY_VERSION[target_version]
    journal = _journal_path(root)

    if (
        quiesce_fn is None
        and (existing := _existing_v2_schema(root, db_path, target_version)) is not None
    ):
        return existing

    with _workspace_lock(root), _track_active_schema_upgrade(root), _maintenance_file_lock(root):
        if quiesce_fn is not None and quiesce_fn() > 0:
            raise DbMigrationError(
                "ERR_DB_MIGRATION_BUSY",
                "仍有活跃写入或后台任务正在执行，暂时无法升级数据库。",
                "等待正在执行的任务完成后重试。",
            )

        with closing(_open_exclusive_maintenance_connection(db_path)) as conn:
            v1_ver = _read_meta(conn, "schema_version")
            if v1_ver != SCHEMA_VERSION:
                raise DatabaseError(
                    f"Unsupported v1 schema_version={v1_ver!r}; expected {SCHEMA_VERSION!r}."
                )
            v2_ver = _read_meta(conn, "v2_schema_version")
            existing_tables = set(_table_names(conn))
            if v2_ver in accepted and required_tables.issubset(existing_tables):
                if journal.is_file():
                    integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
                    if integrity.lower() != "ok":
                        raise DbMigrationError("ERR_DB_BACKUP_INVALID", integrity)
                    _checkpoint_wal_truncate(conn)
                    journal.unlink(missing_ok=True)
                return DbMigrationResult(
                    workspace=root,
                    database_path=db_path,
                    schema_version=SCHEMA_VERSION,
                    v2_schema_version=v2_ver,
                    already_upgraded=True,
                    backup_path=None,
                    meta_path=None,
                    tables_created=(),
                )

            # Stage 1: WAL-consistent backup & verification
            bak_label = f"v{v2_ver}" if v2_ver else "v1"
            bak_path = root / ".paperflow" / f"state.sqlite.{bak_label}.bak"
            meta_path = root / ".paperflow" / f"state.sqlite.{bak_label}.meta.json"
            _create_verified_backup(conn, bak_path, meta_path)

            # Stage 2: Pure incremental DDL & atomic publish
            _write_json_atomic(
                journal,
                {
                    "phase": "stage2_ddl",
                    "from_v2_version": v2_ver,
                    "to_v2_version": target_version,
                    "backup_path": str(bak_path),
                    "started_at": datetime.now(UTC).isoformat(timespec="seconds"),
                },
            )
            created: list[str] = []
            conn.execute("BEGIN IMMEDIATE")
            try:
                before_tables = set(_table_names(conn))
                for stmt in ddl_statements:
                    conn.execute(stmt)
                if stage2_hook is not None:
                    stage2_hook(conn)
                conn.execute(
                    "INSERT INTO system_meta(key, value, updated_at) "
                    "VALUES ('v2_schema_version', ?, datetime('now')) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "value = excluded.value, updated_at = datetime('now')",
                    (target_version,),
                )
                if _read_meta(conn, "schema_version") != SCHEMA_VERSION:
                    raise DbMigrationError(
                        "ERR_DB_BACKUP_INVALID",
                        "v1 schema_version changed unexpectedly during migration.",
                    )
                if _read_meta(conn, "v2_schema_version") != target_version:
                    raise DbMigrationError(
                        "ERR_DB_BACKUP_INVALID",
                        "Failed to set v2_schema_version inside migration transaction.",
                    )
                after_tables = set(_table_names(conn))
                if not required_tables.issubset(after_tables):
                    raise DbMigrationError(
                        "ERR_DB_BACKUP_INVALID",
                        f"Missing M{target_version} tables after DDL execution.",
                    )
                created = sorted(after_tables - before_tables)
                integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
                if integrity.lower() != "ok":
                    raise DbMigrationError(
                        "ERR_DB_BACKUP_INVALID",
                        f"Post-DDL integrity check failed: {integrity}",
                    )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                journal.unlink(missing_ok=True)
                raise

            # Post-commit validation & checkpoint under exclusive lock
            _write_json_atomic(
                journal,
                {
                    "phase": "post_commit_verify",
                    "from_v2_version": v2_ver,
                    "to_v2_version": target_version,
                    "backup_path": str(bak_path),
                    "committed_at": datetime.now(UTC).isoformat(timespec="seconds"),
                },
            )
            if post_commit_hook is not None:
                post_commit_hook(conn)
            post_integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            if post_integrity.lower() != "ok" or not required_tables.issubset(
                set(_table_names(conn))
            ):
                raise DbMigrationError(
                    "ERR_DB_BACKUP_INVALID",
                    "Post-commit verification failed; preserving current database state.",
                    details={"backup_path": str(bak_path)},
                )
            _checkpoint_wal_truncate(conn)
            journal.unlink(missing_ok=True)

            return DbMigrationResult(
                workspace=root,
                database_path=db_path,
                schema_version=SCHEMA_VERSION,
                v2_schema_version=target_version,
                already_upgraded=False,
                backup_path=bak_path,
                meta_path=meta_path,
                tables_created=tuple(created),
            )


def ensure_v2_m2_schema(
    workspace: str | Path | None,
    *,
    quiesce_fn: Callable[[], int] | None = None,
    stage2_hook: Callable[[sqlite3.Connection], None] | None = None,
    post_commit_hook: Callable[[sqlite3.Connection], None] | None = None,
) -> DbMigrationResult:
    """Idempotently migrate workspace SQLite to v2 M2 (``v2_schema_version='2'``)."""

    return _ensure_v2_schema(
        workspace,
        target_version=V2_SCHEMA_VERSION_M2,
        quiesce_fn=quiesce_fn,
        stage2_hook=stage2_hook,
        post_commit_hook=post_commit_hook,
    )


def ensure_v2_m3_schema(
    workspace: str | Path | None,
    *,
    quiesce_fn: Callable[[], int] | None = None,
    stage2_hook: Callable[[sqlite3.Connection], None] | None = None,
    post_commit_hook: Callable[[sqlite3.Connection], None] | None = None,
) -> DbMigrationResult:
    """Idempotently migrate workspace SQLite to v2 M3 (``v2_schema_version='3'``)."""

    return _ensure_v2_schema(
        workspace,
        target_version=V2_SCHEMA_VERSION_M3,
        quiesce_fn=quiesce_fn,
        stage2_hook=stage2_hook,
        post_commit_hook=post_commit_hook,
    )


def ensure_v2_m4_schema(
    workspace: str | Path | None,
    *,
    quiesce_fn: Callable[[], int] | None = None,
    stage2_hook: Callable[[sqlite3.Connection], None] | None = None,
    post_commit_hook: Callable[[sqlite3.Connection], None] | None = None,
) -> DbMigrationResult:
    """Idempotently migrate workspace SQLite to v2 M4 (``v2_schema_version='4'``)."""

    return _ensure_v2_schema(
        workspace,
        target_version=V2_SCHEMA_VERSION_M4,
        quiesce_fn=quiesce_fn,
        stage2_hook=stage2_hook,
        post_commit_hook=post_commit_hook,
    )


def recover_interrupted_db_migration(workspace: str | Path | None) -> bool:
    """Recover cleanly if a previous migration was interrupted mid-flight."""

    root = resolve_workspace(workspace)
    journal = _journal_path(root)
    if not journal.is_file():
        return False
    db_path = database_path(root)
    if not db_path.is_file():
        journal.unlink(missing_ok=True)
        return False

    target_ver = V2_SCHEMA_VERSION_M2
    with suppress(OSError, json.JSONDecodeError):
        data = json.loads(journal.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            to_ver = data.get("to_v2_version")
            if to_ver in _V2_REQUIRED_TABLES:
                target_ver = str(to_ver)

    with _workspace_lock(root), _track_active_schema_upgrade(root):
        with (
            _maintenance_file_lock(root),
            closing(_open_exclusive_maintenance_connection(db_path)) as conn,
        ):
            v2_ver = _read_meta(conn, "v2_schema_version")
            tables = set(_table_names(conn))
            integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
            required = _V2_REQUIRED_TABLES[target_ver]
            if v2_ver == target_ver and required.issubset(tables) and integrity.lower() == "ok":
                _checkpoint_wal_truncate(conn)
                journal.unlink(missing_ok=True)
                return True
        # The migration entry points acquire the OS maintenance lock themselves.
        _ensure_v2_schema(root, target_version=target_ver)
        return True


def downgrade_v2_to_v1(
    workspace: str | Path | None,
    *,
    to_version: int = 1,
    quiesce_fn: Callable[[], int] | None = None,
) -> DbDowngradeResult:
    """Losslessly downgrade v2 tables to an archive while keeping all v1 business records."""

    if to_version != 1:
        raise DbMigrationError(
            "ERR_REQUEST_INVALID",
            f"Unsupported downgrade target version: {to_version}. Only --to 1 is supported.",
        )
    root = resolve_workspace(workspace)
    db_path = database_path(root)
    if not db_path.is_file():
        raise DbMigrationError(
            "ERR_WORKSPACE_NOT_INITIALIZED",
            f"Workspace database not found: {db_path}",
            "Run `pf init` first.",
        )

    with _workspace_lock(root), _track_active_schema_upgrade(root), _maintenance_file_lock(root):
        if quiesce_fn is not None and quiesce_fn() > 0:
            raise DbMigrationError(
                "ERR_DB_MIGRATION_BUSY",
                "仍有活跃写入或后台任务正在执行，暂时无法执行降级。",
                "等待活跃操作结束后重试。",
            )

        with closing(_open_exclusive_maintenance_connection(db_path)) as conn:
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            pre_rollback_bak = root / ".paperflow" / "state.sqlite.pre_rollback.v2.bak"
            pre_rollback_meta = root / ".paperflow" / "state.sqlite.pre_rollback.v2.meta.json"
            _create_verified_backup(conn, pre_rollback_bak, pre_rollback_meta)

            archive_dir = root / ".paperflow" / "archive"
            archive_dir.mkdir(parents=True, exist_ok=True)
            archive_path = archive_dir / f"v2_export_{stamp}.json"

            all_v2_tables = V2_M2_TABLES + V2_M3_TABLES + V2_M4_TABLES + ("task_instances",)
            existing = set(_table_names(conn))
            exported_tables: dict[str, list[dict[str, Any]]] = {}
            for tbl in all_v2_tables:
                if tbl in existing:
                    rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
                    exported_tables[tbl] = [dict(row) for row in rows]
                else:
                    exported_tables[tbl] = []

            derived_artifacts: dict[str, Any] = {}
            results_manifest_path = root / ".paperflow" / "results_manifest.json"
            if results_manifest_path.is_file():
                with suppress(OSError):
                    derived_artifacts["results_manifest_json"] = results_manifest_path.read_text(
                        encoding="utf-8"
                    )

            _write_json_atomic(
                archive_path,
                {
                    "archived_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "schema_version": _read_meta(conn, "schema_version"),
                    "v2_schema_version": _read_meta(conn, "v2_schema_version"),
                    "tables": exported_tables,
                    "derived_artifacts": derived_artifacts,
                },
            )

            dropped: list[str] = []
            conn.execute("BEGIN IMMEDIATE")
            try:
                for tbl in reversed(all_v2_tables):
                    if tbl in existing:
                        conn.execute(f"DROP TABLE IF EXISTS {tbl}")
                        dropped.append(tbl)
                conn.execute("DELETE FROM system_meta WHERE key = 'v2_schema_version'")
                if _read_meta(conn, "schema_version") != SCHEMA_VERSION:
                    raise DbMigrationError(
                        "ERR_DB_BACKUP_INVALID",
                        "v1 schema_version missing after downgrade.",
                    )
                integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
                if integrity.lower() != "ok":
                    raise DbMigrationError(
                        "ERR_DB_BACKUP_INVALID",
                        f"Integrity check failed during downgrade: {integrity}",
                    )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

            results_manifest_path.unlink(missing_ok=True)
            _checkpoint_wal_truncate(conn)
            _journal_path(root).unlink(missing_ok=True)
            return DbDowngradeResult(
                workspace=root,
                database_path=db_path,
                schema_version=SCHEMA_VERSION,
                v2_schema_version=None,
                backup_path=pre_rollback_bak,
                archive_path=archive_path,
                dropped_tables=tuple(dropped),
            )


def restore_v1_backup(
    workspace: str | Path | None,
    *,
    confirm: str,
) -> DbRestoreResult:
    """Extreme recovery path: restore ``.v1.bak`` only with explicit confirmation."""

    if confirm != "RESTORE_V1_BACKUP":
        raise DbMigrationError(
            "ERR_REQUEST_INVALID",
            "Restoring .v1.bak discards post-upgrade SQLite records and requires confirmation.",
            "Pass --confirm-data-loss RESTORE_V1_BACKUP to confirm.",
        )
    root = resolve_workspace(workspace)
    db_path = database_path(root)
    bak_path = root / ".paperflow" / "state.sqlite.v1.bak"
    meta_path = root / ".paperflow" / "state.sqlite.v1.meta.json"
    if not bak_path.is_file() or not meta_path.is_file():
        raise DbMigrationError(
            "ERR_DB_BACKUP_INVALID",
            "Missing .paperflow/state.sqlite.v1.bak or metadata file.",
        )

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    backup_at = str(meta.get("backup_at") or "")
    # Verify backup integrity before touching main DB
    with closing(sqlite3.connect(str(bak_path), isolation_level=None)) as check_conn:
        load_sqlite_vec(check_conn)
        integrity = str(check_conn.execute("PRAGMA integrity_check").fetchone()[0])
        if integrity.lower() != "ok":
            raise DbMigrationError(
                "ERR_DB_BACKUP_INVALID",
                f"v1 backup failed integrity check: {integrity}",
            )

    with _workspace_lock(root), _maintenance_file_lock(root):
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        damaged_bak = root / ".paperflow" / f"state.sqlite.pre_restore.{stamp}.bak"
        restored_online = False
        if db_path.is_file():
            try:
                excl_conn = _open_exclusive_maintenance_connection(db_path)
            except sqlite3.DatabaseError as exc:
                if exc.sqlite_errorcode not in {sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT}:
                    raise
            else:
                with closing(excl_conn):
                    _create_verified_backup(excl_conn, damaged_bak)
                    with closing(sqlite3.connect(str(bak_path), isolation_level=None)) as source:
                        source.backup(excl_conn)
                    _checkpoint_wal_truncate(excl_conn)
                    restored_online = True

        if not restored_online:
            if db_path.is_file():
                shutil.copy2(db_path, damaged_bak)
            tmp_restore = db_path.with_name(f"{db_path.name}.restore.{os.getpid()}.tmp")
            archived_sidecars: list[tuple[Path, Path]] = []
            try:
                shutil.copy2(bak_path, tmp_restore)
                for suffix in ("-wal", "-shm"):
                    side = Path(str(db_path) + suffix)
                    if side.is_file():
                        archive = Path(str(damaged_bak) + suffix)
                        os.replace(side, archive)
                        archived_sidecars.append((side, archive))
                os.replace(tmp_restore, db_path)
            except OSError:
                for side, archive in archived_sidecars:
                    if not side.exists():
                        shutil.copy2(archive, side)
                raise
            finally:
                tmp_restore.unlink(missing_ok=True)
        _journal_path(root).unlink(missing_ok=True)
        return DbRestoreResult(
            workspace=root,
            database_path=db_path,
            restored_from=bak_path,
            damaged_backup_path=damaged_bak,
            backup_at=backup_at,
        )


__all__ = [
    "V2_M2_TABLES",
    "V2_M3_TABLES",
    "V2_M4_TABLES",
    "V2_SCHEMA_VERSION_M2",
    "V2_SCHEMA_VERSION_M3",
    "V2_SCHEMA_VERSION_M4",
    "DbDowngradeResult",
    "DbMigrationError",
    "DbMigrationResult",
    "DbRestoreResult",
    "downgrade_v2_to_v1",
    "ensure_v2_m2_schema",
    "ensure_v2_m3_schema",
    "ensure_v2_m4_schema",
    "read_v2_schema_version",
    "recover_interrupted_db_migration",
    "restore_v1_backup",
    "wait_for_active_schema_upgrade",
]
