"""M2 tests for incremental SQLite v2 migration, WAL backup, maintenance locks, and downgrade."""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from paperflow.api.app import create_app
from paperflow.cli import app
from paperflow.core import db_migrate
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import (
    V2_M2_TABLES,
    DbMigrationError,
    DbMigrationResult,
    _maintenance_file_lock,
    downgrade_v2_to_v1,
    ensure_v2_m2_schema,
    ensure_v2_m3_schema,
    recover_interrupted_db_migration,
    restore_v1_backup,
    wait_for_active_schema_upgrade,
)


def _seed_v1_reference(root: Path) -> None:
    with closing(connect_database(database_path(root), load_vector=False, must_exist=True)) as conn:
        conn.execute(
            """
            INSERT INTO references_meta(
                cite_key, title, authors_json, year, venue, doi, bibtex_raw,
                pdf_path, pdf_sha256, page_count, parser_engine, indexed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Hulse2009",
                "Coastal Wind Extremes",
                '["Hulse"]',
                2009,
                "Nature Geoscience",
                None,
                "@article{Hulse2009}",
                None,
                None,
                0,
                "pymupdf",
                "2026-12-03T00:00:00Z",
            ),
        )
        conn.commit()


def test_v2_m2_migration_preserves_v1_schema_version_and_wal_backup(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    _seed_v1_reference(tmp_path)

    res = ensure_v2_m2_schema(tmp_path)
    assert res.schema_version == "1"
    assert res.v2_schema_version == "2"
    assert not res.already_upgraded
    assert res.backup_path is not None and res.backup_path.is_file()
    assert res.meta_path is not None and res.meta_path.is_file()
    assert set(res.tables_created) == set(V2_M2_TABLES)

    # Backup has matching v1 reference row and passes integrity_check
    with closing(sqlite3.connect(res.backup_path)) as bak_conn:
        assert bak_conn.execute("PRAGMA integrity_check").fetchone()[0].lower() == "ok"
        ref_count = bak_conn.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0]
        assert ref_count == 1

    # Main DB retains schema_version="1", adds v2_schema_version="2", preserves v1 row
    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM system_meta").fetchall())
        assert meta["schema_version"] == "1"
        assert meta["v2_schema_version"] == "2"
        assert conn.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0] == 1
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert set(V2_M2_TABLES).issubset(tables)

    # Second run is idempotent no-op
    res2 = ensure_v2_m2_schema(tmp_path)
    assert res2.already_upgraded


def test_migration_rejects_active_tasks_and_concurrent_file_lock(tmp_path: Path) -> None:
    init_workspace(tmp_path)

    with pytest.raises(DbMigrationError) as busy_exc:
        ensure_v2_m2_schema(tmp_path, quiesce_fn=lambda: 2)
    assert busy_exc.value.code == "ERR_DB_MIGRATION_BUSY"

    # Simulate another process holding db_maintenance.lock
    lock_path = tmp_path / ".paperflow" / "cache" / "db_maintenance.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        with pytest.raises(DbMigrationError) as lock_exc:
            ensure_v2_m2_schema(tmp_path)
        assert lock_exc.value.code == "ERR_DB_MIGRATION_BUSY"
    finally:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def test_stage2_failure_rolls_back_and_crash_recovery_finishes_upgrade(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    _seed_v1_reference(tmp_path)

    class _InjectedDdlCrash(RuntimeError):
        pass

    def _boom(_conn: sqlite3.Connection) -> None:
        raise _InjectedDdlCrash("injected stage2 DDL fault")

    with pytest.raises(_InjectedDdlCrash):
        ensure_v2_m2_schema(tmp_path, stage2_hook=_boom)

    # DDL rollback leaves v1 intact without partial M2 tables
    journal = tmp_path / ".paperflow" / "cache" / "db_migration_journal.json"
    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM system_meta").fetchall())
        assert meta["schema_version"] == "1"
        assert "v2_schema_version" not in meta
        assert conn.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0] == 1

    # Simulate crash after COMMIT during post-commit verification -> startup recovery cleans up
    class _InjectedPostCommitCrash(RuntimeError):
        pass

    def _post_boom(_conn: sqlite3.Connection) -> None:
        raise _InjectedPostCommitCrash("injected post-commit crash")

    with pytest.raises(_InjectedPostCommitCrash):
        ensure_v2_m2_schema(tmp_path, post_commit_hook=_post_boom)
    assert journal.is_file()

    assert recover_interrupted_db_migration(tmp_path) is True
    assert not journal.exists()
    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM system_meta").fetchall())
        assert meta["schema_version"] == "1"
        assert meta["v2_schema_version"] == "2"


def test_cli_migrate_downgrade_and_restore_v1_backup(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    _seed_v1_reference(tmp_path)
    runner = CliRunner()

    mig = runner.invoke(app, ["db", "migrate", "-w", str(tmp_path)])
    assert mig.exit_code == 0, mig.output

    # Insert one M2 row so downgrade archive proves lossless capture
    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        conn.execute(
            """
            INSERT INTO agent_tasks(
                task_id, skill, instruction, runner, model, status,
                permission_prompt_json, scope_json, ref_keys_json, metric_table_ids_json,
                worktree_task_id, parent_task_id, error_json, logs_json, summary,
                created_at, finished_at
            ) VALUES (?, 'custom', 'test', 'codex', NULL, 'succeeded',
                NULL, '{}', '[]', '[]', NULL, NULL, NULL, '[]', 'ok',
                '2026-12-03T00:00:00Z', '2026-12-03T00:00:01Z')
            """,
            ("task-archive-1",),
        )
        conn.commit()

    down = downgrade_v2_to_v1(tmp_path, to_version=1)
    assert down.archive_path.is_file()
    archive_payload = json.loads(down.archive_path.read_text(encoding="utf-8"))
    assert len(archive_payload["tables"]["agent_tasks"]) == 1
    assert archive_payload["tables"]["agent_tasks"][0]["task_id"] == "task-archive-1"

    # Re-open DB: v2 tables dropped, v1 reference row still present
    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert not (set(V2_M2_TABLES) & tables)
        assert conn.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0] == 1

    # Upgrade again, then verify explicit confirmation and exclusive restore-v1.
    ensure_v2_m2_schema(tmp_path)
    # Require explicit confirmation token for restore-v1
    bad_restore = runner.invoke(
        app,
        ["db", "restore-v1", "-w", str(tmp_path), "--confirm-data-loss", "WRONG"],
    )
    assert bad_restore.exit_code != 0

    good_restore = restore_v1_backup(tmp_path, confirm="RESTORE_V1_BACKUP")
    assert good_restore.damaged_backup_path.is_file()
    assert good_restore.restored_from.is_file()
    assert good_restore.restored_from.stat().st_size > 0
    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM system_meta").fetchall())
        assert meta["schema_version"] == "1"
        assert "v2_schema_version" not in meta
        assert conn.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0] == 1


def test_http_maintenance_gate_and_corrupt_header_restore(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    _seed_v1_reference(tmp_path)
    ensure_v2_m2_schema(tmp_path)
    db_file = database_path(tmp_path)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        with _maintenance_file_lock(tmp_path):
            for method, path in (("GET", "/api/workspace"), ("PUT", "/api/document")):
                response = client.request(method, path)
                assert response.status_code == 409
                assert response.json()["error_code"] == "ERR_DB_MIGRATION_BUSY"
            assert client.get("/api/health").json()["degraded"] is True
        assert client.get("/api/workspace").status_code == 200

    corrupt = b"not a SQLite database" + db_file.read_bytes()[21:]
    db_file.write_bytes(corrupt)
    result = restore_v1_backup(tmp_path, confirm="RESTORE_V1_BACKUP")
    assert result.damaged_backup_path.read_bytes() == corrupt
    with closing(connect_database(db_file, load_vector=False)) as conn:
        assert conn.execute("SELECT cite_key FROM references_meta").fetchone()[0] == "Hulse2009"


@pytest.mark.parametrize("endpoint", ["/api/workspace", "/api/tasks"])
def test_http_requests_wait_for_long_in_process_schema_upgrade(
    tmp_path: Path,
    endpoint: str,
) -> None:
    init_workspace(tmp_path)
    in_stage2 = threading.Event()
    release_stage2 = threading.Event()
    upgrade_errors: list[BaseException] = []
    upgrade_results: list[DbMigrationResult] = []

    def _blocking_stage2(_conn: sqlite3.Connection) -> None:
        in_stage2.set()
        assert release_stage2.wait(timeout=10.0), "stage2 hook was never released"

    def _run_upgrade() -> None:
        try:
            upgrade_results.append(ensure_v2_m3_schema(tmp_path, stage2_hook=_blocking_stage2))
        except BaseException as exc:
            upgrade_errors.append(exc)
            in_stage2.set()

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        upgrade_thread = threading.Thread(
            target=_run_upgrade,
            name="slow-schema-upgrade",
            daemon=True,
        )
        upgrade_thread.start()
        release_timer: threading.Timer | None = None
        try:
            assert in_stage2.wait(timeout=10.0), "schema upgrade never reached stage2"
            # Hold the maintenance window beyond the old 0.5s HTTP wait cap.
            release_timer = threading.Timer(0.8, release_stage2.set)
            release_timer.start()
            response = client.get(endpoint)
            assert response.status_code == 200, response.text
        finally:
            release_stage2.set()
            if release_timer is not None:
                release_timer.cancel()
            upgrade_thread.join(timeout=10.0)
            assert not upgrade_thread.is_alive()

    assert upgrade_errors == []
    assert len(upgrade_results) == 1
    assert upgrade_results[0].v2_schema_version == "3"


def test_schema_upgrade_tracks_active_event_around_maintenance_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    init_workspace(tmp_path)
    key = tmp_path.resolve()
    observations: list[tuple[str, bool | None]] = []
    captured_events: list[threading.Event] = []

    def _active_event_state() -> bool | None:
        with db_migrate._ACTIVE_SCHEMA_UPGRADES_LOCK:
            event = db_migrate._ACTIVE_SCHEMA_UPGRADES.get(key)
        if event is None:
            return None
        captured_events.append(event)
        return event.is_set()

    original_file_lock = db_migrate._maintenance_file_lock

    @contextmanager
    def _observing_file_lock(root: Path) -> Iterator[None]:
        observations.append(("before_lock_acquire", _active_event_state()))
        with original_file_lock(root):
            observations.append(("lock_held", _active_event_state()))
            try:
                yield
            finally:
                observations.append(("before_lock_release", _active_event_state()))
        observations.append(("after_lock_release", _active_event_state()))

    monkeypatch.setattr(db_migrate, "_maintenance_file_lock", _observing_file_lock)
    ensure_v2_m3_schema(tmp_path)

    assert observations == [
        ("before_lock_acquire", False),
        ("lock_held", False),
        ("before_lock_release", False),
        ("after_lock_release", False),
    ]
    assert captured_events
    assert all(event.is_set() for event in captured_events)
    with db_migrate._ACTIVE_SCHEMA_UPGRADES_LOCK:
        assert key not in db_migrate._ACTIVE_SCHEMA_UPGRADES

    started = time.monotonic()
    assert wait_for_active_schema_upgrade(tmp_path, 5.0) is False
    assert time.monotonic() - started < 1.0
