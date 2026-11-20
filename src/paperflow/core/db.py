"""SQLite workspace storage for PaperFlow.

This module owns the connection setup and the A1 schema.  It deliberately does
not implement literature import, indexing or verification; later modules add
their behaviour on top of these tables.  The only extension ever loaded here is
``sqlite-vec`` and the permission to load extensions is revoked in a ``finally``
block on both success and failure.
"""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import sqlite_vec  # type: ignore[import-untyped]

SCHEMA_VERSION = "1"
PAPERFLOW_DIR = ".paperflow"
DATABASE_FILENAME = "state.sqlite"
CACHE_DIR = "cache"
PAGE_CACHE_DIR = Path(CACHE_DIR) / "pages"
DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
DEFAULT_EMBEDDING_DIM = 384

WORKSPACE_DIRECTORIES: tuple[str, ...] = (
    PAPERFLOW_DIR,
    "refs",
    "artifacts",
    "prewrite",
    "draft_md",
    "submissions",
    "rebuttal",
    str(Path(PAPERFLOW_DIR) / CACHE_DIR / "pages"),
)

REQUIRED_TABLES: tuple[str, ...] = (
    "system_meta",
    "references_meta",
    "ref_pages",
    "ref_chunks",
    "ref_chunks_fts",
    "ref_chunks_vec",
    "slot_audits",
    "evidence_cards",
)

_CORE_SCHEMA: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS system_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS references_meta (
        cite_key TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        authors_json TEXT NOT NULL,
        year INTEGER,
        venue TEXT,
        doi TEXT,
        bibtex_raw TEXT NOT NULL,
        pdf_path TEXT,
        pdf_sha256 TEXT,
        page_count INTEGER DEFAULT 0,
        parser_engine TEXT DEFAULT 'pymupdf',
        indexed_at TEXT,
        UNIQUE(cite_key)
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_refs_sha256 ON references_meta(pdf_sha256)
    """,
    """
    CREATE TABLE IF NOT EXISTS ref_pages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cite_key TEXT NOT NULL REFERENCES references_meta(cite_key) ON DELETE CASCADE,
        pdf_sha256 TEXT NOT NULL,
        page_num INTEGER NOT NULL,
        raw_text TEXT NOT NULL,
        normalized_text TEXT NOT NULL,
        image_cache_path TEXT,
        UNIQUE(cite_key, page_num)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS ref_chunks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cite_key TEXT NOT NULL REFERENCES references_meta(cite_key) ON DELETE CASCADE,
        page_num INTEGER NOT NULL,
        chunk_index INTEGER NOT NULL,
        section_hint TEXT DEFAULT '',
        content TEXT NOT NULL,
        char_start INTEGER NOT NULL,
        char_end INTEGER NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_chunks_cite_page ON ref_chunks(cite_key, page_num)
    """,
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS ref_chunks_fts USING fts5(
        content,
        cite_key UNINDEXED,
        page_num UNINDEXED,
        content='ref_chunks',
        content_rowid='id',
        tokenize='trigram'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS slot_audits (
        audit_id TEXT PRIMARY KEY,
        slot_id TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('in_progress', 'passed', 'failed')),
        total_cards INTEGER NOT NULL DEFAULT 0,
        green_count INTEGER NOT NULL DEFAULT 0,
        yellow_count INTEGER NOT NULL DEFAULT 0,
        red_count INTEGER NOT NULL DEFAULT 0,
        orange_count INTEGER NOT NULL DEFAULT 0,
        missing_citations_json TEXT DEFAULT '[]',
        unauthorized_citations_json TEXT DEFAULT '[]',
        failure_reasons_json TEXT DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT (datetime('now')),
        finalized_at TEXT
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_audit_version
        ON slot_audits(slot_id, content_hash)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_slot_audits_lookup
        ON slot_audits(slot_id, content_hash)
    """,
    """
    CREATE TABLE IF NOT EXISTS evidence_cards (
        card_id TEXT PRIMARY KEY,
        audit_id TEXT NOT NULL REFERENCES slot_audits(audit_id) ON DELETE CASCADE,
        slot_id TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        basis_type TEXT NOT NULL CHECK (basis_type IN ('literature', 'artifact', 'synthesis')),
        status TEXT NOT NULL CHECK (status IN ('green', 'yellow', 'red', 'orange')),
        error_category TEXT NOT NULL CHECK (
            error_category IN (
                'numeric', 'polarity', 'causality', 'target',
                'scope', 'definition', 'synthesis_risk', 'none'
            )
        ),
        claim_text TEXT NOT NULL,
        claim_judgment_json TEXT NOT NULL,
        quote_match_json TEXT,
        artifact_ref_json TEXT,
        synthesis_target_json TEXT,
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_cards_audit ON evidence_cards(audit_id)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_cards_slot_hash
        ON evidence_cards(slot_id, content_hash)
    """,
)


class PaperFlowError(RuntimeError):
    """Base class for user-facing PaperFlow errors."""


class WorkspaceError(PaperFlowError):
    """The workspace path cannot be used."""


class DatabaseError(PaperFlowError):
    """The SQLite database cannot be opened or is structurally unsupported."""


class SqliteVecUnavailable(DatabaseError):
    """sqlite-vec could not be loaded or is not usable."""


@dataclass(frozen=True)
class SchemaInfo:
    embedding_model: str
    embedding_dim: int
    schema_version: str


@dataclass(frozen=True)
class InitResult:
    workspace: Path
    database_path: Path
    already_initialized: bool
    embedding_model: str
    embedding_dim: int


@dataclass(frozen=True)
class WorkspaceInfo:
    workspace: Path
    database_path: Path
    database_exists: bool
    schema_version: str | None
    embedding_model: str | None
    embedding_dim: int | None
    journal_mode: str | None
    integrity: str | None
    tables: tuple[str, ...]


def resolve_workspace(path: str | Path | None = None) -> Path:
    """Resolve a workspace option without requiring the directory to exist."""

    if path is None:
        return Path.cwd().resolve()
    return Path(path).expanduser().resolve()


def database_path(workspace: Path) -> Path:
    return workspace / PAPERFLOW_DIR / DATABASE_FILENAME


def connect_database(
    database: str | Path,
    *,
    load_vector: bool = True,
) -> sqlite3.Connection:
    """Open a configured connection, loading sqlite-vec when requested.

    Extension loading is enabled only around ``sqlite_vec.load`` and is disabled
    in a ``finally`` block, so a failed load never leaves the connection able to
    load further extensions.
    """

    target = str(database)
    if target != ":memory:":
        target = str(Path(database))
    connection = sqlite3.connect(target, timeout=5.0, isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        if load_vector:
            load_sqlite_vec(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def load_sqlite_vec(connection: sqlite3.Connection) -> None:
    """Load sqlite-vec and always revoke the extension-loading permission."""

    try:
        connection.enable_load_extension(True)
    except sqlite3.Error as exc:  # pragma: no cover - depends on the Python build
        raise SqliteVecUnavailable(
            "This Python build does not support loading SQLite extensions. "
            "Use the official python.org Windows build or another build with "
            "enable_load_extension support."
        ) from exc

    load_error: Exception | None = None
    disable_error: Exception | None = None
    try:
        sqlite_vec.load(connection)
    except Exception as exc:
        load_error = exc
    finally:
        try:
            connection.enable_load_extension(False)
        except Exception as exc:  # pragma: no cover - interpreter-level failure
            disable_error = exc

    if disable_error is not None:  # pragma: no cover - interpreter-level failure
        raise SqliteVecUnavailable(
            "sqlite-vec loaded, but the extension-loading permission could not be "
            "disabled. Stop and fix the Python/SQLite build before using this workspace."
        ) from disable_error
    if load_error is not None:
        raise SqliteVecUnavailable(
            "sqlite-vec could not be loaded. Reinstall the project with "
            "`uv sync` and verify the sqlite-vec wheel matches this platform."
        ) from load_error


def extension_loading_disabled(connection: sqlite3.Connection) -> bool:
    """Probe whether the connection still permits loading a new extension.

    A denied load surfaces as ``not authorized``.  Any other error (including a
    successful load) means the permission was not revoked as required.
    """

    try:
        connection.load_extension(sqlite_vec.loadable_path())
    except sqlite3.OperationalError as exc:
        return "not authorized" in str(exc).lower()
    except sqlite3.Error:
        return False
    return False


def ensure_schema(
    connection: sqlite3.Connection,
    *,
    embedding_dim: int | None = None,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
) -> SchemaInfo:
    """Create the A1 schema if needed and preserve all existing metadata."""

    if embedding_dim is not None and not (1 <= embedding_dim <= 65_536):
        raise DatabaseError("embedding_dim must be between 1 and 65536")

    existing_version = _read_meta(connection, "schema_version")
    if existing_version is not None and existing_version != SCHEMA_VERSION:
        raise DatabaseError(
            f"Workspace uses schema version {existing_version!r}, but this build "
            f"supports {SCHEMA_VERSION!r}. Upgrade PaperFlow or use a matching workspace."
        )

    dimension = (
        embedding_dim
        if embedding_dim is not None
        else _existing_embedding_dim(connection) or DEFAULT_EMBEDDING_DIM
    )
    model = _read_meta(connection, "embedding_model") or embedding_model

    vector_sql = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS ref_chunks_vec USING vec0("
        "chunk_id INTEGER PRIMARY KEY, "
        f"embedding float[{dimension}] distance_metric=cosine)"
    )

    try:
        connection.execute("BEGIN IMMEDIATE")
        for statement in _CORE_SCHEMA:
            connection.execute(statement)
        connection.execute(vector_sql)
        _set_meta_if_absent(connection, "schema_version", SCHEMA_VERSION)
        _set_meta_if_absent(connection, "embedding_model", model)
        _set_meta_if_absent(connection, "embedding_dim", str(dimension))
        _set_meta_if_absent(
            connection,
            "initialized_at",
            datetime.now(UTC).isoformat(timespec="seconds"),
        )
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise

    return SchemaInfo(
        embedding_model=_read_meta(connection, "embedding_model") or model,
        embedding_dim=_existing_embedding_dim(connection) or dimension,
        schema_version=_read_meta(connection, "schema_version") or SCHEMA_VERSION,
    )


def init_workspace(workspace: str | Path | None = None) -> InitResult:
    """Create workspace directories and the SQLite database idempotently."""

    root = resolve_workspace(workspace)
    if root.exists() and not root.is_dir():
        raise WorkspaceError(f"Workspace path is not a directory: {root}")

    try:
        root.mkdir(parents=True, exist_ok=True)
        for relative in WORKSPACE_DIRECTORIES:
            (root / relative).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise WorkspaceError(f"Could not create workspace directories at {root}: {exc}") from exc

    db_path = database_path(root)
    if db_path.exists() and not db_path.is_file():
        raise WorkspaceError(f"Database path is not a file: {db_path}")

    already_initialized = False
    try:
        with closing(connect_database(db_path)) as connection:
            already_initialized = _read_meta(connection, "schema_version") == SCHEMA_VERSION
            schema = ensure_schema(connection)
    except sqlite3.Error as exc:
        raise DatabaseError(f"Could not initialize database at {db_path}: {exc}") from exc

    return InitResult(
        workspace=root,
        database_path=db_path,
        already_initialized=already_initialized,
        embedding_model=schema.embedding_model,
        embedding_dim=schema.embedding_dim,
    )


def inspect_workspace(workspace: str | Path | None = None) -> WorkspaceInfo:
    """Read persisted workspace state without changing journal mode or schema."""

    root = resolve_workspace(workspace)
    db_path = database_path(root)
    if not db_path.is_file():
        return WorkspaceInfo(
            workspace=root,
            database_path=db_path,
            database_exists=False,
            schema_version=None,
            embedding_model=None,
            embedding_dim=None,
            journal_mode=None,
            integrity=None,
            tables=(),
        )

    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(str(db_path), timeout=5.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        journal_row = connection.execute("PRAGMA journal_mode").fetchone()
        integrity_row = connection.execute("PRAGMA integrity_check").fetchone()
        tables = tuple(
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            ).fetchall()
        )
        return WorkspaceInfo(
            workspace=root,
            database_path=db_path,
            database_exists=True,
            schema_version=_read_meta(connection, "schema_version"),
            embedding_model=_read_meta(connection, "embedding_model"),
            embedding_dim=_existing_embedding_dim(connection),
            journal_mode=str(journal_row[0]) if journal_row is not None else None,
            integrity=str(integrity_row[0]) if integrity_row is not None else None,
            tables=tables,
        )
    except sqlite3.Error as exc:
        raise DatabaseError(f"Could not inspect database at {db_path}: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()


def _read_meta(connection: sqlite3.Connection, key: str) -> str | None:
    if not _table_exists(connection, "system_meta"):
        return None
    row = connection.execute("SELECT value FROM system_meta WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row is not None else None


def _set_meta_if_absent(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        "INSERT OR IGNORE INTO system_meta(key, value) VALUES (?, ?)",
        (key, value),
    )


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?",
        (table,),
    ).fetchone()
    return row is not None


def _existing_embedding_dim(connection: sqlite3.Connection) -> int | None:
    raw = _read_meta(connection, "embedding_dim")
    if raw is not None:
        try:
            value = int(raw)
        except ValueError:
            return None
        return value if value > 0 else None

    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ref_chunks_vec'"
    ).fetchone()
    if row is None or row[0] is None:
        return None
    match = re.search(r"float\[(\d+)\]", str(row[0]))
    return int(match.group(1)) if match else None


__all__ = [
    "DEFAULT_EMBEDDING_DIM",
    "DEFAULT_EMBEDDING_MODEL",
    "REQUIRED_TABLES",
    "SCHEMA_VERSION",
    "DatabaseError",
    "InitResult",
    "PaperFlowError",
    "SchemaInfo",
    "SqliteVecUnavailable",
    "WorkspaceError",
    "WorkspaceInfo",
    "connect_database",
    "database_path",
    "ensure_schema",
    "extension_loading_disabled",
    "init_workspace",
    "inspect_workspace",
    "load_sqlite_vec",
    "resolve_workspace",
]
