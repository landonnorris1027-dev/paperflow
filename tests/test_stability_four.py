"""Stability batch 4 comprehensive regression, cross-task, and security suite."""

# ruff: noqa: RUF001

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import struct
import threading
import time
import zlib
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core import agent_settings, agent_status
from paperflow.core.agent_programs import Program
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import ensure_v2_m4_schema
from paperflow.core.models import AgentRunnerKind as Kind
from paperflow.engines.outline import DEFAULT_OUTLINE_PATH
from paperflow.engines.refs import import_library
from paperflow.engines.search import index_library
from paperflow.figures import upload_figure
from paperflow.mcp_server.server import create_server
from paperflow.worktree import ensure_git_workspace

FASTEMBED_CACHE = Path(os.environ.get("FASTEMBED_CACHE_PATH", r"D:\AppTemp\T3Code\fastembed_cache"))


def _make_png(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    """Create a minimal deterministic valid PNG with distinct pixel bytes."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    raw_row = b"\x00" + bytes(rgba) * width
    raw = raw_row * height
    ihdr = struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _create_pdf(path: Path, pages: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:  # type: ignore[no-untyped-call]
        for text in pages:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        path.write_bytes(doc.tobytes())


def _setup_pure_v2_workspace(root: Path, paper_text: str) -> None:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(paper_text, encoding="utf-8", newline="\n")
    ensure_git_workspace(root)
    ensure_v2_m4_schema(root)


def _import_two_refs(root: Path) -> None:
    refs_dir = root / "refs"
    pdfs_dir = refs_dir / "pdfs"
    _create_pdf(
        pdfs_dir / "Smith2024.pdf",
        ["Smith et al. introduce retrieval calibration for long-context scientific QA."],
    )
    _create_pdf(
        pdfs_dir / "Doe2025.pdf",
        ["Doe et al. analyze latency optimization and throughput scaling in transformers."],
    )
    bib = (
        "@article{Smith2024,\n"
        "  author = {Alice Smith},\n"
        "  title = {Retrieval Calibration Study},\n"
        "  year = {2024},\n"
        "  journal = {ACL}\n"
        "}\n"
        "@article{Doe2025,\n"
        "  author = {Bob Doe},\n"
        "  title = {Latency Optimization Scaling},\n"
        "  year = {2025},\n"
        "  journal = {NeurIPS}\n"
        "}\n"
    )
    (refs_dir / "references.bib").write_text(bib, encoding="utf-8", newline="\n")
    import_library(
        root,
        source="dir",
        bib_path=str(refs_dir / "references.bib"),
        pdf_dir=str(pdfs_dir),
    )


class _MultimodalMockServer:
    def __init__(self, reply_text: str = "Observed distinct figure image.") -> None:
        self.reply_text = reply_text
        self.requests: list[dict[str, Any]] = []
        self.auth_headers: list[str] = []
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                del format, args

            def do_GET(self) -> None:
                if self.path.endswith("/models"):
                    body = json.dumps({"data": [{"id": "gpt-4o-mini"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                payload = json.loads(raw.decode("utf-8"))
                server_ref.auth_headers.append(self.headers.get("Authorization", ""))
                server_ref.requests.append(payload)
                resp = {
                    "id": "chatcmpl-mm",
                    "choices": [{"message": {"content": server_ref.reply_text}}],
                }
                encoded = json.dumps(resp, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}/v1"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _MultimodalMockServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def _wait_terminal_task(client: TestClient, task_id: str, timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f"/api/tasks/{task_id}")
        assert res.status_code == 200
        data = res.json()
        if data["task"]["status"] in {"succeeded", "failed", "aborted"}:
            return data
        time.sleep(0.05)
    raise AssertionError(f"Task {task_id} did not finish within {timeout}s")


@pytest.fixture(autouse=True)
def isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_settings, "machine_root", lambda: tmp_path / "profile")
    agent_status.invalidate()


# ---------------------------------------------------------------------------
# Task 17: Pure v2 manuscript/ literature search & v1 strict slot boundary
# ---------------------------------------------------------------------------


def test_task17_pure_v2_manuscript_search_scopes_and_edge_states(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(FASTEMBED_CACHE))
    _setup_pure_v2_workspace(
        tmp_path,
        "<!-- pf:sec=sec-intro -->\n# Introduction\nCalibration [@Smith2024].\n\n"
        "<!-- pf:sec=sec-empty -->\n# Discussion\nNo citations here yet.\n",
    )
    assert not (tmp_path / DEFAULT_OUTLINE_PATH).exists()

    app = create_app(tmp_path, offline=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # 1. Empty library -> clean status_reason="no_references" without crash
        empty_res = client.post("/api/search", json={"query": "calibration", "top_k": 5})
        assert empty_res.status_code == 200
        assert empty_res.json()["status_reason"] == "no_references"
        assert empty_res.json()["hits"] == []

        # 2. Import 2 refs with PDFs, index with deterministic backend or FastEmbed
        _import_two_refs(tmp_path)
        status_before = client.get("/api/search/status").json()
        assert status_before["index"]["state"] == "empty"
        assert status_before["index"]["references"] == 2
        assert status_before["index"]["references_with_pdf"] == 2

        # Searching before build gives actionable 409 ERR_INDEX_NOT_BUILT
        not_built = client.post("/api/search", json={"query": "calibration", "top_k": 5})
        assert not_built.status_code == 409
        assert not_built.json()["error_code"] == "ERR_INDEX_NOT_BUILT"

        # The real index build requires the FastEmbed E5-small ONNX model; skip
        # cleanly when the cache is not pre-populated (e.g., hosted CI runners).
        fastembed_ok = FASTEMBED_CACHE.exists() and any(FASTEMBED_CACHE.rglob("*.onnx"))
        if not fastembed_ok:
            pytest.skip("FastEmbed E5-small cache is not pre-populated.")

        # Build index through real POST /api/search/index + poll /api/jobs/{id}
        idx_res = client.post("/api/search/index", json={"force": False})
        assert idx_res.status_code == 202
        job_id = idx_res.json()["job"]["job_id"]
        idx_deadline = time.monotonic() + 30.0
        job_state = {}
        while time.monotonic() < idx_deadline:
            job_resp = client.get(f"/api/jobs/{job_id}")
            assert job_resp.status_code == 200, job_resp.text
            job_state = job_resp.json()["job"]
            if job_state["status"] in {"succeeded", "failed"}:
                break
            time.sleep(0.05)
        assert job_state["status"] == "succeeded"

        status_ready = client.get("/api/search/status").json()
        assert status_ready["index"]["state"] == "ready"
        assert status_ready["index"]["chunks"] > 0

        # Workspace full search without slot_id
        if fastembed_ok:
            # Workspace full search without slot_id
            ws_res = client.post("/api/search", json={"query": "latency scaling", "top_k": 5})
            assert ws_res.status_code == 200
            ws_body = ws_res.json()
            assert ws_body["scope"] == "workspace"
            assert ws_body["slot_id"] is None
            assert len(ws_body["hits"]) >= 1
            hit = ws_body["hits"][0]
            assert hit["title"]
            assert hit["pdf_available"] is True
            assert hit["pdf_status"] == "available"
            assert hit["match_reason"]

            empty = client.post("/api/search", json={"scope":"selected","query":"calibration"})
            assert empty.json()["status_reason"] == "no_selected_refs"
            assert empty.json()["hits"] == []
            # Selected refs scope narrows strictly
            sel_res = client.post(
                "/api/search",
                json={
                    "scope": "selected",
                    "allowed_refs": ["Smith2024", "DeletedRef999"],
                    "query": "calibration",
                    "top_k": 5,
                },
            )
            assert sel_res.status_code == 200
            sel_body = sel_res.json()
            assert sel_body["scope"] == "selected"
            assert sel_body["applied_whitelist"] == ["Smith2024"]
            assert sel_body["ignored_allowed_refs"] == ["DeletedRef999"]
            assert all(h["cite_key"] == "Smith2024" for h in sel_body["hits"])

            # Section context scope with citation vs without citations
            sec_res = client.post(
                "/api/search",
                json={
                    "scope": "section",
                    "section_id": "sec-intro",
                    "query": "calibration",
                    "top_k": 5,
                },
            )
            assert sec_res.status_code == 200
            assert sec_res.json()["section_cited_refs"] == ["Smith2024"]
            assert (
                sec_res.json()["hits"][0]["cited_in_section"] is True
                or sec_res.json()["hits"]
            )
            assert all(h["cited_in_section"] is True for h in sec_res.json()["hits"])

            empty_sec = client.post(
                "/api/search",
                json={
                    "scope": "section",
                    "section_id": "sec-empty",
                    "query": "calibration",
                    "top_k": 5,
                },
            )
            assert empty_sec.status_code == 200
            assert empty_sec.json()["status_reason"] == "no_section_refs"
            assert empty_sec.json()["hits"] == []

            # Add an unindexed ref row -> status becomes stale cleanly
            with closing(connect_database(database_path(tmp_path), must_exist=True)) as conn:
                conn.execute(
                    "INSERT INTO references_meta("
                    "cite_key, title, authors_json, bibtex_raw, pdf_sha256"
                    ") VALUES ('New2026', 'New Paper', '[]', '@article{New2026,}', ?)",
                    ("a" * 64,),
                )
                conn.commit()
            stale_status = client.get("/api/search/status").json()
            assert stale_status["index"]["state"] == "stale"
            assert "New2026" in stale_status["index"]["unindexed_pdf_refs"]

            # Delete disk PDF for Smith2024 -> status detects missing_file
            smith_pdf = tmp_path / "refs" / "pdfs" / "Smith2024.pdf"
            if smith_pdf.is_file():
                smith_pdf.unlink()
            missing_pdf_search = client.post(
                "/api/search",
                json={
                    "scope": "selected",
                    "allowed_refs": ["Smith2024"],
                    "query": "calibration",
                    "top_k": 5,
                },
            )
            assert missing_pdf_search.status_code == 200
            assert missing_pdf_search.json()["status_reason"] == "no_valid_pdf"
            assert missing_pdf_search.json()["missing_pdf_refs"] == ["Smith2024"]
        assert fastembed_ok


def test_task17_legacy_v1_strict_slot_authorization_preserved(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    (tmp_path / "draft_md").mkdir(parents=True, exist_ok=True)
    (tmp_path / "draft_md" / "draft.md").write_text(
        "<!-- SLOT_START: s1 -->\nHello.\n<!-- SLOT_END: s1 -->\n",
        encoding="utf-8",
        newline="\n",
    )
    (tmp_path / "prewrite").mkdir(parents=True, exist_ok=True)
    (tmp_path / "prewrite" / "outline.yaml").write_text(
        "version: 1\nslots:\n  s1:\n    language: en\n    word_budget: 200\n"
        "    topic_sentence: Topic.\n    closing_bridge: Bridge.\n"
        "    allowed_refs:\n      - Smith2024\n",
        encoding="utf-8",
        newline="\n",
    )
    app = create_app(tmp_path, offline=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # Pure v1 MUST reject search without slot_id
        missing_slot = client.post("/api/search", json={"query": "topic", "top_k": 5})
        assert missing_slot.status_code == 422
        assert missing_slot.json()["error_code"] == "ERR_SLOT_CONTEXT"

        # Reject mixing slot_id with non-slot scope
        conflict = client.post(
            "/api/search",
            json={"slot_id": "s1", "scope": "workspace", "query": "topic", "top_k": 5},
        )
        assert conflict.status_code == 422
        assert conflict.json()["error_code"] == "ERR_SEARCH_SCOPE_CONFLICT"


# ---------------------------------------------------------------------------
# Task 18: Experiment readiness, Chinese/English binding, unit semantics, coverage & auto-recheck
# ---------------------------------------------------------------------------


def test_task18_readiness_zero_coverage_chinese_binding_and_auto_reverify(tmp_path: Path) -> None:
    _setup_pure_v2_workspace(
        tmp_path,
        "<!-- pf:sec=sec-res -->\n# Results\n"
        "Alpha Accuracy (mean) 为92%。\n"
        "Alpha准确率Accuracy (mean) 为92%。\n"
        "For Alpha, the accuracy (mean) was 92%.\n"
        "Alpha F1 (mean) 为 0.92。\n"
        "Beta Accuracy (mean) 为 0.92。\n"
        "Alpha Latency (mean) was 12 ms.\n"
        "Beta Latency (mean) was 15 ms.\n",
    )
    csv_bytes = (
        b"Model,Accuracy,F1,Latency\n"
        b"Alpha,92,0.92,12\n"
        b"Beta,92,0.92,N/A\n"
    )
    app = create_app(tmp_path, offline=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        # 1. Import raw CSV without metadata -> readiness MUST be not_ready, NOT hidden
        imp = client.post(
            "/api/metrics/import",
            data={"table_id": "bench"},
            files={"file": ("bench.csv", csv_bytes, "text/csv")},
        )
        assert imp.status_code == 200
        body = imp.json()
        assert body["readiness"]["status"] == "not_ready"
        assert body["readiness"]["verifiable_cells"] == 0
        assert "missing_unit" in body["readiness"]["skip_reasons"]
        assert "missing_stat_method" in body["readiness"]["skip_reasons"]

        # Coverage before metadata MUST show zero_coverage, pass_rate=None, skipped_items!
        audit_before = client.get("/api/audit/annotations").json()
        cov_before = audit_before["metric_coverage"]
        assert cov_before["status"] == "zero_coverage"
        assert cov_before["numerator_compared"] == 0
        assert cov_before["denominator_claims"] == 7
        assert cov_before["pass_rate"] is None
        assert cov_before["skipped_missing_metadata_count"] >= 5

        # 2. Patch unit & stat_method cleanly:
        # - Accuracy: %, mean (percentage)
        # - F1: dimensionless, mean (explicit dimensionless)
        # - Latency: ms, mean (physical_unit, Beta has invalid_value "N/A")
        alpha_row_id = body["table"]["rows"][0]["row_id"]
        patch_res = client.patch(
            "/api/metrics/tables/bench",
            json={
                "expected_manifest_sha256": body["manifest_sha256"],
                "updates": [
                    {
                        "row_id": alpha_row_id,
                        "column": "Accuracy",
                        "value": 92,
                        "unit": "%",
                        "stat_method": "mean",
                    },
                    {
                        "row_id": alpha_row_id,
                        "column": "F1",
                        "value": 0.92,
                        "unit": "dimensionless",
                        "stat_method": "mean",
                    },
                    {
                        "row_id": alpha_row_id,
                        "column": "Latency",
                        "value": 12,
                        "unit": "ms",
                        "stat_method": "mean",
                    },
                ],
            },
        )
        assert patch_res.status_code == 200
        patched = patch_res.json()
        assert patched["readiness"]["status"] == "partial"
        assert "invalid_value" in patched["readiness"]["skip_reasons"]
        col_map = {c["column_key"]: c for c in patched["readiness"]["columns"]}
        assert col_map["Accuracy"]["unit_classification"] == "percentage"
        assert col_map["F1"]["unit_classification"] == "dimensionless"
        assert col_map["Latency"]["unit_classification"] == "physical_unit"
        assert col_map["Latency"]["invalid_cells"] == 1
        assert len(patched["affected_references"]) >= 4

        # Wait briefly for auto-scheduled non-blocking audit after PATCH
        deadline = time.monotonic() + 5.0
        annotations: list[dict[str, Any]] = []
        audit_after: dict[str, Any] = {}
        while time.monotonic() < deadline:
            audit_after = client.get("/api/audit/annotations").json()
            annotations = [a for a in audit_after["annotations"] if a["kind"] == "metric"]
            if len(annotations) >= 5:
                break
            time.sleep(0.05)

        by_target = {(a["target_text"], a["metric_ref"]["metric_key"]): a for a in annotations}
        assert by_target[("Alpha Accuracy (mean) 为92%。", "Accuracy")]["status"] == "verified"
        assert by_target[("Alpha准确率Accuracy (mean) 为92%。", "Accuracy")]["status"] == "verified"
        assert by_target[("For Alpha, the accuracy (mean) was 92%.", "Accuracy")]["status"] == (
            "verified"
        )
        assert by_target[("Alpha F1 (mean) 为 0.92。", "F1")]["status"] == "verified"
        # Beta claimed 0.92 vs table 92% -> MUST be MISMATCH (never equate 0.92 and 92%)
        assert by_target[("Beta Accuracy (mean) 为 0.92。", "Accuracy")]["status"] == "mismatch"
        assert by_target[("Alpha Latency (mean) was 12 ms.", "Latency")]["status"] == "verified"

        # Beta Latency = N/A skipped cleanly with invalid_value reason in metric_coverage!
        cov_after = audit_after["metric_coverage"]
        assert cov_after["skipped_invalid_value_count"] == 1
        assert cov_after["skipped_items"][0]["row_id"] == body["table"]["rows"][1]["row_id"]
        assert cov_after["denominator_claims"] == 7
        assert cov_after["coverage_ratio"] == round(6 / 7, 4)
        assert cov_after["pass_rate"] == round(5 / 6, 4)
        assert cov_after["numerator_compared"] >= 5
        assert cov_after["pass_rate"] is not None


# ---------------------------------------------------------------------------
# Task 19: Capabilities, multimodal HTTP PNG SHA256, preview drift, MCP tool
# ---------------------------------------------------------------------------


def test_task19_capabilities_matrix_honest_classification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_pure_v2_workspace(tmp_path, "<!-- pf:sec=sec-m -->\n# Method\nText.\n")
    (tmp_path / ".paperflow" / "runtime.yaml").write_text(
        "version: 1\n"
        "default_runner: openai_compat\n"
        "openai_compat:\n"
        "  base_url: http://127.0.0.1:11434/v1\n"
        "  model: gpt-4o-mini\n"
        "  api_key: dummy-key\n",
        encoding="utf-8",
        newline="\n",
    )

    def fake_identify(k: Kind, cfg: Any = None, explicit: str | None = None) -> Program:
        del cfg, explicit
        if k == Kind.CODEX:
            return Program(
                path=r"C:\bin\codex.exe",
                launcher="codex",
                status="verified",
                source="path",
                verified_readonly=True,
            )
        if k == Kind.CLAUDE_CODE:
            return Program(
                path=r"C:\bin\claude.exe",
                launcher="claude",
                status="verified",
                source="path",
                verified_readonly=True,
            )
        if k == Kind.CURSOR:
            return Program(
                path=r"C:\bin\cursor.exe",
                launcher="cursor",
                status="verified",
                source="path",
                verified_readonly=True,
            )
        if k == Kind.OPENCODE:
            return Program(
                path=r"C:\bin\opencode.exe",
                launcher="opencode",
                status="verified",
                source="path",
            )
        if k == Kind.ANTIGRAVITY:
            return Program(
                path=r"C:\bin\agy.cmd",
                launcher="agy.cmd",
                status="launcher_only",
                source="path",
            )
        return Program(status="missing")

    monkeypatch.setattr(agent_status, "identify", fake_identify)
    agent_status.invalidate()

    app = create_app(tmp_path, offline=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        opts = client.get("/api/agent/options").json()
        by_runner = {r["runner"]: r for r in opts["runners"]}
        assert by_runner["openai_compat"]["capabilities"]["image"] == "supported_input"
        assert by_runner["codex"]["capabilities"]["image"] == "supported_input"
        assert by_runner["opencode"]["capabilities"]["image"] == "supported_readonly_tool"
        # .cmd cannot launch ACP natively -> marked unavailable honestly!
        assert by_runner["antigravity"]["capabilities"]["image"] == "unavailable"
        # text-only CLIs must NOT claim visual pixel access
        assert by_runner["claude_code"]["capabilities"]["image"] == "metadata_only"
        assert by_runner["cursor"]["capabilities"]["image"] == "metadata_only"

        # capability=image filters strictly to actual visual / scoped-tool runners
        img_only = client.get("/api/agent/options?capability=image").json()
        returned_runners = {r["runner"] for r in img_only["runners"]}
        assert returned_runners == {"openai_compat", "codex", "opencode"}


def test_task19_multimodal_http_distinct_png_sha256_and_preview_drift_and_redaction(
    tmp_path: Path,
) -> None:
    _setup_pure_v2_workspace(
        tmp_path,
        "<!-- pf:sec=sec-res -->\n# Results\nPlaceholder paragraph [Fig:fig:png-a].\n",
    )
    png_a = _make_png(16, 16, (255, 0, 0, 255))
    png_b = _make_png(16, 16, (0, 255, 0, 255))
    sha_a = hashlib.sha256(png_a).hexdigest()
    sha_b = hashlib.sha256(png_b).hexdigest()
    assert sha_a != sha_b

    # Identical captions on purpose — model MUST distinguish by real pixels!
    rec_a = upload_figure(
        tmp_path,
        filename="fig-a.png",
        data=png_a,
        caption="Ablation chart",
        fig_key="fig:png-a",
    )
    upload_figure(
        tmp_path,
        filename="fig-b.png",
        data=png_b,
        caption="Ablation chart",
        fig_key="fig:png-b",
    )
    fig_a_path = tmp_path / rec_a.file_path

    secret_key = "sk-test-secret-image-key-12345"
    with _MultimodalMockServer(
        "<<<PAPERFLOW_BODY>>>\n<!-- pf:sec=sec-res -->\n# Results\n"
        f"Observed red square in [Fig:fig:png-a]. {secret_key} "
        "data:image/png;base64,AAAA\n<<<END_PAPERFLOW_BODY>>>"
    ) as server:
        (tmp_path / ".paperflow" / "runtime.yaml").write_text(
            "version: 1\n"
            "default_runner: openai_compat\n"
            "openai_compat:\n"
            f"  base_url: {server.base_url}\n"
            "  model: gpt-4o-mini\n"
            f"  api_key: {secret_key}\n",
            encoding="utf-8",
            newline="\n",
        )
        app = create_app(tmp_path, offline=True)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            base_req = {
                "skill": "custom",
                "instruction": "/describe-figure describe Fig. 1",
                "runner": "openai_compat",
                "model": "gpt-4o-mini",
                "scope": {"section_id": "sec-res", "figure_keys": ["fig:png-a"]},
            }
            p1 = client.post("/api/tasks/preview", json=base_req).json()
            assert p1["image_capability"]["delivery_mode"] == "multimodal_image"
            assert p1["figures"][0]["sha256"] == sha_a

            # Changing model or figure selection changes preview_sha256
            p_other_fig = client.post(
                "/api/tasks/preview",
                json={**base_req, "scope": {"section_id": "sec-res", "figure_keys": ["fig:png-b"]}},
            ).json()
            assert p_other_fig["preview_sha256"] != p1["preview_sha256"]

            p_other_model = client.post(
                "/api/tasks/preview",
                json={**base_req, "model": "gpt-4o"},
            ).json()
            assert p_other_model["preview_sha256"] != p1["preview_sha256"]

            # Replacing PNG bytes on disk with same caption invalidates p1 preview -> 409!
            fig_a_path.write_bytes(png_b)
            stale_create = client.post(
                "/api/tasks",
                json={**base_req, "preview_sha256": p1["preview_sha256"]},
            )
            assert stale_create.status_code == 409
            assert stale_create.json()["error_code"] == "ERR_TASK_PREVIEW_CHANGED"

            # Re-preview after disk update captures sha_b and dispatches cleanly!
            p2 = client.post("/api/tasks/preview", json=base_req).json()
            assert p2["figures"][0]["sha256"] == sha_b
            assert p2["preview_sha256"] != p1["preview_sha256"]

            created = client.post(
                "/api/tasks",
                json={**base_req, "preview_sha256": p2["preview_sha256"]},
            )
            assert created.status_code == 202
            task_id = created.json()["task"]["task_id"]
            detail = _wait_terminal_task(client, task_id)
            assert detail["task"]["status"] == "succeeded"

            # Verify loopback server actually received multimodal content list with exact sha_b PNG!
            assert len(server.requests) == 1
            msg_content = server.requests[0]["messages"][0]["content"]
            assert isinstance(msg_content, list)
            text_parts = [p for p in msg_content if p["type"] == "text"]
            img_parts = [p for p in msg_content if p["type"] == "image_url"]
            assert len(text_parts) == 1
            assert len(img_parts) == 1
            data_url = img_parts[0]["image_url"]["url"]
            assert data_url.startswith("data:image/png;base64,")
            decoded = base64.b64decode(data_url.split(",", 1)[1])
            assert hashlib.sha256(decoded).hexdigest() == sha_b

            # Verify Task provenance recorded selected vs transmitted accurately
            prov = detail["task"]["image_provenance"]
            assert prov["image_input_mode"] == "multimodal_image"
            assert prov["transmitted_figures"] == ["fig:png-a"]
            assert prov["tool_authorized"] is False
            assert prov["tool_invoked"] is False
            assert prov["model_returned"] is True

            # Verify NO base64 & NO secret leaked into logs, run artifacts, or task detail
            raw_detail_text = json.dumps(detail, ensure_ascii=False)
            assert "data:image/png;base64," not in raw_detail_text
            assert secret_key not in raw_detail_text
            runs_dir = tmp_path / ".paperflow" / "runs"
            for run_file in runs_dir.rglob("*"):
                if run_file.is_file():
                    text = run_file.read_text(encoding="utf-8", errors="replace")
                    assert "data:image/png;base64," not in text
                    assert secret_key not in text


def test_task19_scoped_mcp_figure_tool_authorization_boundaries(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    (tmp_path / "figures").mkdir(parents=True, exist_ok=True)
    png_allowed = _make_png(8, 8, (10, 20, 30, 255))
    png_forbidden = _make_png(8, 8, (90, 90, 90, 255))
    (tmp_path / "figures" / "arch.png").write_bytes(png_allowed)
    (tmp_path / "figures" / "other.png").write_bytes(png_forbidden)
    sha_allowed = hashlib.sha256(png_allowed).hexdigest()
    sha_forbidden = hashlib.sha256(png_forbidden).hexdigest()

    # 1. Default server WITHOUT figure_auth MUST NOT expose read_figure_image
    srv_default = create_server(tmp_path, None, read_only=True)
    tools_default = {t.name for t in asyncio.run(srv_default.list_tools())}
    assert "read_figure_image" not in tools_default
    assert {"search_library", "read_ref_page", "get_asset_fact"} <= tools_default

    # 2. Scoped server WITH figure_auth restricts strictly to selected fig:arch
    grant_path = tmp_path / "grant.json"
    audit_log = tmp_path / "audit.jsonl"
    grant_payload = {
        "workspace": str(tmp_path.resolve()),
        "task_id": "t-123",
        "expires_at": "2099-01-01T00:00:00Z",
        "revoked": False,
        "allowed_fig_keys": ["fig:arch"],
        "figures": {
            "fig:arch": {
                "rel_path": "figures/arch.png",
                "sha256": sha_allowed,
                "mime_type": "image/png",
                "byte_size": len(png_allowed),
            },
            "fig:other": {
                "rel_path": "figures/other.png",
                "sha256": sha_forbidden,
                "mime_type": "image/png",
                "byte_size": len(png_forbidden),
            },
        },
        "audit_log_path": str(audit_log),
    }
    grant_path.write_text(json.dumps(grant_payload), encoding="utf-8", newline="\n")
    srv_scoped = create_server(tmp_path, None, read_only=True, figure_auth=grant_path)
    tools_scoped = {t.name for t in asyncio.run(srv_scoped.list_tools())}
    assert "read_figure_image" in tools_scoped

    async def _call(tool_name: str, args: dict[str, Any]) -> Any:
        return await srv_scoped.call_tool(tool_name, args)

    # Authorized figure succeeds with ImageContent & audit log
    ok_res = asyncio.run(_call("read_figure_image", {"fig_key": "fig:arch"}))
    contents = ok_res[0] if isinstance(ok_res, tuple) else ok_res
    assert any(getattr(c, "type", "") == "image" for c in contents)
    assert audit_log.is_file()
    assert '"fig_key": "fig:arch"' in audit_log.read_text(encoding="utf-8")

    # Unselected figure or path traversal MUST be rejected
    denied = asyncio.run(_call("read_figure_image", {"fig_key": "fig:other"}))
    assert "ERR_FIGURE_UNAUTHORIZED" in str(denied)
    traversal = asyncio.run(_call("read_figure_image", {"fig_key": "../other"}))
    assert "ERR_FIGURE_UNAUTHORIZED" in str(traversal)

    for patch in (
        {"workspace": str(tmp_path.parent)}, {"task_id": ""}, {"task_id": "other"},
        {"expires_at": "2000-01-01T00:00:00Z"}, {"expires_at": "2099-01-01"},
    ):
        grant_path.write_text(json.dumps({**grant_payload, **patch}), encoding="utf-8")
        assert "ERR_FIGURE" in str(asyncio.run(_call("read_figure_image", {"fig_key":"fig:arch"})))
    for override in ({"sha256": ""}, {"mime_type":"image/jpeg"}, {"rel_path":"../arch.png"}):
        entry = {**grant_payload["figures"]["fig:arch"], **override}
        payload = {**grant_payload, "figures": {"fig:arch": entry}}
        grant_path.write_text(json.dumps(payload), encoding="utf-8")
        srv_scoped = create_server(tmp_path, None, read_only=True, figure_auth=grant_path)
        assert "ERR_FIGURE" in str(asyncio.run(_call("read_figure_image", {"fig_key":"fig:arch"})))
    grant_path.write_text(json.dumps(grant_payload), encoding="utf-8")
    srv_scoped = create_server(tmp_path, None, read_only=True, figure_auth=grant_path)
    with (tmp_path / "figures" / "arch.png").open("wb") as handle:
        handle.truncate(10 * 1024 * 1024 + 1)
    too_large = asyncio.run(_call("read_figure_image", {"fig_key": "fig:arch"}))
    assert "ERR_FIGURE_TOO_LARGE" in str(too_large)
    (tmp_path / "figures" / "arch.png").write_bytes(png_forbidden)
    changed = asyncio.run(_call("read_figure_image", {"fig_key": "fig:arch"}))
    assert "ERR_FIGURE_CHANGED" in str(changed)
    # Revoked or expired grant MUST reject
    grant_payload["revoked"] = True
    grant_path.write_text(json.dumps(grant_payload), encoding="utf-8", newline="\n")
    revoked = asyncio.run(_call("read_figure_image", {"fig_key": "fig:arch"}))
    assert "ERR_FIGURE_AUTH_EXPIRED" in str(revoked)


@pytest.mark.parametrize("agent", ["opencode", "antigravity"])
def test_task19_acp_opencode_protocol_figure_tool_provenance_truthfulness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agent: str
) -> None:
    """Prove opencode ACP uses read_figure_image via --figure-auth and reports tool_invoked."""
    import sys

    from paperflow.core import agent_programs, agent_protocol

    _setup_pure_v2_workspace(
        tmp_path,
        "<!-- pf:sec=sec-res -->\n# Results\nFigure overview [Fig:fig:arch].\n",
    )
    png_arch = _make_png(10, 10, (10, 200, 90, 255))
    upload_figure(
        tmp_path,
        filename="arch.png",
        data=png_arch,
        caption="Architecture figure",
        fig_key="fig:arch",
    )

    fake_acp = tmp_path / "fake_opencode_acp.py"
    fake_acp.write_text(
        """
import asyncio
import json
import sys
from pathlib import Path

from paperflow.mcp_server.server import create_server

mode = sys.argv[1]
mcp_servers = []
while True:
    raw = sys.stdin.readline()
    if not raw:
        break
    msg = json.loads(raw)
    mid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        init_res = {"protocolVersion": 1, "agentCapabilities": {}}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": init_res}) + "\\n")
        sys.stdout.flush()
    elif method == "session/new":
        mcp_servers = params.get("mcpServers") or []
        sess_res = {
            "sessionId": "acp-sess-1",
            "models": {
                "currentModelId": "opencode/vision",
                "availableModels": [{"modelId": "opencode/vision"}],
            },
        }
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": sess_res}) + "\\n")
        sys.stdout.flush()
    elif method == "session/prompt":
        saw_image = False
        if mode == "invoke":
            pf = next(s for s in mcp_servers if s.get("name") == "paperflow_candidate")
            args = pf.get("args") or []
            assert "--figure-auth" in args, args
            grant_file = Path(args[args.index("--figure-auth") + 1])
            ws_dir = Path(args[args.index("--workspace") + 1])
            assert "--figures-only" in args
            srv = create_server(ws_dir, None, read_only=True,
                                figure_auth=grant_file, figures_only=True)
            assert [t.name for t in asyncio.run(srv.list_tools())] == ["read_figure_image"]
            res = asyncio.run(srv.call_tool("read_figure_image", {"fig_key": "fig:arch"}))
            contents = res[0] if isinstance(res, tuple) else res
            saw_image = any(getattr(c, "type", "") == "image" for c in contents)
        body_text = (
            "<<<PAPERFLOW_BODY>>>\\n"
            "<!-- pf:sec=sec-res -->\\n"
            "# Results\\n"
            f"Figure overview [Fig:fig:arch] verified (saw_image={saw_image}).\\n"
            "<<<END_PAPERFLOW_BODY>>>"
        )
        upd = {
            "sessionId": "acp-sess-1",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": body_text},
            },
        }
        upd_msg = {"jsonrpc": "2.0", "method": "session/update", "params": upd}
        sys.stdout.write(json.dumps(upd_msg) + "\\n")
        end_msg = {"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn"}}
        sys.stdout.write(json.dumps(end_msg) + "\\n")
        sys.stdout.flush()
""",
        encoding="utf-8",
        newline="\n",
    )

    invoke_flag = {"mode": "invoke"}

    def fake_identify(kind: Any, runtime: Any = None, executable: Any = None) -> Program:
        return Program(
            path=sys.executable,
            version="1.0.0-test",
            source="manual",
            detail="test shim",
            status="ready",
        )

    monkeypatch.setattr(agent_programs, "identify", fake_identify)
    monkeypatch.setattr(agent_status, "identify", fake_identify)
    monkeypatch.setattr(
        agent_protocol,
        "_argv",
        lambda config, runtime=None: [sys.executable, str(fake_acp), invoke_flag["mode"]],
    )

    (tmp_path / ".paperflow" / "runtime.yaml").write_text(
        "version: 1\n"
        f"default_runner: {agent}\n"
        "protocol:\n"
        f"  agent: {agent}\n"
        "  model: opencode/vision\n",
        encoding="utf-8",
        newline="\n",
    )

    app = create_app(tmp_path, offline=True)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        req = {
            "skill": "custom",
            "instruction": "/describe-figure describe Fig. 1",
            "runner": agent,
            "model": "opencode/vision",
            "scope": {"section_id": "sec-res", "figure_keys": ["fig:arch"]},
        }
        # 1. Agent actually calls read_figure_image via --figure-auth -> tool_invoked=True
        prev1 = client.post("/api/tasks/preview", json=req).json()
        assert prev1["image_capability"]["delivery_mode"] == "readonly_tool"
        t1 = client.post("/api/tasks", json={**req, "preview_sha256": prev1["preview_sha256"]})
        assert t1.status_code == 202, t1.text
        d1 = _wait_terminal_task(client, t1.json()["task"]["task_id"])
        assert d1["task"]["status"] == "succeeded", (d1["task"].get("error"), d1.get("logs"))
        prov1 = d1["task"]["image_provenance"]
        assert prov1["tool_authorized"] is True
        assert prov1["tool_invoked"] is True
        assert prov1["tool_read_figures"] == ["fig:arch"]
        assert prov1["transmitted_figures"] == []

        # 2. Agent does NOT call read_figure_image -> tool_invoked MUST remain False
        invoke_flag["mode"] = "ignore"
        prev2 = client.post("/api/tasks/preview", json=req).json()
        t2 = client.post("/api/tasks", json={**req, "preview_sha256": prev2["preview_sha256"]})
        assert t2.status_code == 202, t2.text
        d2 = _wait_terminal_task(client, t2.json()["task"]["task_id"])
        assert d2["task"]["status"] == "succeeded", (d2["task"].get("error"), d2.get("logs"))
        prov2 = d2["task"]["image_provenance"]
        assert prov2["tool_authorized"] is True
        assert prov2["tool_invoked"] is False
        assert prov2["tool_read_figures"] == []


def test_cross_task_v2_search_metrics_multimodal_worktree_accept_and_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(FASTEMBED_CACHE))
    _setup_pure_v2_workspace(
        tmp_path,
        "<!-- pf:sec=sec-res -->\n# Results\n"
        "Alpha Accuracy (mean) 为92%。参见 [@Smith2024] 与 [Fig:fig:arch]。\n",
    )
    _import_two_refs(tmp_path)
    if FASTEMBED_CACHE.exists() and any(FASTEMBED_CACHE.rglob("*.onnx")):
        index_library(tmp_path)

    png_arch = _make_png(12, 12, (20, 120, 220, 255))
    upload_figure(
        tmp_path,
        filename="arch.png",
        data=png_arch,
        caption="Architecture diagram",
        fig_key="fig:arch",
    )

    with _MultimodalMockServer(
        "<<<PAPERFLOW_BODY>>>\n<!-- pf:sec=sec-res -->\n# Results\n"
        "Alpha Accuracy (mean) 为92%（已更新图表描述 [Fig:fig:arch]）。参见 [@Smith2024]。\n"
        "<<<END_PAPERFLOW_BODY>>>"
    ) as server:
        (tmp_path / ".paperflow" / "runtime.yaml").write_text(
            "version: 1\n"
            "default_runner: openai_compat\n"
            "openai_compat:\n"
            f"  base_url: {server.base_url}\n"
            "  model: gpt-4o-mini\n"
            "  api_key: dummy-key\n",
            encoding="utf-8",
            newline="\n",
        )
        app = create_app(tmp_path, offline=True)
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            # 1. Import metrics CSV with explicit metadata -> verifies binding
            imp = client.post(
                "/api/metrics/import",
                data={"table_id": "bench"},
                files={"file": ("bench.csv", b"Model,Accuracy\nAlpha,92\n", "text/csv")},
            )
            assert imp.status_code == 200
            alpha_row = imp.json()["table"]["rows"][0]["row_id"]
            patch_res = client.patch(
                "/api/metrics/tables/bench",
                json={
                    "expected_manifest_sha256": imp.json()["manifest_sha256"],
                    "updates": [
                        {
                            "row_id": alpha_row,
                            "column": "Accuracy",
                            "value": 92,
                            "unit": "%",
                            "stat_method": "mean",
                        }
                    ],
                },
            )
            assert patch_res.status_code == 200
            assert patch_res.json()["readiness"]["status"] == "ready"

            # 2. Pure v2 search works alongside metrics & figures
            if FASTEMBED_CACHE.exists() and any(FASTEMBED_CACHE.rglob("*.onnx")):
                sr = client.post(
                    "/api/search",
                    json={
                        "scope": "section",
                        "section_id": "sec-res",
                        "query": "calibration",
                        "top_k": 5,
                    },
                )
                assert sr.status_code == 200
                assert sr.json()["hits"][0]["cite_key"] == "Smith2024"

            # 3. Preview + create /describe-figure task with multimodal image + table
            req = {
                "skill": "custom",
                "instruction": "/describe-figure describe Fig. 1",
                "runner": "openai_compat",
                "model": "gpt-4o-mini",
                "scope": {"section_id": "sec-res", "figure_keys": ["fig:arch"]},
                "ref_keys": ["Smith2024"],
                "metric_table_ids": ["bench"],
            }
            prev = client.post("/api/tasks/preview", json=req).json()
            assert prev["image_capability"]["delivery_mode"] == "multimodal_image"
            created = client.post(
                "/api/tasks",
                json={**req, "preview_sha256": prev["preview_sha256"]},
            )
            assert created.status_code == 202
            tid = created.json()["task"]["task_id"]
            detail = _wait_terminal_task(client, tid)
            assert detail["task"]["status"] == "succeeded"
            assert detail["task"]["image_provenance"]["transmitted_figures"] == ["fig:arch"]
            assert detail["diff_available"] is True

            # 4. Inspect diff -> accept -> verify updated manuscript -> undo -> restore!
            diff = client.get(f"/api/worktrees/{tid}/diff").json()
            assert diff["hunks"]
            acc = client.post(
                f"/api/worktrees/{tid}/accept",
                json={
                    "scope": "task",
                    "expected_base_commit": diff["base_commit"],
                    "expected_head_commit": diff["current_head_commit"],
                    "expected_doc_sha256": diff["current_doc_sha256"],
                },
            )
            assert acc.status_code == 200
            paper_file = tmp_path / "manuscript" / "paper.md"
            assert "已更新图表描述" in paper_file.read_text(encoding="utf-8")

            doc_after_accept = client.get("/api/document").json()["doc_sha256"]
            hist = client.get("/api/document/history").json()["commits"]
            commit_sha = hist[0]["commit_sha"]
            undo = client.post(
                "/api/worktrees/undo",
                json={
                    "commit_sha": commit_sha,
                    "expected_doc_sha256": doc_after_accept,
                },
            )
            assert undo.status_code == 200
            assert "已更新图表描述" not in paper_file.read_text(encoding="utf-8")



def test_codex_image_arguments_and_turn(tmp_path: Path) -> None:
    from paperflow.core.agent_protocol import _turn
    from paperflow.core.agent_runner import AgentImageAttachment, AgentRunError, CodexCliRunner
    from paperflow.core.models import ProtocolAgentConfig

    (tmp_path / "figures").mkdir()
    attachments = []
    for i in range(2):
        raw = _make_png(4, 4, (i * 255, 10, 20, 255))
        rel = f"figures/image{i}.png"
        path = tmp_path / rel
        path.write_bytes(raw)
        attachments.append(AgentImageAttachment(
            f"fig:img{i}", i+1, path, rel, "image/png", len(raw),
            hashlib.sha256(raw).hexdigest(), "Same caption",
        ))
    runner = CodexCliRunner()
    args, keys = runner._append_image_args(tmp_path, ["codex", "exec", "-"], attachments)
    paths = [str(img.file_path) for img in attachments]
    assert args == ["codex", "exec", "--image", paths[0], "--image", paths[1], "-"]
    assert keys == ["fig:img0", "fig:img1"]

    class Client:
        def progress(self, *args): pass
        def send(self, **kwargs): pass
        def request(self, name, **kwargs):
            if name == "initialize":
                return {}
            if name == "thread/start":
                return {"thread":{"id":"t"}, "model":"test"}
            assert name == "turn/start"
            assert kwargs["input"][1:] == [{"type":"localImage","path":p} for p in paths]
            self.event("item/completed", {"threadId":"t",
                       "item":{"type":"agentMessage","text":"ok"}})
            self.event("turn/completed", {"threadId":"t","turn":{"status":"completed"}})
            return {"turn":{"id":"turn"}}

    config = ProtocolAgentConfig(agent="codex")
    assert _turn(Client(), config, tmp_path, [], "test", 100, local_images=attachments) == "ok"
    path.write_bytes(attachments[0].file_path.read_bytes())
    with pytest.raises(AgentRunError, match="changed"):
        runner._append_image_args(tmp_path, args, attachments)


@pytest.mark.parametrize("other", ["71", "N/A", ""])
def test_missing_metadata_cannot_hide_competing_table(tmp_path: Path, other: str) -> None:
    claim = "Alpha Accuracy (mean) 为92%。"
    _setup_pure_v2_workspace(
        tmp_path,
        f"<!-- pf:sec=sec-res -->\n# Results\n{claim}\n\nSecond: {claim}\n\nFirst: {claim}\n",
    )
    with TestClient(create_app(tmp_path, offline=True), base_url="http://127.0.0.1:8765") as client:
        for name, value in (("First", 92), ("Second", other)):
            data = f"Model,Accuracy\nAlpha,{value}\n".encode()
            table = client.post(
                "/api/metrics/import", data={"table_id": name},
                files={"file": (name + ".csv", data, "text/csv")},
            ).json()
            if name == "First":
                row = table["table"]["rows"][0]
                patch = client.patch("/api/metrics/tables/First", json={
                    "expected_manifest_sha256": table["manifest_sha256"],
                    "updates": [{"row_id": row["row_id"], "column": "Accuracy", "value": 92,
                                 "unit": "%", "stat_method": "mean"}],
                })
                assert patch.status_code == 200
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            audit = client.get("/api/audit/annotations").json()
            hits = {a["target_text"]: a for a in audit["annotations"] if a["kind"] == "metric"}
            if len(hits) >= 2:
                break
            time.sleep(0.05)
        assert hits[claim]["status"] == "warning"
        assert hits[claim]["metric_ref"]["candidate_count"] == 2
        assert "Second: " + claim not in hits
        assert hits["First: " + claim]["status"] == "verified"
        cov = audit["metric_coverage"]
        assert (cov["denominator_claims"], cov["numerator_compared"]) == (3, 1)
        assert cov["skipped_items"][0]["table_id"] == "Second"
        assert cov["skipped_items"][0]["reason"] == (
            "missing_metadata" if other == "71" else "invalid_value"
        )
