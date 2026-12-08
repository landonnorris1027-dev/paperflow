"""M4 tests for SQLite v2 M4 migration, WAL backup, lossless downgrade, models, and errors."""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from paperflow.api.errors import status_for_code
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import (
    V2_M2_TABLES,
    V2_M3_TABLES,
    V2_M4_TABLES,
    V2_SCHEMA_VERSION_M4,
    DbMigrationError,
    downgrade_v2_to_v1,
    ensure_v2_m2_schema,
    ensure_v2_m3_schema,
    ensure_v2_m4_schema,
    read_v2_schema_version,
    recover_interrupted_db_migration,
)
from paperflow.core.models import (
    AffectedReference,
    AgentOptionsResponse,
    AgentOptionsUpdateRequest,
    AgentProbeRequest,
    AgentProbeResponse,
    AgentRunnerKind,
    AgentRuntimeConfig,
    AgentTaskScope,
    EventCursor,
    FigureRecord,
    FigureReorderRequest,
    FigureUpdateRequest,
    MetricsColumn,
    MetricsImportResponse,
    MetricsPatchRequest,
    MetricsRow,
    MetricsSyncDiffRequest,
    MetricsTable,
    OpenAICompatibleConfig,
    TaskRetryRequest,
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


def _seed_m2_and_m3_rows(root: Path) -> None:
    with closing(connect_database(database_path(root), load_vector=False, must_exist=True)) as conn:
        conn.execute(
            """
            INSERT INTO agent_tasks(
                task_id, skill, instruction, runner, model, status,
                permission_prompt_json, scope_json, ref_keys_json, metric_table_ids_json,
                worktree_task_id, parent_task_id, error_json, logs_json, summary,
                created_at, finished_at
            ) VALUES (?, 'draft-section', 'Keep M2 task', 'codex', NULL, 'succeeded',
                NULL, '{}', '[]', '[]', NULL, NULL, NULL, '[]', 'done',
                '2026-12-05T00:00:00Z', '2026-12-05T00:01:00Z')
            """,
            ("m2-task-1",),
        )
        conn.execute(
            """
            INSERT INTO review_annotations(
                annotation_id, file_path, doc_sha256, color, selected_text,
                context_before, context_after, char_start, char_end, comment,
                status, linked_task_id, created_at, updated_at
            ) VALUES (?, 'manuscript/paper.md', ?, 'blue', 'Wind speed',
                '', '', 0, 10, 'Clarify unit', 'open', NULL,
                '2026-12-05T00:00:00Z', '2026-12-05T00:00:00Z')
            """,
            ("rev-ann-1", "a" * 64),
        )
        conn.execute(
            """
            INSERT INTO audit_annotations(
                annotation_id, file_path, section_id, block_id, doc_sha256,
                evidence_version_key, claim_key, target_text, context_before, context_after,
                char_start, char_end, fact_fingerprint, recheck_recommended, kind, status,
                summary, cite_key, created_at, updated_at
            ) VALUES (?, 'manuscript/paper.md', 'intro', 'blk_1', ?,
                'missing_pdf', 'sent_0:claim_0', 'Hulse2009', '', '',
                0, 9, ?, 0, 'citation', 'warning',
                'PDF missing', 'Hulse2009', '2026-12-05T00:00:00Z', '2026-12-05T00:00:00Z')
            """,
            ("aud-ann-1", "a" * 64, "b" * 64),
        )
        conn.commit()


def test_m3_to_m4_migration_creates_v3_wal_backup_and_preserves_m1_m3_data(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    _seed_v1_reference(tmp_path)
    ensure_v2_m3_schema(tmp_path)
    _seed_m2_and_m3_rows(tmp_path)

    res = ensure_v2_m4_schema(tmp_path)
    assert res.schema_version == "1"
    assert res.v2_schema_version == V2_SCHEMA_VERSION_M4 == "4"
    assert not res.already_upgraded
    assert set(res.tables_created) == set(V2_M4_TABLES)
    assert res.backup_path == tmp_path / ".paperflow" / "state.sqlite.v3.bak"
    assert res.meta_path == tmp_path / ".paperflow" / "state.sqlite.v3.meta.json"
    assert res.backup_path.is_file()
    assert res.meta_path.is_file()

    bak_meta = json.loads(res.meta_path.read_text(encoding="utf-8"))
    assert bak_meta["schema_version"] == "1"
    assert bak_meta["v2_schema_version"] == "3"
    assert bak_meta["table_counts"]["references_meta"] == 1
    assert bak_meta["table_counts"]["agent_tasks"] == 1
    assert bak_meta["table_counts"]["review_annotations"] == 1
    assert bak_meta["table_counts"]["audit_annotations"] == 1

    with closing(sqlite3.connect(res.backup_path)) as bak_conn:
        assert bak_conn.execute("PRAGMA integrity_check").fetchone()[0].lower() == "ok"
        assert bak_conn.execute("SELECT COUNT(*) FROM agent_tasks").fetchone()[0] == 1

    assert read_v2_schema_version(tmp_path) == "4"

    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM system_meta").fetchall())
        assert meta["schema_version"] == "1"
        assert meta["v2_schema_version"] == "4"
        assert conn.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM agent_tasks").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM review_annotations").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM audit_annotations").fetchone()[0] == 1

        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert (set(V2_M2_TABLES) | set(V2_M3_TABLES) | set(V2_M4_TABLES)).issubset(tables)

        indexes = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
        }
        assert {
            "idx_metrics_tables_updated",
            "idx_metrics_tables_source",
            "idx_figures_gallery_order",
            "idx_figures_file_path",
        }.issubset(indexes)

        # Verify CHECK constraints on metrics_manifest_state
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO metrics_manifest_state(
                    id, manifest_json, manifest_sha256, revision, pending_publish, updated_at
                ) VALUES (2, '{}', ?, 1, 0, '2026-12-06T00:00:00Z')
                """,
                ("c" * 64,),
            )

    # Idempotency across M4, M3, and M2 entry points when already on v2_schema_version="4"
    assert ensure_v2_m4_schema(tmp_path).already_upgraded
    m3_again = ensure_v2_m3_schema(tmp_path)
    assert m3_again.already_upgraded
    assert m3_again.v2_schema_version == "4"
    m2_again = ensure_v2_m2_schema(tmp_path)
    assert m2_again.already_upgraded
    assert m2_again.v2_schema_version == "4"


def test_direct_v1_to_m4_upgrade_and_crash_recovery(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    _seed_v1_reference(tmp_path)

    class _Stage2Fault(RuntimeError):
        pass

    with pytest.raises(_Stage2Fault):
        ensure_v2_m4_schema(
            tmp_path,
            stage2_hook=lambda _c: (_ for _ in ()).throw(_Stage2Fault("ddl fault")),
        )

    assert read_v2_schema_version(tmp_path) is None
    assert (tmp_path / ".paperflow" / "state.sqlite.v1.bak").is_file()

    class _PostCommitFault(RuntimeError):
        pass

    with pytest.raises(_PostCommitFault):
        ensure_v2_m4_schema(
            tmp_path,
            post_commit_hook=lambda _c: (_ for _ in ()).throw(_PostCommitFault("post fault")),
        )

    journal = tmp_path / ".paperflow" / "cache" / "db_migration_journal.json"
    assert journal.is_file()
    assert recover_interrupted_db_migration(tmp_path) is True
    assert not journal.exists()
    assert read_v2_schema_version(tmp_path) == "4"

    with pytest.raises(DbMigrationError) as busy_exc:
        ensure_v2_m4_schema(tmp_path, quiesce_fn=lambda: 1)
    assert busy_exc.value.code == "ERR_DB_MIGRATION_BUSY"


def test_m4_lossless_downgrade_archives_metrics_and_figures_and_preserves_v1(
    tmp_path: Path,
) -> None:
    init_workspace(tmp_path)
    _seed_v1_reference(tmp_path)
    ensure_v2_m4_schema(tmp_path)
    _seed_m2_and_m3_rows(tmp_path)

    with closing(
        connect_database(database_path(tmp_path), load_vector=False, must_exist=True)
    ) as conn:
        conn.execute(
            """
            INSERT INTO metrics_tables(
                table_id, name, source_filename, columns_json, rows_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "threshold_summary",
                "Threshold Summary",
                "threshold_summary.csv",
                '[{"key":"f1","unit":"%","stat_method":"mean"}]',
                '[{"row_id":"r1","values":{"f1":91.4}}]',
                "2026-12-06T00:00:00Z",
                "2026-12-06T00:00:00Z",
            ),
        )
        conn.execute(
            """
            INSERT INTO metrics_manifest_state(
                id, manifest_json, manifest_sha256, revision, pending_publish, updated_at
            ) VALUES (1, '{"version":2,"tables":[]}', ?, 3, 0, '2026-12-06T00:00:00Z')
            """,
            ("d" * 64,),
        )
        conn.execute(
            """
            INSERT INTO figures(
                fig_key, file_path, original_filename, caption, mime_type,
                width, height, dpi_x, dpi_y, file_size, gallery_order,
                ai_summary, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "fig:arch",
                "figures/arch.png",
                "arch.png",
                "System architecture",
                "image/png",
                1200,
                800,
                150.0,
                150.0,
                20480,
                0,
                "Architecture diagram",
                "2026-12-06T00:00:00Z",
                "2026-12-06T00:00:00Z",
            ),
        )
        conn.commit()

    manifest_file = tmp_path / ".paperflow" / "results_manifest.json"
    manifest_file.write_text('{"version":2,"tables":[]}', encoding="utf-8")

    down = downgrade_v2_to_v1(tmp_path, to_version=1)
    assert down.v2_schema_version is None
    assert down.schema_version == "1"
    assert down.backup_path.is_file()
    assert down.archive_path.is_file()
    assert not manifest_file.exists()

    archive = json.loads(down.archive_path.read_text(encoding="utf-8"))
    assert archive["v2_schema_version"] == "4"
    assert len(archive["tables"]["metrics_tables"]) == 1
    assert archive["tables"]["metrics_tables"][0]["table_id"] == "threshold_summary"
    assert len(archive["tables"]["metrics_manifest_state"]) == 1
    assert archive["tables"]["metrics_manifest_state"][0]["revision"] == 3
    assert len(archive["tables"]["figures"]) == 1
    assert archive["tables"]["figures"][0]["fig_key"] == "fig:arch"
    assert len(archive["tables"]["agent_tasks"]) == 1
    assert "results_manifest_json" in archive["derived_artifacts"]

    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        all_v2 = set(V2_M2_TABLES) | set(V2_M3_TABLES) | set(V2_M4_TABLES)
        assert not (all_v2 & tables)
        assert conn.execute("SELECT COUNT(*) FROM references_meta").fetchone()[0] == 1
        assert read_v2_schema_version(tmp_path) is None
        assert conn.execute("PRAGMA integrity_check").fetchone()[0].lower() == "ok"


def test_m4_error_code_http_status_mapping() -> None:
    expected = {
        "ERR_METRICS_CONTENT_TYPE": 415,
        "ERR_METRICS_FILE_TOO_LARGE": 422,
        "ERR_METRICS_PARSE_FAILED": 422,
        "ERR_METRICS_TABLE_NOT_FOUND": 404,
        "ERR_METRICS_VERSION_CONFLICT": 409,
        "ERR_METRICS_CELL_INVALID": 422,
        "ERR_METRICS_NO_AFFECTED_REFS": 422,
        "ERR_TASK_RUNNER_UNAVAILABLE": 422,
        "ERR_SSE_TASK_NOT_FOUND": 404,
        "ERR_FIGURE_NOT_FOUND": 404,
        "ERR_FIGURE_INVALID": 422,
        "ERR_FIGURE_CONFLICT": 409,
        "ERR_FIGURE_TOO_LARGE": 422,
        "ERR_FIGURE_CONTENT_TYPE": 415,
    }
    for code, status in expected.items():
        assert status_for_code(code) == status


def test_m4_models_validation() -> None:
    table = MetricsTable(
        table_id="ablation",
        name="Ablation",
        source_filename="ablation.csv",
        columns=[MetricsColumn(key="acc", unit="%", stat_method="mean±std")],
        rows=[MetricsRow(row_id="ours", values={"acc": 94.2, "note": "best"})],
    )
    resp = MetricsImportResponse(
        table=table,
        manifest_sha256="e" * 64,
        projection_pending=False,
        affected_references=[
            AffectedReference(
                file_path="manuscript/paper.md",
                block_id="blk_2",
                table_id="ablation",
                row_id="ours",
                metric_key="acc",
                doc_sha256="f" * 64,
            )
        ],
    )
    assert resp.table.table_id == "ablation"

    with pytest.raises(ValidationError):
        MetricsRow(row_id="bad", values={"acc": math.nan})
    with pytest.raises(ValidationError):
        MetricsRow(row_id="bad", values={"acc": True})

    patch_req = MetricsPatchRequest(
        expected_manifest_sha256="a" * 64,
        updates=[{"row_id": "ours", "column": "acc", "value": 95.0, "unit": "%"}],
    )
    assert patch_req.updates[0].value == 95.0

    sync_req = MetricsSyncDiffRequest(table_id="ablation", runner=AgentRunnerKind.CODEX)
    assert sync_req.table_id == "ablation"

    fig = FigureRecord(
        fig_key="fig:pipeline",
        file_path="figures/pipeline.png",
        original_filename="pipeline.png",
        mime_type="image/png",
        file_size=1024,
        gallery_order=0,
        display_number=1,
        created_at="2026-12-06T00:00:00Z",
        updated_at="2026-12-06T00:00:00Z",
    )
    assert fig.fig_key == "fig:pipeline"
    with pytest.raises(ValidationError):
        FigureUpdateRequest()
    with pytest.raises(ValidationError):
        FigureReorderRequest(fig_keys=["fig:a", "fig:a"])

    cfg = OpenAICompatibleConfig(
        base_url="http://127.0.0.1:11434/v1/",
        api_key=None,
        model="qwen2.5",
    )
    assert cfg.base_url == "http://127.0.0.1:11434/v1"
    assert cfg.api_key == ""

    rt = AgentRuntimeConfig(default_runner=AgentRunnerKind.OPENAI_COMPAT, openai_compat=cfg)
    assert rt.default_runner == AgentRunnerKind.OPENAI_COMPAT

    scope = AgentTaskScope(figure_keys=["fig:pipeline"])
    assert scope.figure_keys == ["fig:pipeline"]

    retry = TaskRetryRequest(
        runner=AgentRunnerKind.CLAUDE_CODE, model="sonnet", instruction="Retry"
    )
    assert retry.runner == AgentRunnerKind.CLAUDE_CODE

    opts = AgentOptionsResponse(runners=[], agents=["codex"], default_runner=AgentRunnerKind.CODEX)
    assert opts.ok is True
    assert AgentOptionsUpdateRequest(runner=AgentRunnerKind.CURSOR).runner == AgentRunnerKind.CURSOR
    probe_req = AgentProbeRequest(runner=AgentRunnerKind.OPENAI_COMPAT, openai_compat=cfg)
    assert probe_req.runner == AgentRunnerKind.OPENAI_COMPAT
    assert AgentProbeResponse(runner=AgentRunnerKind.CODEX, available=True).available is True
    assert EventCursor(workspace_id="0123456789abcdef", server_epoch="ep", event_id=1).event_id == 1
