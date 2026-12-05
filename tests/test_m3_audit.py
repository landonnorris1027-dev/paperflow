"""M3 tests for SQLite M3 migration, fact_fingerprint, non-blocking audit, and stale discard."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.audit_async import (
    AuditManager,
    compute_fact_fingerprint,
    reanchor_audit_annotations,
)
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import (
    V2_M2_TABLES,
    V2_M3_TABLES,
    downgrade_v2_to_v1,
    ensure_v2_m3_schema,
)
from paperflow.core.events import WorkspaceEventBus
from paperflow.engines.refs import import_library
from paperflow.worktree import ensure_git_workspace


def _make_pdf(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 120), text, fontsize=11)
    doc.save(str(path))
    doc.close()


def _seed_library(root: Path, *, cite_key: str = "Hulse2009", pdf_text: str) -> Path:
    src_dir = root / "external_refs"
    src_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = src_dir / f"{cite_key}.pdf"
    _make_pdf(pdf_path, pdf_text)
    bib_path = src_dir / "library.bib"
    bib_path.write_text(
        f"@article{{{cite_key},\n"
        f"  title = {{Coastal Wind Extremes Benchmark}},\n"
        f"  author = {{Hulse, A.}},\n"
        f"  year = {{2009}},\n"
        f"  file = {{{pdf_path}}}\n"
        f"}}\n",
        encoding="utf-8",
    )
    import_library(root, source="dir", bib_path=bib_path, pdf_dir=src_dir)
    return pdf_path


def _setup_v2_with_paper(root: Path, markdown: str) -> None:
    init_workspace(root)
    ms = root / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    (ms / "paper.md").write_text(markdown, encoding="utf-8", newline="\n")
    ensure_git_workspace(root)


def test_m3_schema_migration_and_lossless_downgrade(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    res = ensure_v2_m3_schema(tmp_path)
    assert res.schema_version == "1"
    assert res.v2_schema_version == "3"
    assert set(V2_M3_TABLES).issubset(set(res.tables_created))

    with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert (set(V2_M2_TABLES) | set(V2_M3_TABLES)).issubset(tables)

    assert ensure_v2_m3_schema(tmp_path).already_upgraded

    down = downgrade_v2_to_v1(tmp_path, to_version=1)
    assert down.archive_path.is_file()
    archive = json.loads(down.archive_path.read_text(encoding="utf-8"))
    assert "audit_annotations" in archive["tables"]
    assert "review_annotations" in archive["tables"]
    with closing(sqlite3.connect(database_path(tmp_path))) as conn:
        tables = {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert not ((set(V2_M2_TABLES) | set(V2_M3_TABLES)) & tables)


def test_fact_fingerprint_sensitivity_and_punctuation_invariance() -> None:
    # Pure punctuation / rhetorical lead-in polish keeps identical fingerprint
    assert compute_fact_fingerprint(
        "We observe that Alpha achieves 10% accuracy."
    ) == compute_fact_fingerprint("Alpha achieves 10% accuracy,")

    # Swapping entity/number bindings changes fingerprint
    assert compute_fact_fingerprint("Alpha 10%, Beta 20%") != compute_fact_fingerprint(
        "Beta 10%, Alpha 20%"
    )

    # Reversing direction changes fingerprint
    assert compute_fact_fingerprint(
        "ModelA outperforms ModelB by 10%"
    ) != compute_fact_fingerprint("ModelB outperforms ModelA by 10%")

    # Relation / operator / qualifier / polarity changes all change fingerprint
    assert compute_fact_fingerprint("Alpha causes Beta") != compute_fact_fingerprint(
        "Alpha correlates with Beta"
    )
    assert compute_fact_fingerprint("Alpha causes Beta") != compute_fact_fingerprint(
        "Alpha may cause Beta"
    )
    assert compute_fact_fingerprint("Alpha > Beta") != compute_fact_fingerprint("Alpha < Beta")
    assert compute_fact_fingerprint("Alpha improves recall") != compute_fact_fingerprint(
        "Alpha does not improve recall"
    )


def test_nonblocking_audit_reanchor_and_invalidation_flow(tmp_path: Path) -> None:
    initial_md = (
        "# Benchmark\n\n"
        "<!-- pf:sec=sec-intro -->\n"
        "## 1. Introduction\n\n"
        "We observe that continuous neural operators achieve "
        "94.2% detection accuracy [@Hulse2009].\n"
    )
    _setup_v2_with_paper(tmp_path, initial_md)
    pdf_path = _seed_library(
        tmp_path,
        cite_key="Hulse2009",
        pdf_text=(
            "Continuous neural operators achieve 94.2% detection accuracy across coastal stations."
        ),
    )

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        # Speed up debounce for deterministic sub-3s test
        manager: AuditManager = client.app.state.audit_manager
        manager.debounce_seconds = 0.05

        run_res = client.post(
            "/api/audit/run",
            json={"file_path": "manuscript/paper.md", "mode": "fact_check"},
        )
        assert run_res.status_code == 202
        task_id = run_res.json()["task"]["task_id"]

        # Poll until audit completes (< 3s)
        deadline = time.monotonic() + 3.0
        annotations = []
        while time.monotonic() < deadline:
            res = client.get("/api/audit/annotations")
            assert res.status_code == 200
            annotations = res.json()["annotations"]
            if annotations:
                break
            time.sleep(0.05)

        assert len(annotations) == 1
        ann = annotations[0]
        assert ann["kind"] == "citation"
        assert ann["status"] == "verified"
        assert ann["cite_key"] == "Hulse2009"
        assert ann["physical_page"] == 1
        assert ann["page_image_cached"] is True
        assert "94.2%" in (ann["matched_pdf_excerpt"] or "")

        detail = client.get(f"/api/audit/annotations/{ann['annotation_id']}")
        assert detail.status_code == 200
        assert detail.json()["annotation"]["annotation_id"] == ann["annotation_id"]

        missing = client.get("/api/audit/annotations/does-not-exist")
        assert missing.status_code == 404
        assert missing.json()["error_code"] == "ERR_AUDIT_ANNOTATION_NOT_FOUND"

        task_res = client.get(f"/api/tasks/{task_id}")
        assert task_res.status_code == 200
        assert task_res.json()["task"]["status"] == "succeeded"

        # 1) Pure rhetorical/punctuation polish re-anchors verified badge immediately
        doc_sha = client.get("/api/document").json()["doc_sha256"]
        polished_md = (
            "# Benchmark\n\n"
            "<!-- pf:sec=sec-intro -->\n"
            "## 1. Introduction\n\n"
            "Continuous neural operators achieve 94.2% detection accuracy [@Hulse2009];\n"
        )
        put1 = client.put(
            "/api/document",
            json={
                "content": polished_md,
                "file_path": "manuscript/paper.md",
                "expected_doc_sha256": doc_sha,
            },
        )
        assert put1.status_code == 200
        doc_sha2 = put1.json()["doc_sha256"]

        immediate = client.get("/api/audit/annotations").json()
        assert len(immediate["annotations"]) == 1
        assert immediate["annotations"][0]["status"] == "verified"
        assert immediate["annotations"][0]["recheck_recommended"] is False

        # 2) Numeric change (94.2% -> 12.0%) invalidates green badge & rechecks as mismatch
        changed_md = (
            "# Benchmark\n\n"
            "<!-- pf:sec=sec-intro -->\n"
            "## 1. Introduction\n\n"
            "Continuous neural operators achieve 12.0% detection accuracy [@Hulse2009].\n"
        )
        put2 = client.put(
            "/api/document",
            json={
                "content": changed_md,
                "file_path": "manuscript/paper.md",
                "expected_doc_sha256": doc_sha2,
            },
        )
        assert put2.status_code == 200
        assert client.get("/api/audit/annotations").json()["annotations"] == []

        deadline2 = time.monotonic() + 3.0
        rechecked = []
        while time.monotonic() < deadline2:
            rechecked = client.get("/api/audit/annotations").json()["annotations"]
            if rechecked:
                break
            time.sleep(0.05)
        assert len(rechecked) == 1
        assert rechecked[0]["status"] == "mismatch"

        # 3) Re-importing changed PDF evicts cached badge even when manuscript is unchanged
        _make_pdf(pdf_path, "Completely unrelated appendix text without percentages.")
        imp = client.post(
            "/api/refs/import",
            json={
                "source": "dir",
                "bib_path": str(pdf_path.parent / "library.bib"),
                "pdf_dir": str(pdf_path.parent),
            },
        )
        assert imp.status_code == 200
        assert client.get("/api/audit/annotations").json()["annotations"] == []


def test_stale_audit_worker_result_is_discarded_under_barrier(tmp_path: Path) -> None:
    md1 = (
        "<!-- pf:sec=sec-1 -->\n"
        "## 1. Intro\n\n"
        "Continuous neural operators achieve 94.2% accuracy [@Hulse2009].\n"
    )
    _setup_v2_with_paper(tmp_path, md1)
    _seed_library(
        tmp_path,
        cite_key="Hulse2009",
        pdf_text="Continuous neural operators achieve 94.2% accuracy.",
    )
    ensure_v2_m3_schema(tmp_path)
    bus = WorkspaceEventBus(tmp_path)
    manager = AuditManager(tmp_path, bus, debounce_seconds=0.05)
    try:
        # Hold barrier while background edit changes manuscript on disk; run audit snapshot directly
        # Simulate stale calculation by mutating paper.md before _execute_audit commits
        original_load = None
        from paperflow import audit_async as aa

        original_load = aa.load_document
        calls = {"n": 0}

        def mutating_load(ws: Path | str | None):  # type: ignore[no-untyped-def]
            calls["n"] += 1
            snap = original_load(ws)
            if calls["n"] == 1:
                # Edit manuscript right after snapshot so barrier check sees newer doc_sha256
                (tmp_path / "manuscript" / "paper.md").write_text(
                    "<!-- pf:sec=sec-1 -->\n## 1. Intro\n\nRewritten completely.\n",
                    encoding="utf-8",
                    newline="\n",
                )
            return snap

        aa.load_document = mutating_load
        try:
            manager._execute_audit(
                file_path="manuscript/paper.md", section_id=None, mode="fact_check"
            )
        finally:
            aa.load_document = original_load

        # Stale result must NOT have been written to SQLite
        with closing(connect_database(database_path(tmp_path), load_vector=False)) as conn:
            count = conn.execute("SELECT COUNT(*) FROM audit_annotations").fetchone()[0]
            assert count == 0
    finally:
        manager.shutdown()


def test_reviewer_attack_emits_synthesis_risk_and_never_blocks_save(tmp_path: Path) -> None:
    md = (
        "<!-- pf:sec=sec-1 -->\n"
        "## 1. Method\n\n"
        "Our approach universally guarantees zero forecasting error across all regions.\n"
    )
    _setup_v2_with_paper(tmp_path, md)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        res = client.post(
            "/api/audit/run",
            json={"file_path": "manuscript/paper.md", "mode": "reviewer_attack"},
        )
        assert res.status_code == 202

        deadline = time.monotonic() + 3.0
        items = []
        while time.monotonic() < deadline:
            items = client.get("/api/audit/annotations").json()["annotations"]
            if items:
                break
            time.sleep(0.05)

        assert any(item["status"] == "risk" and item["risk_detail"] for item in items)

        # Save still succeeds unconditionally regardless of risk/mismatch
        doc_sha = client.get("/api/document").json()["doc_sha256"]
        save = client.put(
            "/api/document",
            json={
                "content": md + "\nAdded sentence.\n",
                "file_path": "manuscript/paper.md",
                "expected_doc_sha256": doc_sha,
            },
        )
        assert save.status_code == 200
        assert reanchor_audit_annotations(tmp_path, "manuscript/paper.md", md, doc_sha, [])[0] >= 1
