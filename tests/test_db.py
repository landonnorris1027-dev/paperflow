from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import sqlite_vec  # type: ignore[import-untyped]

from paperflow.core.db import (
    DEFAULT_EMBEDDING_DIM,
    DEFAULT_EMBEDDING_MODEL,
    REQUIRED_TABLES,
    SCHEMA_VERSION,
    DatabaseError,
    SqliteVecUnavailable,
    connect_database,
    ensure_schema,
    extension_loading_disabled,
    init_workspace,
    inspect_workspace,
    load_sqlite_vec,
)

HASH_A = "a" * 64


def test_init_creates_layout_and_database_with_unicode_path(workspace: Path) -> None:
    result = init_workspace(workspace)

    assert result.workspace == workspace.resolve()
    assert result.database_path.exists()
    assert result.already_initialized is False
    assert result.embedding_model == DEFAULT_EMBEDDING_MODEL
    assert result.embedding_dim == DEFAULT_EMBEDDING_DIM

    for directory in (
        ".paperflow",
        ".paperflow/cache/pages",
        "refs",
        "refs/pdfs",
        "artifacts",
        "prewrite",
        "draft_md",
        "submissions",
        "rebuttal",
    ):
        assert (workspace / directory).is_dir()

    info = inspect_workspace(workspace)
    assert info.database_exists is True
    assert info.schema_version == SCHEMA_VERSION
    assert info.embedding_model == DEFAULT_EMBEDDING_MODEL
    assert info.embedding_dim == DEFAULT_EMBEDDING_DIM
    assert info.journal_mode == "wal"
    assert info.integrity == "ok"
    assert set(REQUIRED_TABLES).issubset(info.tables)


def test_second_init_preserves_existing_data(workspace: Path) -> None:
    first = init_workspace(workspace)
    with closing(connect_database(first.database_path)) as connection:
        connection.execute(
            "INSERT INTO system_meta(key, value) VALUES ('user_note', '保留我')"
        )
        initialized_at = connection.execute(
            "SELECT value FROM system_meta WHERE key = 'initialized_at'"
        ).fetchone()
        assert initialized_at is not None
        first_initialized_at = str(initialized_at[0])
        connection.execute(
            "CREATE TABLE custom_notes (id INTEGER PRIMARY KEY, body TEXT NOT NULL)"
        )
        connection.execute("INSERT INTO custom_notes(body) VALUES ('do not delete')")

    second = init_workspace(workspace)

    assert second.already_initialized is True
    assert second.database_path == first.database_path
    with closing(connect_database(second.database_path)) as connection:
        note = connection.execute(
            "SELECT value FROM system_meta WHERE key = 'user_note'"
        ).fetchone()
        assert note is not None and note[0] == "保留我"
        initialized_at = connection.execute(
            "SELECT value FROM system_meta WHERE key = 'initialized_at'"
        ).fetchone()
        assert initialized_at is not None
        assert str(initialized_at[0]) == first_initialized_at
        custom = connection.execute("SELECT body FROM custom_notes").fetchone()
        assert custom is not None and custom[0] == "do not delete"
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert set(REQUIRED_TABLES).issubset(tables)


def test_wal_mode_persists_after_connection_close(workspace: Path) -> None:
    result = init_workspace(workspace)
    with closing(sqlite3.connect(str(result.database_path))) as connection:
        mode = connection.execute("PRAGMA journal_mode").fetchone()
    assert mode is not None
    assert str(mode[0]).lower() == "wal"


def test_fts5_real_trigram_query(workspace: Path) -> None:
    result = init_workspace(workspace)
    with closing(connect_database(result.database_path)) as connection:
        connection.execute(
            """
            INSERT INTO references_meta
                (cite_key, title, authors_json, bibtex_raw)
            VALUES (?, ?, ?, ?)
            """,
            ("chen2022_scale", "Scale paper", '["Chen, X."]', "@article{chen2022_scale}"),
        )
        connection.execute(
            """
            INSERT INTO ref_pages
                (cite_key, pdf_sha256, page_num, raw_text, normalized_text)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                "chen2022_scale",
                HASH_A,
                7,
                "Monthly composite temperature and 月均值 records.",
                "Monthly composite temperature and 月均值 records.",
            ),
        )
        cursor = connection.execute(
            """
            INSERT INTO ref_chunks
                (cite_key, page_num, chunk_index, section_hint, content, char_start, char_end)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "chen2022_scale",
                7,
                0,
                "Results",
                "Monthly composite temperature and 月均值 records.",
                0,
                46,
            ),
        )
        chunk_id = cursor.lastrowid
        assert chunk_id is not None
        connection.execute(
            """
            INSERT INTO ref_chunks_fts(rowid, content, cite_key, page_num)
            VALUES (?, ?, ?, ?)
            """,
            (
                chunk_id,
                "Monthly composite temperature and 月均值 records.",
                "chen2022_scale",
                7,
            ),
        )

        chinese = connection.execute(
            "SELECT rowid, cite_key, page_num FROM ref_chunks_fts "
            "WHERE ref_chunks_fts MATCH ?",
            ("月均值",),
        ).fetchall()
        english = connection.execute(
            "SELECT rowid, cite_key, page_num FROM ref_chunks_fts "
            "WHERE ref_chunks_fts MATCH ?",
            ("composite",),
        ).fetchall()

    assert [(row[0], row[1], row[2]) for row in chinese] == [(chunk_id, "chen2022_scale", 7)]
    assert [(row[0], row[1], row[2]) for row in english] == [(chunk_id, "chen2022_scale", 7)]


def test_sqlite_vec_real_load_and_knn_query(workspace: Path) -> None:
    result = init_workspace(workspace)
    with closing(connect_database(result.database_path)) as connection:
        version = connection.execute("SELECT vec_version()").fetchone()
        assert version is not None
        assert str(version[0]).startswith("v")

        table_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'ref_chunks_vec'"
        ).fetchone()
        assert table_sql is not None
        assert f"float[{DEFAULT_EMBEDDING_DIM}]" in str(table_sql[0])

        vectors = {
            1: [1.0] + [0.0] * (DEFAULT_EMBEDDING_DIM - 1),
            2: [0.0, 1.0] + [0.0] * (DEFAULT_EMBEDDING_DIM - 2),
            3: [0.0, 0.0, 1.0] + [0.0] * (DEFAULT_EMBEDDING_DIM - 3),
        }
        for chunk_id, vector in vectors.items():
            connection.execute(
                "INSERT INTO ref_chunks_vec(chunk_id, embedding) VALUES (?, ?)",
                (chunk_id, sqlite_vec.serialize_float32(vector)),
            )

        query = [0.98, 0.02] + [0.0] * (DEFAULT_EMBEDDING_DIM - 2)
        rows = connection.execute(
            "SELECT chunk_id, distance FROM ref_chunks_vec "
            "WHERE embedding MATCH ? AND k = 2 ORDER BY distance",
            (sqlite_vec.serialize_float32(query),),
        ).fetchall()

    assert [int(row[0]) for row in rows] == [1, 2]
    assert float(rows[0][1]) < float(rows[1][1])


def test_extension_loading_is_disabled_after_success(workspace: Path) -> None:
    result = init_workspace(workspace)
    with closing(connect_database(result.database_path)) as connection:
        assert extension_loading_disabled(connection) is True
        with pytest.raises(sqlite3.OperationalError) as error:
            connection.load_extension(sqlite_vec.loadable_path())
        assert "not authorized" in str(error.value).lower()


def test_extension_loading_is_disabled_after_failed_load(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = sqlite3.connect(":memory:")

    def fail_load(_: sqlite3.Connection) -> None:
        raise RuntimeError("simulated extension failure")

    monkeypatch.setattr(sqlite_vec, "load", fail_load)
    try:
        with pytest.raises(SqliteVecUnavailable):
            load_sqlite_vec(connection)
        assert extension_loading_disabled(connection) is True
    finally:
        connection.close()


def test_foreign_keys_cascade_on_reference_delete(workspace: Path) -> None:
    result = init_workspace(workspace)
    with closing(connect_database(result.database_path)) as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        connection.execute(
            "INSERT INTO references_meta(cite_key, title, authors_json, bibtex_raw) "
            "VALUES (?, ?, ?, ?)",
            ("chen2022_scale", "Scale paper", "[]", "@article{chen2022_scale}"),
        )
        connection.execute(
            "INSERT INTO ref_pages(cite_key, pdf_sha256, page_num, raw_text, normalized_text) "
            "VALUES (?, ?, ?, ?, ?)",
            ("chen2022_scale", HASH_A, 1, "text", "text"),
        )
        connection.execute(
            "DELETE FROM references_meta WHERE cite_key = ?",
            ("chen2022_scale",),
        )
        pages = connection.execute("SELECT count(*) FROM ref_pages").fetchone()
    assert pages is not None and int(pages[0]) == 0


def test_unsupported_schema_version_is_not_silently_downgraded(workspace: Path) -> None:
    result = init_workspace(workspace)
    with closing(connect_database(result.database_path)) as connection:
        connection.execute(
            "UPDATE system_meta SET value = '999' WHERE key = 'schema_version'"
        )

    with pytest.raises(DatabaseError, match="schema version"):
        init_workspace(workspace)

    info = inspect_workspace(workspace)
    assert info.schema_version == "999"


def test_inspect_missing_workspace_does_not_create_anything(tmp_path: Path) -> None:
    missing = tmp_path / "not initialized"
    info = inspect_workspace(missing)

    assert info.database_exists is False
    assert missing.exists() is False



def test_ensure_schema_rejects_dimension_mismatch_without_replacing_index(workspace: Path) -> None:
    result = init_workspace(workspace)
    with closing(connect_database(result.database_path)) as connection:
        with pytest.raises(DatabaseError, match="requested 1024"):
            ensure_schema(connection, embedding_dim=1024)
        connection.execute("UPDATE system_meta SET value = '1024' WHERE key = 'embedding_dim'")
        with pytest.raises(DatabaseError, match="dimension is 384"):
            ensure_schema(connection)
        assert connection.execute(
            "SELECT value FROM system_meta WHERE key = 'embedding_dim'"
        ).fetchone()[0] == "1024"


def test_ensure_schema_leaves_callers_transaction_intact() -> None:
    with closing(connect_database(":memory:")) as connection:
        connection.execute("BEGIN")
        connection.execute("CREATE TABLE sentinel(value TEXT)")
        with pytest.raises(sqlite3.OperationalError, match="within a transaction"):
            ensure_schema(connection)
        assert connection.in_transaction
        assert connection.execute("SELECT * FROM sentinel").fetchall() == []
        connection.rollback()
