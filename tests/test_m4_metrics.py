"""Comprehensive M4 tests for SQLite-authoritative metrics, two-step publish, and MCP."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from paperflow.agents.tasks import TaskManager
from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import install_error_handlers
from paperflow.api.events import events_router
from paperflow.api.metrics import metrics_router
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import AgentSkill, MetricsCellUpdate
from paperflow.engines.assets import (
    AssetError,
    get_asset_facts,
    register_results_manifest,
)
from paperflow.metrics import (
    METRICS_MANIFEST_REL,
    MetricsError,
    decode_metric_asset_id,
    encode_metric_asset_id,
    get_asset_fact_for_mcp,
    import_metrics_file,
    patch_metrics_table,
    recover_metrics_projection,
)
from paperflow.worktree import ensure_git_workspace, get_block_diff


def _build_xlsx_bytes(
    *,
    shared_strings: list[str],
    rows_xml: str,
) -> bytes:
    """Construct a minimal valid XLSX zip archive using pure stdlib."""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'sharedStrings" '
            'Target="sharedStrings.xml"/>'
            "</Relationships>",
        )
        si_items = "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
        zf.writestr(
            "xl/sharedStrings.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            f'count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">'
            f"{si_items}</sst>",
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{rows_xml}</sheetData>"
            "</worksheet>",
        )
    return buf.getvalue()


def _make_metrics_app(workspace: Path) -> tuple[FastAPI, WorkspaceEventBus, TaskManager]:
    binding = WorkspaceBinding.create(workspace)
    event_bus = WorkspaceEventBus(workspace)
    task_manager = TaskManager(workspace, event_bus)
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(events_router(event_bus))
    app.include_router(metrics_router(binding, event_bus, task_manager))
    return app, event_bus, task_manager


def _setup_workspace_with_paper(workspace: Path, markdown: str) -> None:
    init_workspace(workspace)
    ms = workspace / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(markdown, encoding="utf-8", newline="\n")
    ensure_git_workspace(workspace)


def test_import_csv_xlsx_json_and_canonical_manifest(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    app, event_bus, task_manager = _make_metrics_app(tmp_path)
    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            # Empty list initially
            empty_resp = client.get("/api/metrics/tables")
            assert empty_resp.status_code == 200
            assert empty_resp.json()["tables"] == []
            assert empty_resp.json()["manifest_sha256"] is None

            # Wrong content-type -> 415 ERR_METRICS_CONTENT_TYPE
            bad_ct = client.post(
                "/api/metrics/import",
                json={"file": "nope"},
            )
            assert bad_ct.status_code == 415
            assert bad_ct.json()["error_code"] == "ERR_METRICS_CONTENT_TYPE"

            # 1. CSV import with primary_key_column and column_metadata
            csv_bytes = (
                b"model,accuracy,latency_ms\n"
                b"Baseline,0.81,42\n"
                b"Proposed,0.92,18.5\n"
            )
            csv_resp = client.post(
                "/api/metrics/import",
                files={"file": ("Ablation Summary.csv", csv_bytes, "text/csv")},
                data={
                    "primary_key_column": "model",
                    "column_metadata": json.dumps(
                        {
                            "accuracy": {"unit": "ratio", "stat_method": "mean"},
                            "latency_ms": {"unit": "ms", "stat_method": "median"},
                        }
                    ),
                },
            )
            assert csv_resp.status_code == 200
            csv_data = csv_resp.json()
            assert csv_data["ok"] is True
            assert csv_data["projection_pending"] is False
            tbl = csv_data["table"]
            assert tbl["table_id"] == "ablation_summary"
            assert [c["key"] for c in tbl["columns"]] == ["model", "accuracy", "latency_ms"]
            assert tbl["columns"][1]["unit"] == "ratio"
            assert tbl["columns"][1]["stat_method"] == "mean"
            assert [r["row_id"] for r in tbl["rows"]] == ["Baseline", "Proposed"]
            assert tbl["rows"][1]["values"]["accuracy"] == 0.92

            # Verify cross-table asset_id encoding
            aid = encode_metric_asset_id("ablation_summary", "Proposed")
            expected_raw = json.dumps(
                ["ablation_summary", "Proposed"], separators=(",", ":")
            ).encode("utf-8")
            assert aid == base64.urlsafe_b64encode(expected_raw).decode("ascii").rstrip("=")
            assert decode_metric_asset_id(aid) == ("ablation_summary", "Proposed")

            # 2. XLSX import (sharedStrings + inlineStr + numeric + empty row)
            xlsx_bytes = _build_xlsx_bytes(
                shared_strings=["method", "f1", "Ours"],
                rows_xml=(
                    '<row r="1">'
                    '<c r="A1" t="s"><v>0</v></c>'
                    '<c r="B1" t="s"><v>1</v></c>'
                    '<c r="C1" t="inlineStr"><is><t>notes</t></is></c>'
                    "</row>"
                    '<row r="2"></row>'
                    '<row r="3">'
                    '<c r="A3" t="s"><v>2</v></c>'
                    '<c r="B3"><v>0.88</v></c>'
                    '<c r="C3" t="inlineStr"><is><t>best</t></is></c>'
                    "</row>"
                ),
            )
            xlsx_resp = client.post(
                "/api/metrics/import",
                files={
                    "file": (
                        "benchmark_xl.xlsx",
                        xlsx_bytes,
                        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    )
                },
                data={"primary_key_column": "method"},
            )
            assert xlsx_resp.status_code == 200
            xlsx_tbl = xlsx_resp.json()["table"]
            assert xlsx_tbl["table_id"] == "benchmark_xl"
            assert [c["key"] for c in xlsx_tbl["columns"]] == ["method", "f1", "notes"]
            assert xlsx_tbl["rows"] == [
                {"row_id": "Ours", "values": {"method": "Ours", "f1": 0.88, "notes": "best"}}
            ]

            # 3. JSON import
            json_bytes = json.dumps(
                [
                    {"dataset": "CIFAR10", "top1": 95.4},
                    {"dataset": "ImageNet", "top1": 81.2},
                ]
            ).encode("utf-8")
            json_resp = client.post(
                "/api/metrics/import",
                files={"file": ("cifar_eval.json", json_bytes, "application/json")},
                data={"primary_key_column": "dataset"},
            )
            assert json_resp.status_code == 200
            latest_sha = json_resp.json()["manifest_sha256"]

            # Verify canonical disk manifest: sorted by table_id, UTF-8 no BOM, compact sorted keys
            disk_path = tmp_path / METRICS_MANIFEST_REL
            raw_disk = disk_path.read_bytes()
            assert not raw_disk.startswith(b"\xef\xbb\xbf")
            assert hashlib.sha256(raw_disk).hexdigest() == latest_sha
            parsed_disk = json.loads(raw_disk.decode("utf-8"))
            assert parsed_disk["version"] == 2
            assert [t["table_id"] for t in parsed_disk["tables"]] == [
                "ablation_summary",
                "benchmark_xl",
                "cifar_eval",
            ]
            # Verify compact canonical serialization matches canonical_manifest_json
            text = raw_disk.decode("utf-8")
            assert "\n" not in text
            assert ": " not in text
            list_resp = client.get("/api/metrics/tables")
            assert list_resp.status_code == 200
            assert list_resp.json()["manifest_sha256"] == latest_sha
            assert len(list_resp.json()["tables"]) == 3
    finally:
        task_manager.shutdown()
        event_bus.close_all()


def test_import_rejects_oversize_non_utf8_empty_and_non_finite(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    app, event_bus, task_manager = _make_metrics_app(tmp_path)
    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            # Too large (> 20MB)
            oversize = b"a,b\n" + (b"1,2\n" * (5 * 1024 * 1024 + 100))
            r_big = client.post(
                "/api/metrics/import",
                files={"file": ("huge.csv", oversize, "text/csv")},
            )
            assert r_big.status_code == 422
            assert r_big.json()["error_code"] == "ERR_METRICS_FILE_TOO_LARGE"

            # Non-UTF-8
            r_utf = client.post(
                "/api/metrics/import",
                files={"file": ("bad.csv", b"\xff\xfe\x00col\n1\n", "text/csv")},
            )
            assert r_utf.status_code == 422
            assert r_utf.json()["error_code"] == "ERR_METRICS_PARSE_FAILED"

            # Empty CSV
            r_empty = client.post(
                "/api/metrics/import",
                files={"file": ("empty.csv", b"   \n", "text/csv")},
            )
            assert r_empty.status_code == 422
            assert r_empty.json()["error_code"] == "ERR_METRICS_PARSE_FAILED"

            # Header only (no data rows)
            r_hdr = client.post(
                "/api/metrics/import",
                files={"file": ("hdr.csv", b"a,b\n", "text/csv")},
            )
            assert r_hdr.status_code == 422
            assert r_hdr.json()["error_code"] == "ERR_METRICS_PARSE_FAILED"

            # NaN in CSV -> ERR_METRICS_CELL_INVALID
            r_nan_csv = client.post(
                "/api/metrics/import",
                files={"file": ("nan.csv", b"m,val\nA,NaN\n", "text/csv")},
            )
            assert r_nan_csv.status_code == 422
            assert r_nan_csv.json()["error_code"] == "ERR_METRICS_CELL_INVALID"

            # Infinity in JSON -> ERR_METRICS_CELL_INVALID
            r_inf_json = client.post(
                "/api/metrics/import",
                files={"file": ("inf.json", b'[{"m":"A","val":Infinity}]', "application/json")},
            )
            assert r_inf_json.status_code == 422
            assert r_inf_json.json()["error_code"] == "ERR_METRICS_CELL_INVALID"

            # NaN in XLSX -> ERR_METRICS_CELL_INVALID
            xlsx_nan = _build_xlsx_bytes(
                shared_strings=["m", "val", "A"],
                rows_xml=(
                    '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                    '<row r="2"><c r="A2" t="s"><v>2</v></c>'
                    '<c r="B2" t="inlineStr"><is><t>NaN</t></is></c></row>'
                ),
            )
            r_nan_xlsx = client.post(
                "/api/metrics/import",
                files={"file": ("nan.xlsx", xlsx_nan, "application/octet-stream")},
            )
            assert r_nan_xlsx.status_code == 422
            assert r_nan_xlsx.json()["error_code"] == "ERR_METRICS_CELL_INVALID"
    finally:
        task_manager.shutdown()
        event_bus.close_all()


def test_reimport_stability_and_ambiguous_mapping_preserves_old_table(tmp_path: Path) -> None:
    init_workspace(tmp_path)

    # Initial import without primary key -> UUID row_ids assigned
    first = import_metrics_file(
        tmp_path,
        filename="scores.csv",
        content=b"group,tag,score\nalpha,t1,0.5\nalpha,t2,0.6\n",
    )
    assert first.table.table_id == "scores"
    old_row_ids = [r.row_id for r in first.table.rows]
    assert len(set(old_row_ids)) == 2

    # Re-import with unique shared column ("tag") preserves old row_ids
    second = import_metrics_file(
        tmp_path,
        filename="scores.csv",
        content=b"group,tag,score\nalpha,t1,0.55\nalpha,t2,0.65\n",
    )
    assert [r.row_id for r in second.table.rows] == old_row_ids
    assert second.table.rows[0].values["score"] == 0.55

    # Ambiguous re-import: duplicate "alpha" and "tag" removed -> reject & preserve old table
    with pytest.raises(MetricsError) as exc_info:
        import_metrics_file(
            tmp_path,
            filename="scores.csv",
            content=b"group,score\nalpha,0.7\nalpha,0.8\n",
        )
    assert exc_info.value.code == "ERR_METRICS_PARSE_FAILED"

    # Also test conflicting candidate key columns on re-import
    import_metrics_file(
        tmp_path,
        filename="dual_keys.csv",
        content=b"k1,k2,val\nA,X,1\nB,Y,2\n",
    )
    with pytest.raises(MetricsError) as conflict_exc:
        import_metrics_file(
            tmp_path,
            filename="dual_keys.csv",
            content=b"k1,k2,val\nA,Y,10\nB,X,20\n",
        )
    assert conflict_exc.value.code == "ERR_METRICS_PARSE_FAILED"

    # Old table data remains intact
    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        row = conn.execute(
            "SELECT rows_json FROM metrics_tables WHERE table_id = 'scores'"
        ).fetchone()
        assert row is not None
        persisted_rows = json.loads(str(row["rows_json"]))
        assert [r["row_id"] for r in persisted_rows] == old_row_ids
        assert persisted_rows[0]["values"]["score"] == 0.55


def test_patch_validation_metadata_conflict_and_concurrent_409(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    app, event_bus, task_manager = _make_metrics_app(tmp_path)
    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            imp = client.post(
                "/api/metrics/import",
                files={"file": ("exp.csv", b"row,acc\nr1,0.8\nr2,0.85\n", "text/csv")},
                data={"primary_key_column": "row"},
            )
            assert imp.status_code == 200
            sha1 = imp.json()["manifest_sha256"]

            # Conflicting column metadata in same PATCH batch -> 422 ERR_METRICS_CELL_INVALID
            bad_meta = client.patch(
                "/api/metrics/tables/exp",
                json={
                    "expected_manifest_sha256": sha1,
                    "updates": [
                        {"row_id": "r1", "column": "acc", "value": 0.9, "unit": "%"},
                        {"row_id": "r2", "column": "acc", "value": 0.91, "unit": "ratio"},
                    ],
                },
            )
            assert bad_meta.status_code == 422
            assert bad_meta.json()["error_code"] == "ERR_METRICS_CELL_INVALID"

            # Non-finite / boolean cell in PATCH -> 422 ERR_METRICS_CELL_INVALID
            bad_cell = client.patch(
                "/api/metrics/tables/exp",
                json={
                    "expected_manifest_sha256": sha1,
                    "updates": [{"row_id": "r1", "column": "acc", "value": True}],
                },
            )
            assert bad_cell.status_code == 422
            assert bad_cell.json()["error_code"] == "ERR_METRICS_CELL_INVALID"

            # Missing table -> 404 ERR_METRICS_TABLE_NOT_FOUND
            not_found = client.patch(
                "/api/metrics/tables/missing_tbl",
                json={
                    "expected_manifest_sha256": sha1,
                    "updates": [{"row_id": "r1", "column": "acc", "value": 0.9}],
                },
            )
            assert not_found.status_code == 404
            assert not_found.json()["error_code"] == "ERR_METRICS_TABLE_NOT_FOUND"
            assert client.get("/api/metrics/tables/missing_tbl").status_code == 404

            # Non-JSON content type on PATCH -> 415 ERR_REQUEST_INVALID
            bad_patch_ct = client.patch(
                "/api/metrics/tables/exp",
                content="not json",
                headers={"content-type": "text/plain"},
            )
            assert bad_patch_ct.status_code == 415
            assert bad_patch_ct.json()["error_code"] == "ERR_REQUEST_INVALID"

            # Re-import with stale expected_manifest_sha256 -> 409 ERR_METRICS_VERSION_CONFLICT
            stale_imp = client.post(
                "/api/metrics/import",
                files={"file": ("exp.csv", b"row,acc\nr1,0.88\nr2,0.89\n", "text/csv")},
                data={
                    "primary_key_column": "row",
                    "expected_manifest_sha256": "0" * 64,
                },
            )
            assert stale_imp.status_code == 409
            assert stale_imp.json()["error_code"] == "ERR_METRICS_VERSION_CONFLICT"
            assert stale_imp.json()["details"]["current_manifest_sha256"] == sha1

            # Two concurrent PATCHes with same sha1: exactly one succeeds and one gets 409
            def do_patch(val: float):
                return client.patch(
                    "/api/metrics/tables/exp",
                    json={
                        "expected_manifest_sha256": sha1,
                        "updates": [
                            {
                                "row_id": "r1",
                                "column": "acc",
                                "value": val,
                                "unit": "ratio",
                                "stat_method": "mean",
                            }
                        ],
                    },
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(do_patch, 0.91)
                f2 = pool.submit(do_patch, 0.92)
                r1, r2 = f1.result(), f2.result()

            statuses = sorted([r1.status_code, r2.status_code])
            assert statuses == [200, 409]
            conflict_resp = r1 if r1.status_code == 409 else r2
            ok_resp = r1 if r1.status_code == 200 else r2
            assert conflict_resp.json()["error_code"] == "ERR_METRICS_VERSION_CONFLICT"
            assert (
                conflict_resp.json()["details"]["current_manifest_sha256"]
                == ok_resp.json()["manifest_sha256"]
            )
    finally:
        task_manager.shutdown()
        event_bus.close_all()


def test_step_a_commit_step_b_failure_and_self_healing_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_workspace(tmp_path)
    app, event_bus, task_manager = _make_metrics_app(tmp_path)
    try:
        # Inject Step B I/O failure on os.replace when publishing results_manifest.json
        import paperflow.metrics as metrics_mod

        real_replace = metrics_mod.os.replace

        def fail_manifest_replace(src: Path, dst: Path) -> None:
            if Path(dst).name == "results_manifest.json":
                raise OSError("Simulated disk full during Step B")
            real_replace(src, dst)

        monkeypatch.setattr(metrics_mod.os, "replace", fail_manifest_replace)

        res = import_metrics_file(
            tmp_path,
            filename="tbl.csv",
            content=b"k,v\nr1,42\n",
            primary_key_column="k",
        )
        assert res.projection_pending is True
        assert not (tmp_path / METRICS_MANIFEST_REL).exists()

        # Verify SQLite Step A state IS committed with pending_publish=1
        with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
            row = conn.execute(
                "SELECT manifest_sha256, pending_publish FROM metrics_manifest_state WHERE id = 1"
            ).fetchone()
            assert row is not None
            assert str(row["manifest_sha256"]) == res.manifest_sha256
            assert int(row["pending_publish"]) == 1

        # Restore os.replace and verify startup recovery self-heals
        monkeypatch.setattr(metrics_mod.os, "replace", real_replace)
        assert recover_metrics_projection(tmp_path) is True
        disk_path = tmp_path / METRICS_MANIFEST_REL
        assert disk_path.is_file()
        assert hashlib.sha256(disk_path.read_bytes()).hexdigest() == res.manifest_sha256
        assert recover_metrics_projection(tmp_path) is False

        # Tamper disk mirror -> GET /api/metrics/tables/{table_id} self-heals automatically
        disk_path.write_text('{"corrupted":true}', encoding="utf-8")
        with TestClient(app, base_url="http://127.0.0.1") as client:
            fetched = client.get("/api/metrics/tables/tbl")
            assert fetched.status_code == 200
            assert fetched.json()["projection_pending"] is False
            assert hashlib.sha256(disk_path.read_bytes()).hexdigest() == res.manifest_sha256
    finally:
        task_manager.shutdown()
        event_bus.close_all()


def test_stale_writer_delayed_step_b_publishes_latest_revision(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    first = import_metrics_file(
        tmp_path,
        filename="order_test.csv",
        content=b"k,val\nr1,10\n",
        primary_key_column="k",
    )

    entered_hook = threading.Event()
    release_hook = threading.Event()

    def pause_writer_1() -> None:
        entered_hook.set()
        assert release_hook.wait(timeout=5.0)

    def run_writer_1():
        return patch_metrics_table(
            tmp_path,
            "order_test",
            expected_manifest_sha256=first.manifest_sha256,
            updates=[MetricsCellUpdate(row_id="r1", column="val", value=20)],
            before_step_b_hook=pause_writer_1,
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        future_w1 = pool.submit(run_writer_1)
        assert entered_hook.wait(timeout=5.0)

        # Writer 2 reads committed rev from Step A (val=20) and advances to val=30
        with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
            row = conn.execute(
                "SELECT manifest_sha256 FROM metrics_manifest_state WHERE id = 1"
            ).fetchone()
            assert row is not None
            sha_after_w1_step_a = str(row[0])
        w2 = patch_metrics_table(
            tmp_path,
            "order_test",
            expected_manifest_sha256=sha_after_w1_step_a,
            updates=[MetricsCellUpdate(row_id="r1", column="val", value=30)],
        )
        assert w2.projection_pending is False

        # Release Writer 1's delayed Step B: it MUST NOT overwrite disk with stale val=20!
        release_hook.set()
        w1 = future_w1.result(timeout=5.0)
        assert w1.projection_pending is False

    disk_bytes = (tmp_path / METRICS_MANIFEST_REL).read_bytes()
    assert hashlib.sha256(disk_bytes).hexdigest() == w2.manifest_sha256
    disk_data = json.loads(disk_bytes.decode("utf-8"))
    assert disk_data["tables"][0]["rows"][0]["values"]["val"] == 30


def test_affected_references_sse_and_sync_diff_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    markdown = (
        "<!-- pf:sec=results -->\n"
        "# Results\n\n"
        "In our evaluation, Proposed achieves accuracy = 0.85 and latency_ms = 22.0.\n"
    )
    _setup_workspace_with_paper(tmp_path, markdown)
    app, event_bus, task_manager = _make_metrics_app(tmp_path)

    # The stub still checks the receiver fingerprint, including Codex home metadata.
    # Keep changes to a live editor session outside this isolated fixture.
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "isolated-codex-home"))
    # Stub run_agent so sync-diff background worker completes deterministically without CLI
    import paperflow.agents.tasks as tasks_mod

    monkeypatch.setattr(
        tasks_mod,
        "load_runtime_config",
        lambda ws: (
            ws / ".paperflow" / "runtime.yaml",
            tasks_mod.AgentRuntimeConfig(command=["echo"]),
        ),
    )

    def fake_run_agent(*args, **kwargs):
        from paperflow.core.agent_runner import AgentRunResult

        return AgentRunResult(
            command=("echo",),
            exit_code=0,
            stdout="",
            stderr="",
            output_text=(
                "<<<PAPERFLOW_BODY>>>\n"
                "<!-- pf:sec=results -->\n"
                "# Results\n\n"
                "In our evaluation, Proposed achieves accuracy = 0.94 and latency_ms = 14.2.\n"
                "<<<END_PAPERFLOW_BODY>>>\n"
            ),
            duration_seconds=0.05,
            run_dir=tmp_path / ".paperflow" / "cache" / "agent",
            prompt_path=None,
            output_path=None,
        )

    monkeypatch.setattr(tasks_mod, "run_agent", fake_run_agent)

    try:
        with TestClient(app, base_url="http://127.0.0.1") as client:
            imp = client.post(
                "/api/metrics/import",
                files={
                    "file": (
                        "perf.csv",
                        b"model,accuracy,latency_ms\nProposed,0.94,14.2\n",
                        "text/csv",
                    )
                },
                data={"primary_key_column": "model"},
            )
            assert imp.status_code == 200
            body = imp.json()
            refs = body["affected_references"]
            assert len(refs) == 2
            assert {r["metric_key"] for r in refs} == {"accuracy", "latency_ms"}
            assert all(r["file_path"] == "manuscript/paper.md" for r in refs)
            assert all(r["row_id"] == "Proposed" for r in refs)

            # Verify SSE buffer recorded metrics.drift_detected + resource.invalidated
            with event_bus.barrier():
                buffered = [rec.event for rec in event_bus._buffer]
            assert "metrics.drift_detected" in buffered
            assert "resource.invalidated" in buffered

            # Import an unreferenced table -> sync-diff returns 422 ERR_METRICS_NO_AFFECTED_REFS
            client.post(
                "/api/metrics/import",
                files={"file": ("unused.csv", b"m,zscore\nOther,1.5\n", "text/csv")},
                data={"primary_key_column": "m"},
            )
            no_ref_resp = client.post(
                "/api/metrics/sync-diff",
                json={"table_id": "unused"},
            )
            assert no_ref_resp.status_code == 422
            assert no_ref_resp.json()["error_code"] == "ERR_METRICS_NO_AFFECTED_REFS"

            # Trigger sync-diff for perf -> 202 with Worktree task (skill="sync-metrics")
            endpoint = "/api/metrics/sync-diff"
            payload = {"table_id": "perf"}
            preview = client.post(endpoint, json={**payload, "preview_only": True}).json()
            assert preview["prompt"] and preview["receiver"]
            stale = client.post(endpoint, json={**payload, "preview_sha256": "0" * 64})
            assert stale.status_code == 409
            assert stale.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"
            sync_resp = client.post(
                endpoint, json={**payload, "preview_sha256": preview["preview_sha256"]},
            )
            assert sync_resp.status_code == 202
            task = sync_resp.json()["task"]
            assert task["skill"] == AgentSkill.SYNC_METRICS.value
            assert task["metric_table_ids"] == ["perf"]
            assert task["worktree_task_id"] is not None

            # Wait briefly for background worker to finish and clean up cleanly
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                cur = task_manager.get_task(task["task_id"])
                if cur.status.value in {"succeeded", "failed", "aborted"}:
                    break
                time.sleep(0.05)
            assert task_manager.get_task(task["task_id"]).status.value == "succeeded"
            diff_doc = get_block_diff(
                tmp_path, task["task_id"], event_cursor=event_bus.current_cursor()
            )
            assert len(diff_doc.hunks) >= 1
            assert "0.94" in diff_doc.hunks[0].after_markdown
            assert "14.2" in diff_doc.hunks[0].after_markdown
    finally:
        task_manager.shutdown()
        event_bus.close_all()


def test_mcp_v2_ignores_disk_mirror_and_falls_back_to_v1_isolated(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    v1_path = tmp_path / "artifacts" / "results_manifest.json"
    v1_path.parent.mkdir(parents=True, exist_ok=True)
    v1_payload = {
        "version": 1,
        "assets": [
            {
                "asset_id": "tbl_v1",
                "source_file": "artifacts/v1.csv",
                "description": "Legacy v1 table",
                "metrics": [
                    {
                        "metric_key": "v1_r2",
                        "value": 0.77,
                        "unit": "dimensionless",
                        "stat_method": "OLS",
                    }
                ],
            }
        ],
    }
    v1_path.write_text(json.dumps(v1_payload), encoding="utf-8")
    register_results_manifest(tmp_path)

    # 1. Before v2 metrics_manifest_state exists -> MCP uses v1 locked manifest
    v1_fact = get_asset_fact_for_mcp(tmp_path, asset_id="tbl_v1")
    assert v1_fact["ok"] is True
    assert v1_fact["assets"][0]["metrics"][0]["value"] == 0.77

    # Creating a rogue .paperflow/results_manifest.json on disk MUST NOT trigger v2 mode
    rogue_disk = tmp_path / METRICS_MANIFEST_REL
    rogue_disk.parent.mkdir(parents=True, exist_ok=True)
    rogue_disk.write_text('{"version":2,"tables":[]}', encoding="utf-8")
    still_v1 = get_asset_fact_for_mcp(tmp_path, asset_id="tbl_v1")
    assert still_v1["assets"][0]["metrics"][0]["value"] == 0.77

    # 2. Import v2 metrics table -> SQLite metrics_manifest_state committed
    imp = import_metrics_file(
        tmp_path,
        filename="v2_results.csv",
        content=b"model,f1,label\nOurs,0.95,strong\n",
        primary_key_column="model",
        column_metadata={"f1": {"unit": "ratio", "stat_method": "macro"}},
    )
    v2_aid = encode_metric_asset_id(imp.table.table_id, "Ours")

    # Delete AND corrupt the disk mirror: MCP MUST read committed SQLite (?mode=ro) only
    rogue_disk.unlink()
    rogue_disk.write_text('{"corrupt_disk_mirror": 999}', encoding="utf-8")

    v2_fact = get_asset_fact_for_mcp(tmp_path, asset_id=v2_aid)
    assert v2_fact["manifest_version"] == 2
    assert v2_fact["manifest_sha256"] == imp.manifest_sha256
    assert len(v2_fact["assets"]) == 1
    metrics_by_key = {m["metric_key"]: m for m in v2_fact["assets"][0]["metrics"]}
    assert metrics_by_key["f1"]["value"] == 0.95
    assert metrics_by_key["f1"]["verifiable"] is True
    # String / undeclared metadata column is present for display but verifiable=False
    assert metrics_by_key["label"]["value"] == "strong"
    assert metrics_by_key["label"]["verifiable"] is False

    # Query filtering & unknown asset_id -> ERR_ASSET_NOT_FOUND
    by_query = get_asset_fact_for_mcp(tmp_path, query="Ours f1")
    assert len(by_query["assets"]) == 1
    assert by_query["assets"][0]["asset_id"] == v2_aid
    with pytest.raises(AssetError) as missing_asset:
        get_asset_fact_for_mcp(tmp_path, asset_id="nonexistent_aid")
    assert missing_asset.value.code == "ERR_ASSET_NOT_FOUND"

    # 3. pf assets (get_asset_facts) remains isolated on v1 manifest & enforces v1 tamper gate
    pf_v1 = get_asset_facts(tmp_path, asset_id="tbl_v1")
    assert pf_v1.assets[0]["metrics"][0]["value"] == 0.77
    v1_path.write_text(
        v1_path.read_text(encoding="utf-8").replace("0.77", "0.99"), encoding="utf-8"
    )
    with pytest.raises(AssetError) as tampered:
        get_asset_facts(tmp_path, asset_id="tbl_v1")
    assert tampered.value.code == "ERR_MANIFEST_CHANGED"


def _make_minimal_xlsx_bytes(sheet_xml: bytes, *, extra_entries: int = 0) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>',
        )
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/></Relationships>',
        )
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        for idx in range(extra_entries):
            zf.writestr(f"xl/extra_{idx}.txt", b"ok")
    return buf.getvalue()


def test_p1_4_xlsx_zip_bomb_and_p2_3_4_parse_errors_return_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import paperflow.metrics as metrics_mod

    init_workspace(tmp_path)
    bus = WorkspaceEventBus(tmp_path)
    task_mgr = TaskManager(tmp_path, bus)
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(metrics_router(WorkspaceBinding.create(tmp_path), bus, task_mgr))

    # 1. Excess zip entries -> 422 ERR_METRICS_PARSE_FAILED
    many_entries_xlsx = _make_minimal_xlsx_bytes(
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>',
        extra_entries=10,
    )
    monkeypatch.setattr(metrics_mod, "MAX_XLSX_ENTRIES", 5)
    with pytest.raises(MetricsError) as entries_exc:
        import_metrics_file(tmp_path, filename="bomb_entries.xlsx", content=many_entries_xlsx)
    assert entries_exc.value.code == "ERR_METRICS_PARSE_FAILED"
    with TestClient(app) as client:
        xlsx_http = client.post(
            "/api/metrics/import",
            files={
                "file": (
                    "bomb_entries.xlsx",
                    many_entries_xlsx,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert xlsx_http.status_code == 422
        assert xlsx_http.json()["error_code"] == "ERR_METRICS_PARSE_FAILED"
    monkeypatch.undo()

    # 2. High compression ratio (> MAX_XLSX_COMPRESSION_RATIO) -> 422 ERR_METRICS_PARSE_FAILED
    # > 200KB of identical bytes compresses well below 2KB (> 100x ratio)
    repetitive_xml = (
        b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + b" " * (200 * 1024)
        + b"</sheetData></worksheet>"
    )
    ratio_bomb_xlsx = _make_minimal_xlsx_bytes(repetitive_xml)
    with pytest.raises(MetricsError) as ratio_exc:
        import_metrics_file(tmp_path, filename="bomb_ratio.xlsx", content=ratio_bomb_xlsx)
    assert ratio_exc.value.code == "ERR_METRICS_PARSE_FAILED"

    # 3. The streaming guard checks actual reads independently of the preflight metadata.
    monkeypatch.setattr(metrics_mod, "MAX_XLSX_ENTRY_UNCOMPRESSED_BYTES", 512)
    monkeypatch.setattr(metrics_mod, "MAX_XLSX_COMPRESSION_RATIO", 100000)
    original_infolist = zipfile.ZipFile.infolist

    def understated_entries(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
        from copy import copy

        entries = [copy(info) for info in original_infolist(archive)]
        for entry in entries:
            entry.file_size = min(entry.file_size, 512)
        return entries

    monkeypatch.setattr(zipfile.ZipFile, "infolist", understated_entries)
    with pytest.raises(MetricsError) as cap_exc:
        import_metrics_file(tmp_path, filename="bomb_cap.xlsx", content=ratio_bomb_xlsx)
    assert cap_exc.value.code == "ERR_METRICS_PARSE_FAILED"
    assert "实际解压体积" in str(cap_exc.value)
    monkeypatch.undo()

    try:
        with TestClient(app) as client:
            # 4. P2-3: csv.Error (e.g. field exceeds limit) -> 422 ERR_METRICS_PARSE_FAILED
            import csv as _csv

            prev_limit = _csv.field_size_limit(8)
            try:
                bad_csv = client.post(
                    "/api/metrics/import",
                    files={"file": ("bad.csv", b"model,f1\nOurs,123456789012345\n", "text/csv")},
                )
            finally:
                _csv.field_size_limit(prev_limit)
            assert bad_csv.status_code == 422
            assert bad_csv.json()["error_code"] == "ERR_METRICS_PARSE_FAILED"

            # 5. P2-4: JSON with empty/invalid column definition -> 422 ERR_METRICS_PARSE_FAILED
            bad_json = client.post(
                "/api/metrics/import",
                files={
                    "file": (
                        "bad_cols.json",
                        json.dumps(
                            {
                                "columns": [{"key": "   ", "unit": "ratio"}],
                                "rows": [{"row_id": "Ours", "values": {"f1": 0.9}}],
                            }
                        ).encode("utf-8"),
                        "application/json",
                    )
                },
            )
            assert bad_json.status_code == 422
            assert bad_json.json()["error_code"] == "ERR_METRICS_PARSE_FAILED"
    finally:
        task_mgr.shutdown()
        bus.close_all()


def test_metrics_step_b_failure_surfaces_pending_publish_warning_in_health_and_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from paperflow.api.app import create_app

    init_workspace(tmp_path)

    def _fail_write(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full on mirror write")

    monkeypatch.setattr("paperflow.metrics._write_manifest_file_atomic", _fail_write)
    res = import_metrics_file(
        tmp_path,
        filename="m.csv",
        content=b"model,f1\nOurs,0.92\n",
        primary_key_column="model",
    )
    assert res.projection_pending is True
    monkeypatch.undo()

    # Simulate failed Step B projection recovery during startup
    monkeypatch.setattr("paperflow.metrics._write_manifest_file_atomic", _fail_write)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        h_body = health.json()
        assert h_body["degraded"] is True
        assert any("pending_publish=1" in w for w in h_body["warnings"])

        doc = client.get("/api/doctor")
        assert doc.status_code == 200
        d_body = doc.json()
        assert any(
            c["name"] == "Startup recovery" and "pending_publish=1" in c["detail"]
            for c in d_body["checks"]
        )


def test_startup_projection_io_failure_marks_previously_published_revision_pending(
    tmp_path: Path,
) -> None:
    from paperflow.api.app import create_app

    init_workspace(tmp_path)
    imported = import_metrics_file(
        tmp_path, filename="trial.csv", content=b"model,f1\nOurs,0.92\n",
        primary_key_column="model",
    )
    assert not imported.projection_pending
    projection = tmp_path / ".paperflow" / "results_manifest.json"
    original = projection.read_bytes()
    projection.unlink()
    projection.mkdir()

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        health = client.get("/api/health").json()
        assert health["degraded"]
        assert any("pending_publish=1" in warning for warning in health["warnings"])
        doctor = client.get("/api/doctor").json()
        assert any("pending_publish=1" in check["detail"] for check in doctor["checks"])

        projection.rmdir()
        table = client.get("/api/metrics/tables/trial").json()
        assert not table["projection_pending"]
        assert table["manifest_sha256"] == imported.manifest_sha256
        assert projection.read_bytes() == original
        assert not client.get("/api/health").json()["degraded"]
