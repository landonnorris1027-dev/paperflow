"""M4 integration tests for FastAPI wiring, startup recovery, MCP tools, and SSE topics."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import struct
import zlib
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import ensure_v2_m4_schema
from paperflow.core.events import ALL_SSE_TOPICS, WorkspaceEventBus, parse_topics_query
from paperflow.engines.assets import register_results_manifest
from paperflow.mcp_server.server import create_server
from paperflow.metrics import canonical_manifest_json, encode_metric_asset_id, import_metrics_file
from paperflow.worktree import ensure_git_workspace


def _make_png_bytes(width: int = 4, height: int = 4) -> bytes:
    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + (b"\xff\x00\x00" * width) for _ in range(height))
    idat = zlib.compress(raw)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def _setup_v2_workspace(root: Path, text: str = "# Results\n\nInitial text.\n") -> None:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(text, encoding="utf-8", newline="\n")
    ensure_git_workspace(root)


def test_web_mode_mounts_all_m4_routes_and_asset_deprecation_headers(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    app = create_app(tmp_path, desktop_mode=False)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        # Metrics endpoints
        tables_resp = client.get("/api/metrics/tables")
        assert tables_resp.status_code == 200
        assert tables_resp.json()["tables"] == []
        assert "event_cursor" in tables_resp.json()

        csv_bytes = b"method,f1\nours,93.5\n"
        imp_resp = client.post(
            "/api/metrics/import",
            files={"file": ("bench.csv", csv_bytes, "text/csv")},
        )
        assert imp_resp.status_code == 200
        assert imp_resp.json()["table"]["table_id"] == "bench"

        # Figures endpoints
        figs_resp = client.get("/api/figures")
        assert figs_resp.status_code == 200
        assert figs_resp.json()["figures"] == []

        up_resp = client.post(
            "/api/figures",
            files={"file": ("arch.png", _make_png_bytes(), "image/png")},
            data={"caption": "Architecture"},
        )
        assert up_resp.status_code == 201
        fig_key = up_resp.json()["figure"]["fig_key"]
        assert fig_key == "fig:arch"
        assert client.get(f"/api/figures/{fig_key}/file").status_code == 200

        # Agent options & probe mounted in Web mode (desktop_mode=False)
        opts_resp = client.get("/api/agent/options")
        assert opts_resp.status_code == 200
        opts_body = opts_resp.json()
        assert opts_body["ok"] is True
        runner_names = {entry["runner"] for entry in opts_body["runners"]}
        assert {"codex", "claude_code", "cursor", "openai_compat"}.issubset(runner_names)

        probe_resp = client.post("/api/agent/probe", json={"runner": "codex"})
        assert probe_resp.status_code == 200
        assert probe_resp.json()["runner"] == "codex"

        # Task SSE & retry endpoints mounted (honest 404 when task does not exist)
        sse_missing = client.get("/api/tasks/nonexistent-task/events")
        assert sse_missing.status_code == 404
        assert sse_missing.json()["error_code"] == "ERR_SSE_TASK_NOT_FOUND"

        retry_missing = client.post("/api/tasks/nonexistent-task/retry", json={})
        assert retry_missing.status_code == 404
        assert retry_missing.json()["error_code"] == "ERR_TASK_NOT_FOUND"

        # Deprecated v1 /api/assets headers point to /api/metrics/*
        v1_assets = client.get("/api/assets")
        assert v1_assets.headers.get("Deprecation") == "true"
        assert v1_assets.headers.get("X-PaperFlow-Replaced-By") == "/api/metrics/tables"


def test_startup_lifespan_recovers_pending_metrics_projection(tmp_path: Path) -> None:
    _setup_v2_workspace(tmp_path)
    ensure_v2_m4_schema(tmp_path)
    import_metrics_file(tmp_path, filename="ablation.csv", content=b"variant,acc\nfull,95.1\n")

    manifest_path = tmp_path / ".paperflow" / "results_manifest.json"
    assert manifest_path.is_file()
    original_bytes = manifest_path.read_bytes()

    # Simulate crash between Step A commit and Step B file replacement:
    # mark pending_publish=1 in SQLite and corrupt/delete disk projection.
    with closing(
        connect_database(database_path(tmp_path), load_vector=False, must_exist=True)
    ) as conn:
        conn.execute("UPDATE metrics_manifest_state SET pending_publish = 1 WHERE id = 1")
        conn.commit()
    manifest_path.write_text('{"stale":true}', encoding="utf-8")

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        resp = client.get("/api/metrics/tables")
        assert resp.status_code == 200

    assert manifest_path.read_bytes() == original_bytes
    with closing(
        connect_database(database_path(tmp_path), load_vector=False, must_exist=True)
    ) as conn:
        pending = conn.execute(
            "SELECT pending_publish FROM metrics_manifest_state WHERE id = 1"
        ).fetchone()[0]
        assert pending == 0


def test_mcp_get_asset_fact_v2_vs_v1_and_figure_tools(tmp_path: Path) -> None:
    # Part 1: v1 fallback when metrics_manifest_state has no row
    v1_ws = tmp_path / "v1_ws"
    init_workspace(v1_ws)
    (v1_ws / "artifacts").mkdir(parents=True, exist_ok=True)
    (v1_ws / "artifacts" / "results_manifest.json").write_text(
        json.dumps(
            {
                "version": 1,
                "assets": [
                    {
                        "asset_id": "tbl_v1",
                        "source_file": "artifacts/tbl_v1.csv",
                        "description": "Legacy table",
                        "metrics": [
                            {
                                "metric_key": "r2",
                                "value": 0.77,
                                "unit": "dimensionless",
                                "stat_method": "OLS",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    register_results_manifest(v1_ws)
    # Write a fake .paperflow/results_manifest.json on disk; MCP must ignore disk mirror!
    (v1_ws / ".paperflow" / "results_manifest.json").write_text(
        '{"version":2,"tables":[]}',
        encoding="utf-8",
    )

    mcp_v1 = create_server(workspace=v1_ws, slot=None, read_only=True)
    tools_v1 = {
        t.name if hasattr(t, "name") else str(t) for t in asyncio.run(mcp_v1.list_tools())
    }
    expected_tools = {
        "search_library",
        "read_ref_page",
        "get_asset_fact",
        "list_figures",
        "get_figure",
    }
    assert expected_tools.issubset(tools_v1)

    _, v1_fact = asyncio.run(mcp_v1.call_tool("get_asset_fact", {"asset_id": "tbl_v1"}))
    assert v1_fact["ok"] is True
    assert "manifest_version" not in v1_fact
    assert v1_fact["manifest_locked"] is True
    assert v1_fact["assets"][0]["metrics"][0]["value"] == 0.77

    # Part 2: v2 committed SQLite truth (ignores disk mirror) + figure tools
    v2_ws = tmp_path / "v2_ws"
    _setup_v2_workspace(v2_ws)
    res = import_metrics_file(
        v2_ws,
        filename="summary.csv",
        content=b"model,accuracy\nours,94.2\n",
        column_metadata={"accuracy": {"unit": "%", "stat_method": "mean"}},
    )
    row_id = res.table.rows[0].row_id
    asset_id = encode_metric_asset_id("summary", row_id)

    # Corrupt disk mirror; MCP must read committed SQLite snapshot
    (v2_ws / ".paperflow" / "results_manifest.json").write_text(
        canonical_manifest_json([])[0],
        encoding="utf-8",
    )

    with TestClient(create_app(v2_ws), base_url="http://127.0.0.1") as client:
        up = client.post(
            "/api/figures",
            files={"file": ("pipeline.png", _make_png_bytes(8, 6), "image/png")},
            data={"caption": "Pipeline overview", "ai_summary": "Shows two stages"},
        )
        assert up.status_code == 201

    mcp_v2 = create_server(workspace=v2_ws, slot=None, read_only=True)
    _, v2_fact = asyncio.run(mcp_v2.call_tool("get_asset_fact", {"asset_id": asset_id}))
    assert v2_fact["ok"] is True
    assert v2_fact["manifest_version"] == 2
    assert v2_fact["assets"][0]["values"]["accuracy"] == 94.2

    _, figs_res = asyncio.run(mcp_v2.call_tool("list_figures", {}))
    assert figs_res["ok"] is True
    assert len(figs_res["figures"]) == 1
    assert figs_res["figures"][0]["fig_key"] == "fig:pipeline"
    assert figs_res["figures"][0]["fig_num"] == 1

    _, fig_res = asyncio.run(mcp_v2.call_tool("get_figure", {"fig_key": "fig:pipeline"}))
    assert fig_res["ok"] is True
    assert fig_res["fig_key"] == "fig:pipeline"
    assert fig_res["fig_num"] == 1
    assert Path(fig_res["resolved_file_path"]).is_file()

    _, fig_missing = asyncio.run(mcp_v2.call_tool("get_figure", {"fig_key": "fig:missing"}))
    assert fig_missing["ok"] is False
    assert fig_missing["error_code"] == "ERR_FIGURE_NOT_FOUND"


def test_sse_events_topics_include_figures_and_metrics(tmp_path: Path) -> None:
    assert {"metrics", "figures"}.issubset(ALL_SSE_TOPICS)
    assert parse_topics_query("figures,metrics") == frozenset({"figures", "metrics"})

    bus = WorkspaceEventBus(tmp_path)

    async def _exercise() -> tuple[list[str], list[str]]:
        loop = asyncio.get_running_loop()
        fig_sub = bus.subscribe(loop, topics=frozenset({"figures"}))
        met_sub = bus.subscribe(loop, topics=frozenset({"metrics"}))
        try:
            bus.publish_invalidated(["/api/figures", "/api/metrics/tables"])
            bus.publish(
                "metrics.drift_detected",
                {"table_id": "bench", "manifest_sha256": "a" * 64, "affected_count": 1},
            )
            fig_frames: list[str] = []
            met_frames: list[str] = []
            while not fig_sub.queue.empty():
                item = fig_sub.queue.get_nowait()
                if item is not None:
                    fig_frames.append(item)
            while not met_sub.queue.empty():
                item = met_sub.queue.get_nowait()
                if item is not None:
                    met_frames.append(item)
            return fig_frames, met_frames
        finally:
            bus.unsubscribe(fig_sub)
            bus.unsubscribe(met_sub)

    fig_frames, met_frames = asyncio.run(_exercise())
    assert len(fig_frames) == 2  # stream.connected + filtered resource.invalidated
    assert "/api/figures" in fig_frames[1]
    assert "/api/metrics/tables" not in fig_frames[1]

    assert len(met_frames) == 3  # stream.connected + resource.invalidated + metrics.drift_detected
    assert "/api/metrics/tables" in met_frames[1]
    assert "/api/figures" not in met_frames[1]
    assert "metrics.drift_detected" in met_frames[2]


def test_audit_async_reads_v2_metrics_when_present(tmp_path: Path) -> None:
    _setup_v2_workspace(
        tmp_path,
        text="<!-- pf:sec=res -->\n# Results\n\nOur precision = 92% mean on the benchmark.\n",
    )
    import_metrics_file(
        tmp_path,
        filename="bench.csv",
        content=b"method,precision\nours,92\n",
        column_metadata={"precision": {"unit": "%", "stat_method": "mean"}},
    )
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        run_resp = client.post("/api/audit/run", json={"mode": "fact_check"})
        assert run_resp.status_code == 202
        # Verify annotations endpoint works cleanly with v2 metrics state
        ann_resp = client.get("/api/audit/annotations")
        assert ann_resp.status_code == 200
        with closing(sqlite3.connect(database_path(tmp_path))) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0].lower() == "ok"
