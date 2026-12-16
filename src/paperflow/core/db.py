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
    str(Path("refs") / "pdfs"),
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

_REBUTTAL_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS rebuttal_rounds (
        round_id TEXT NOT NULL PRIMARY KEY,
        display_name TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rebuttal_items (
        item_id TEXT NOT NULL PRIMARY KEY,
        round_id TEXT NOT NULL REFERENCES rebuttal_rounds(round_id),
        reviewer TEXT NOT NULL,
        reviewer_order INTEGER NOT NULL CHECK (reviewer_order >= 1),
        comment TEXT NOT NULL,
        reply TEXT NOT NULL,
        treatment TEXT NOT NULL CHECK (treatment IN ('manuscript_change', 'explain_only')),
        status TEXT NOT NULL CHECK (status IN ('pending', 'drafting', 'completed')),
        anchors_json TEXT NOT NULL,
        version INTEGER NOT NULL CHECK (version >= 1),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_rebuttal_items_reviewer_order
        ON rebuttal_items(round_id, reviewer, reviewer_order)
    """,
    """
    CREATE TABLE IF NOT EXISTS rebuttal_item_history (
        item_id TEXT NOT NULL REFERENCES rebuttal_items(item_id),
        version INTEGER NOT NULL CHECK (version >= 1),
        changed_at TEXT NOT NULL,
        snapshot_json TEXT NOT NULL,
        PRIMARY KEY (item_id, version)
    )
    """,
)

_REBUTTAL_R3_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS anchor_locations (
        location_id TEXT NOT NULL PRIMARY KEY,
        location_version INTEGER NOT NULL CHECK (location_version >= 1),
        round_id TEXT NOT NULL REFERENCES rebuttal_rounds(round_id),
        item_id TEXT NOT NULL REFERENCES rebuttal_items(item_id),
        item_version INTEGER NOT NULL CHECK (item_version >= 1),
        anchor_id TEXT NOT NULL,
        anchor_fingerprint TEXT NOT NULL,
        run_id TEXT NOT NULL,
        revised_commit TEXT NOT NULL,
        revised_pdf_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK (
            status IN ('verified_line', 'page_only', 'ambiguous', 'unresolved')
        ),
        source TEXT NOT NULL CHECK (source IN ('auto', 'manual')),
        page_only_approved INTEGER NOT NULL DEFAULT 0 CHECK (page_only_approved IN (0, 1)),
        manual_note TEXT,
        selected_candidate_index INTEGER,
        reviewed_at TEXT,
        tex_path TEXT NOT NULL,
        tex_line_start INTEGER,
        tex_line_end INTEGER,
        pdf_page_start INTEGER,
        pdf_page_end INTEGER,
        printed_line_start INTEGER,
        printed_line_end INTEGER,
        diagnostic_code TEXT NOT NULL DEFAULT '',
        diagnostic_message TEXT NOT NULL DEFAULT '',
        matched_pdf_excerpt TEXT NOT NULL DEFAULT '',
        record_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_anchor_locations_anchor_ver
        ON anchor_locations(anchor_id, location_version)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_anchor_locations_round_run
        ON anchor_locations(round_id, run_id, anchor_id)
    """,
    """
    CREATE TABLE IF NOT EXISTS letter_exports (
        export_id TEXT NOT NULL PRIMARY KEY,
        round_id TEXT NOT NULL REFERENCES rebuttal_rounds(round_id),
        mode TEXT NOT NULL CHECK (mode IN ('draft', 'final')),
        run_id TEXT,
        output_path TEXT NOT NULL,
        markdown_sha256 TEXT NOT NULL,
        record_json TEXT NOT NULL,
        exported_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_letter_exports_round
        ON letter_exports(round_id, exported_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS ai_rebuttal_drafts (
        draft_id TEXT NOT NULL PRIMARY KEY,
        task_id TEXT NOT NULL UNIQUE,
        round_id TEXT,
        item_id TEXT,
        mode TEXT NOT NULL CHECK (mode IN ('item', 'standalone')),
        status TEXT NOT NULL CHECK (status IN ('unlinked', 'linked', 'conflict_preserved')),
        draft_path TEXT NOT NULL,
        content TEXT NOT NULL,
        content_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_ai_rebuttal_drafts_created
        ON ai_rebuttal_drafts(created_at DESC)
    """,
)

WORD_PROPOSAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS word_proposals (
    proposal_id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL UNIQUE,
    import_id TEXT NOT NULL,
    docx_path TEXT NOT NULL,
    baseline_path TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('comment', 'insert', 'delete', 'replace')),
    author TEXT,
    occurred_at TEXT,
    anchor_text TEXT NOT NULL DEFAULT '',
    original_text TEXT NOT NULL DEFAULT '',
    proposed_text TEXT NOT NULL DEFAULT '',
    context_before TEXT NOT NULL DEFAULT '',
    context_after TEXT NOT NULL DEFAULT '',
    affected_slots_json TEXT NOT NULL DEFAULT '[]',
    mapping_status TEXT NOT NULL CHECK (
        mapping_status IN ('mapped', 'partial', 'protected', 'unmapped')
    ),
    mapping_reason TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (
        status IN ('pending', 'accepted', 'rejected')
    ),
    raw_payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    decided_at TEXT
)
"""

WORD_PROPOSAL_INDEXES: tuple[str, ...] = (
    """
    CREATE INDEX IF NOT EXISTS idx_word_proposals_status
        ON word_proposals(status, created_at)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_word_proposals_import
        ON word_proposals(import_id)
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
    v2_schema_version: str | None = None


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
    must_exist: bool = False,
) -> sqlite3.Connection:
    """Open a configured connection, loading sqlite-vec when requested.

    Extension loading is enabled only around ``sqlite_vec.load`` and is disabled
    in a ``finally`` block, so a failed load never leaves the connection able to
    load further extensions.
    """

    target = str(database)
    if target != ":memory:":
        target = str(Path(database))
    uri = must_exist and target != ":memory:"
    address = f"{Path(target).resolve().as_uri()}?mode=rw" if uri else target
    connection = sqlite3.connect(address, timeout=5.0, isolation_level=None, uri=uri)
    try:
        connection.row_factory = sqlite3.Row
        journal_mode = connection.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if target != ":memory:" and journal_mode != "wal":
            raise DatabaseError(f"Could not enable WAL for {target}: journal_mode={journal_mode}")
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
    except (sqlite3.Error, AttributeError) as exc:  # pragma: no cover - Python build
        raise SqliteVecUnavailable(
            "This Python build does not support loading SQLite extensions. "
            "Use the official python.org Windows build or another build with "
            "enable_load_extension support."
        ) from exc

    try:
        sqlite_vec.load(connection)
    except Exception as exc:
        raise SqliteVecUnavailable(
            "sqlite-vec could not be loaded. Reinstall the project with "
            "`uv sync` and verify the sqlite-vec wheel matches this platform."
        ) from exc
    finally:
        try:
            connection.enable_load_extension(False)
        except Exception as exc:  # pragma: no cover - interpreter-level failure
            connection.close()
            raise SqliteVecUnavailable(
                "Could not disable extension-loading permission; the connection was closed."
            ) from exc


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

    if embedding_dim is not None and embedding_dim < 1:
        raise DatabaseError("embedding_dim must be positive")

    connection.execute("BEGIN IMMEDIATE")
    try:
        existing_version = _read_meta(connection, "schema_version")
        if existing_version is not None and existing_version != SCHEMA_VERSION:
            raise DatabaseError(
                f"Workspace uses schema version {existing_version!r}, but this build "
                f"supports {SCHEMA_VERSION!r}. Upgrade PaperFlow or use a matching workspace."
            )

        _validate_fts_definition(connection)
        existing_dimension = _existing_embedding_dim(connection)
        if embedding_dim is not None and existing_dimension not in (None, embedding_dim):
            raise DatabaseError(
                f"Workspace embedding dimension is {existing_dimension}; requested {embedding_dim}."
            )
        dimension = existing_dimension or embedding_dim or DEFAULT_EMBEDDING_DIM
        existing_model = _read_meta(connection, "embedding_model")
        model = existing_model if existing_model is not None else embedding_model

        vector_sql = (
            "CREATE VIRTUAL TABLE IF NOT EXISTS ref_chunks_vec USING vec0("
            "chunk_id INTEGER PRIMARY KEY, "
            f"embedding float[{dimension}] distance_metric=cosine)"
        )
        for statement in _CORE_SCHEMA:
            connection.execute(statement)
        connection.execute(WORD_PROPOSAL_SCHEMA)
        for statement in WORD_PROPOSAL_INDEXES:
            connection.execute(statement)
        ensure_rebuttal_schema(connection)
        ensure_rebuttal_r3_schema(connection)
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
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise

    return SchemaInfo(embedding_model=model, embedding_dim=dimension, schema_version=SCHEMA_VERSION)


def ensure_rebuttal_schema(connection: sqlite3.Connection) -> None:
    """Add the R1 tables within the caller's write transaction."""
    if not connection.in_transaction:
        raise DatabaseError("R1 schema changes require an active transaction.")
    for statement in _REBUTTAL_SCHEMA:
        connection.execute(statement)


def ensure_rebuttal_r3_schema(connection: sqlite3.Connection) -> None:
    """Add the R3 location and letter export tables within the caller's write transaction."""
    if not connection.in_transaction:
        raise DatabaseError("R3 schema changes require an active transaction.")
    for statement in _REBUTTAL_R3_SCHEMA:
        connection.execute(statement)


def ensure_word_schema(connection: sqlite3.Connection) -> None:
    """Add the D2 word proposal table to an existing workspace."""

    connection.execute("BEGIN IMMEDIATE")
    try:
        connection.execute(WORD_PROPOSAL_SCHEMA)
        for statement in WORD_PROPOSAL_INDEXES:
            connection.execute(statement)
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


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
        connection = sqlite3.connect(
            f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5.0, isolation_level=None
        )
        load_sqlite_vec(connection)
        connection.row_factory = sqlite3.Row
        journal_row = connection.execute("PRAGMA journal_mode").fetchone()
        _validate_fts_definition(connection)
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
            v2_schema_version=_read_meta(connection, "v2_schema_version"),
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


def _validate_fts_definition(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'ref_chunks_fts'"
    ).fetchone()
    if row is None:
        return
    ddl = str(row[0])
    if not re.search(
        r"""\bUSING\s+fts5\s*\(.*?\btokenize\s*=\s*['"]trigram['"]""",
        ddl,
        re.I | re.S,
    ):
        raise DatabaseError("ref_chunks_fts is not an FTS5 trigram index.")


def _existing_embedding_dim(connection: sqlite3.Connection) -> int | None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'ref_chunks_vec'"
    ).fetchone()
    table_dim = None
    if row is not None:
        sql = str(row[0])
        match = re.search(r"\bUSING\s+vec0\s*\(.*?\bembedding\s+float\[(\d+)\]", sql, re.I | re.S)
        if match is None:
            raise DatabaseError("ref_chunks_vec has no vec0 float embedding definition.")
        table_dim = int(match.group(1))

    raw = _read_meta(connection, "embedding_dim")
    if raw is None:
        return table_dim
    try:
        metadata_dim = int(raw)
    except ValueError as exc:
        raise DatabaseError(f"Invalid workspace embedding_dim: {raw!r}") from exc
    if metadata_dim < 1:
        raise DatabaseError(f"Invalid workspace embedding_dim: {raw!r}")
    if table_dim is not None and table_dim != metadata_dim:
        raise DatabaseError(
            f"ref_chunks_vec dimension is {table_dim}; workspace embedding_dim is {metadata_dim}."
        )
    return metadata_dim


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
    "ensure_rebuttal_r3_schema",
    "ensure_rebuttal_schema",
    "ensure_schema",
    "ensure_word_schema",
    "extension_loading_disabled",
    "init_workspace",
    "inspect_workspace",
    "load_sqlite_vec",
    "resolve_workspace",
]
