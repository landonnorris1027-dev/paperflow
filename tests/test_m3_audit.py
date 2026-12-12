"""M3 tests for SQLite M3 migration, fact_fingerprint, non-blocking audit, and stale discard."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.audit_async import (
    AuditManager,
    compute_fact_fingerprint,
    list_audit_annotations,
    reanchor_audit_annotations,
)
from paperflow.core.db import connect_database, database_path, init_workspace
from paperflow.core.db_migrate import (
    V2_M2_TABLES,
    V2_M3_TABLES,
    downgrade_v2_to_v1,
    ensure_v2_m2_schema,
    ensure_v2_m3_schema,
    recover_interrupted_db_migration,
)
from paperflow.core.events import WorkspaceEventBus
from paperflow.engines.assets import register_results_manifest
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


def test_m3_resumes_interrupted_upgrade_without_losing_m2_tasks(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    ensure_v2_m2_schema(tmp_path)
    db = database_path(tmp_path)
    with closing(connect_database(db, load_vector=False)) as conn:
        conn.execute(
            """
            INSERT INTO agent_tasks(task_id, skill, instruction, runner, status,
                                    scope_json, ref_keys_json, metric_table_ids_json, created_at)
            VALUES ('m2-task', 'custom', 'Keep the M2 draft task', 'codex',
                    'succeeded', '{}', '[]', '[]', '2026-12-05T09:00:00Z')
            """
        )
    journal = tmp_path / ".paperflow" / "cache" / "db_migration_journal.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text(
        json.dumps({"phase": "stage2_ddl", "from_v2_version": "2", "to_v2_version": "3"}),
        encoding="utf-8",
    )
    assert recover_interrupted_db_migration(tmp_path)
    assert not journal.exists()
    assert ensure_v2_m3_schema(tmp_path).already_upgraded
    with closing(connect_database(db, load_vector=False)) as conn:
        assert conn.execute(
            "SELECT instruction FROM agent_tasks WHERE task_id = 'm2-task'"
        ).fetchone()[0] == "Keep the M2 draft task"
    archive = downgrade_v2_to_v1(tmp_path, to_version=1).archive_path
    assert json.loads(archive.read_text(encoding="utf-8"))["tables"]["agent_tasks"][0][
        "instruction"
    ] == "Keep the M2 draft task"


def test_failed_postcommit_migration_pauses_http_writes(tmp_path: Path) -> None:
    markdown = "# Benchmark\n\nOriginal.\n"
    _setup_v2_with_paper(tmp_path, markdown)
    ensure_v2_m2_schema(tmp_path)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        def fail_verification(conn: sqlite3.Connection) -> None:
            conn.execute("DROP TABLE review_annotations")

        from paperflow.core.db_migrate import DbMigrationError

        version = client.get("/api/document").json()["doc_sha256"]
        with pytest.raises(DbMigrationError):
            ensure_v2_m3_schema(tmp_path, post_commit_hook=fail_verification)
        assert client.get("/api/document").status_code == 409
        change = {"expected_doc_sha256": version, "content": "# Benchmark\n\nNew text.\n"}
        response = client.put("/api/document", json=change)
        assert response.status_code == 409
        assert response.json()["error_code"] == "ERR_DB_MIGRATION_BUSY"
        assert (tmp_path / "manuscript" / "paper.md").read_text(encoding="utf-8") == markdown
        assert recover_interrupted_db_migration(tmp_path)
        assert client.put("/api/document", json=change).status_code == 200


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
    assert compute_fact_fingerprint(
        "Concentration increased from 10 to 20."
    ) != compute_fact_fingerprint("Concentration increased to 10 from 20.")
    assert compute_fact_fingerprint("Alpha and Beta improve recall") != compute_fact_fingerprint(
        "Alpha or Beta improve recall"
    )
    assert compute_fact_fingerprint("Alpha ≥ Beta") != compute_fact_fingerprint("Alpha ≤ Beta")
    assert compute_fact_fingerprint("Alpha equals 1e-4") != compute_fact_fingerprint(
        "Alpha equals 1e-3"
    )
    assert compute_fact_fingerprint("\u03b1 outperforms \u03b2 by 10% [@Source]") != (
        compute_fact_fingerprint("\u03b2 outperforms \u03b1 by 10% [@Source]")
    )
    assert compute_fact_fingerprint("Flow was 10 L/min") != compute_fact_fingerprint(
        "Flow was 10 L min"
    )
    assert compute_fact_fingerprint("Pressure was 5 MPa") != compute_fact_fingerprint(
        "Pressure was 5 mPa"
    )
    assert compute_fact_fingerprint("The total cost was $10") != compute_fact_fingerprint(
        "The total cost was \u20ac10"
    )
    assert compute_fact_fingerprint("The increase was 10\u2030") != compute_fact_fingerprint(
        "The increase was 10\u2031"
    )
    assert compute_fact_fingerprint(
        "Treatment A improved 10% [@SourceA] and treatment B improved 20% [@SourceB]."
    ) != compute_fact_fingerprint(
        "Treatment A improved 10% and treatment B improved 20% [@SourceA; @SourceB]."
    )
    assert compute_fact_fingerprint(
        "Alpha improves recall [@Source, p. 1]"
    ) != compute_fact_fingerprint("Alpha improves recall [@Source, p. 2]")


def test_combined_citation_keeps_both_green_anchors_after_polish(tmp_path: Path) -> None:
    evidence = "Alpha consistently achieves 10% accuracy."
    md = "# Benchmark\n\nAlpha consistently achieves 10% accuracy [@SourceA; @SourceB].\n"
    _setup_v2_with_paper(tmp_path, md)
    for key in ("SourceA", "SourceB"):
        _seed_library(tmp_path, cite_key=key, pdf_text=evidence)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        manager = client.app.state.audit_manager
        manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
        original = client.get("/api/audit/annotations").json()["annotations"]
        assert len(original) == 2
        assert all(item["status"] == "verified" for item in original)
        assert original[0]["claim_key"] == original[1]["claim_key"]
        assert client.put(
            "/api/document",
            json={
                "content": md.replace("].", "],"),
                "expected_doc_sha256": original[0]["doc_sha256"],
            },
        ).status_code == 200
        reanchored = client.get("/api/audit/annotations").json()["annotations"]
        assert {item["annotation_id"] for item in original} == {
            item["annotation_id"] for item in reanchored
        }
        assert all(not item["recheck_recommended"] for item in reanchored)


def test_recheck_does_not_verify_reversed_subjects_or_borrow_nearby_numbers(
    tmp_path: Path,
) -> None:
    prefix = "Under the preregistered benchmark protocol, "
    claim = prefix + "Alpha outperforms Beta by 10% across the coastal stations"
    md = f"# Benchmark\n\n{claim} [@Hulse2009].\n"
    _setup_v2_with_paper(tmp_path, md)
    _seed_library(tmp_path, pdf_text=claim + ". Appendix: 20%.")
    bus = WorkspaceEventBus(tmp_path)
    manager = AuditManager(tmp_path, bus)
    try:
        manuscript = tmp_path / "manuscript" / "paper.md"
        for text, expected in (
            (md, "verified"),
            (md.replace("Alpha outperforms Beta", "Beta outperforms Alpha"), "warning"),
            (md.replace("10%", "20%"), "mismatch"),
        ):
            manuscript.write_text(text, encoding="utf-8")
            manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
            items, _, _ = list_audit_annotations(tmp_path)
            assert [item.status for item in items] == [expected]
    finally:
        manager.shutdown()


def test_audit_metrics_bind_each_number_to_its_named_measurement(tmp_path: Path) -> None:
    md = "# Benchmark\n\nMean precision: 80%, recall: 20%.\n"
    _setup_v2_with_paper(tmp_path, md)
    assets = tmp_path / "artifacts"
    (assets / "scores.csv").write_text(
        "name,value\nprecision,80\nrecall,80\npressure,10\n", encoding="utf-8"
    )
    (assets / "results_manifest.json").write_text(
        json.dumps({
            "assets": [{
                "asset_id": "scores",
                "source_file": "artifacts/scores.csv",
                "metrics": [
                    {"metric_key": "precision", "value": 80, "unit": "%", "stat_method": "mean"},
                    {"metric_key": "recall", "value": 80, "unit": "%", "stat_method": "mean"},
                    {"metric_key": "pressure", "value": 10, "unit": "MPa", "stat_method": "mean"},
                ],
            }],
        }),
        encoding="utf-8",
    )
    register_results_manifest(tmp_path)
    manager = AuditManager(tmp_path, WorkspaceEventBus(tmp_path))
    try:
        manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
        items, _, _ = list_audit_annotations(tmp_path)
        metrics = {
            item.metric_ref.metric_key: (item.metric_ref.claimed_value, item.status)
            for item in items if item.metric_ref is not None
        }
        assert metrics == {"precision": (80, "verified"), "recall": (20, "mismatch")}
        for qualified in (
            "Mean precision was not 80%.",
            "Mean precision > 80%.",
            "Mean pressure: 10 mPa.",
            "Mean pressure: 10 MPa, if recalibrated.",
        ):
            (tmp_path / "manuscript" / "paper.md").write_text(
                f"# Benchmark\n\n{qualified}\n", encoding="utf-8"
            )
            manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
            items, _, _ = list_audit_annotations(tmp_path)
            assert [item.status for item in items] == ["warning"]
    finally:
        manager.shutdown()


def test_currency_change_invalidates_pdf_badge(tmp_path: Path) -> None:
    markdown = "# Benchmark\n\nThe total cost was $10 [@Hulse2009].\n"
    _setup_v2_with_paper(tmp_path, markdown)
    _seed_library(tmp_path, pdf_text="The total cost was $10.")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        manager = client.app.state.audit_manager
        manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
        old = client.get("/api/audit/annotations").json()["annotations"][0]
        assert old["status"] == "verified"
        response = client.put("/api/document", json={
            "content": markdown.replace("$10", "\u20ac10"),
            "expected_doc_sha256": old["doc_sha256"],
        })
        assert response.status_code == 200
        assert client.get("/api/audit/annotations").json()["annotations"] == []
        manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
        current = client.get("/api/audit/annotations").json()["annotations"][0]
        assert current["status"] != "verified"
        assert current["recheck_recommended"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("We found no evidence that Alpha causes Beta.", "mismatch"),
        ("In simulations only, Alpha causes Beta.", "warning"),
        ("We tested whether Alpha causes Beta.", "warning"),
        ("A previous study wrongly concluded Alpha causes Beta.", "warning"),
        ("Alpha causes Beta in mice.", "warning"),
        ("Alpha causes Beta under laboratory conditions.", "warning"),
        ("Alpha causes Beta. The follow-up did not report adverse events.", "verified"),
    ],
)
def test_pdf_excerpt_cannot_hide_negation_or_scope_in_the_same_claim(
    tmp_path: Path, source: str, expected: str,
) -> None:
    _setup_v2_with_paper(tmp_path, "# Benchmark\n\nAlpha causes Beta [@Hulse2009].\n")
    _seed_library(tmp_path, pdf_text=source)
    manager = AuditManager(tmp_path, WorkspaceEventBus(tmp_path))
    try:
        manager._execute_audit(file_path=None, section_id=None, mode="fact_check")
        items, _, _ = list_audit_annotations(tmp_path)
        assert len(items) == 1
        assert "Alpha causes Beta" in (items[0].matched_pdf_excerpt or "")
        assert items[0].status == expected
    finally:
        manager.shutdown()


def test_manual_audit_does_not_block_draft_or_publish_after_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from paperflow import audit_async

    _setup_v2_with_paper(tmp_path, "# Benchmark\n\nAlpha achieves accuracy [@Hulse2009].\n")
    entered = threading.Event()
    finish = threading.Event()
    original = audit_async._verify_citation_unit

    def held_verifier(*args, **kwargs):
        entered.set()
        assert finish.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(audit_async, "_verify_citation_unit", held_verifier)
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        task = client.post("/api/audit/run", json={"mode": "fact_check"}).json()["task"]
        assert entered.wait(5)
        try:
            draft = client.post("/api/tasks", json={"skill": "draft-section"})
            assert draft.status_code == 202, draft.json()
            aborted = client.post(f"/api/tasks/{task['task_id']}/abort")
            assert aborted.json()["task"]["status"] == "aborted"
        finally:
            finish.set()
        client.app.state.audit_manager.shutdown()
        assert client.get(f"/api/tasks/{task['task_id']}").json()["task"]["status"] == "aborted"
        assert client.get("/api/audit/annotations").json()["annotations"] == []


def test_outdated_annotation_detail_cannot_return_old_green(tmp_path: Path) -> None:
    manuscript = "# Benchmark\n\nAlpha achieves 10% accuracy [@Hulse2009].\n"
    _setup_v2_with_paper(tmp_path, manuscript)
    _seed_library(tmp_path, pdf_text="Alpha achieves 10% accuracy.")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        client.app.state.audit_manager._execute_audit(
            file_path=None, section_id=None, mode="fact_check"
        )
        item = client.get("/api/audit/annotations").json()["annotations"][0]
        assert item["status"] == "verified"
        (tmp_path / "manuscript" / "paper.md").write_text(
            manuscript.replace("10%", "20%"), encoding="utf-8"
        )
        detail = client.get(f"/api/audit/annotations/{item['annotation_id']}")
        assert detail.status_code == 404, detail.json()


def test_missing_source_pdf_keeps_indexed_excerpt_as_warning(tmp_path: Path) -> None:
    manuscript = "# Benchmark\n\nAlpha achieves 10% accuracy [@Hulse2009].\n"
    _setup_v2_with_paper(tmp_path, manuscript)
    pdf = _seed_library(tmp_path, pdf_text="Alpha achieves 10% accuracy.")
    pdf.unlink()
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        client.app.state.audit_manager._execute_audit(
            file_path=None, section_id=None, mode="fact_check"
        )
        annotations = client.get("/api/audit/annotations").json()["annotations"]
        assert len(annotations) == 1
        item = annotations[0]
        assert item["status"] == "warning"
        assert item["evidence_version_key"] == "missing_pdf"
        assert item["matched_pdf_excerpt"] == "Alpha achieves 10% accuracy."
        assert not item["page_image_cached"] and item["highlight_boxes"] == []


def test_encoded_citation_page_image_urls_round_trip(tmp_path: Path) -> None:
    manuscript = "# Benchmark\n\nAlpha achieves 10% accuracy [@Source#A].\n"
    _setup_v2_with_paper(tmp_path, manuscript)
    _seed_library(tmp_path, cite_key="Source#A", pdf_text="Alpha achieves 10% accuracy.")
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        client.app.state.audit_manager._execute_audit(
            file_path=None, section_id=None, mode="fact_check"
        )
        item = client.get("/api/audit/annotations").json()["annotations"][0]
        assert item["page_image_url"] == "/api/refs/Source%23A/pages/1/image"
        image = client.get(item["page_image_url"])
        assert image.status_code == 200
        assert image.headers["content-type"] == "image/png"


def test_audit_reanchor_failure_does_not_fail_committed_save(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from paperflow.api import document

    markdown = "# Benchmark\n\nAn initial draft.\n"
    _setup_v2_with_paper(tmp_path, markdown)

    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("injected audit database fault")

    monkeypatch.setattr(document, "reanchor_audit_annotations", fail)
    with TestClient(
        create_app(tmp_path), base_url="http://127.0.0.1", raise_server_exceptions=False
    ) as client:
        before = client.get("/api/document").json()
        changed = markdown + "\nA saved edit.\n"
        response = client.put(
            "/api/document",
            json={"content": changed, "expected_doc_sha256": before["doc_sha256"]},
        )
        assert (tmp_path / "manuscript" / "paper.md").read_text(encoding="utf-8") == changed
        assert response.status_code == 200, response.json()


def test_nonblocking_audit_reanchor_and_invalidation_flow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    initial_md = (
        "# Benchmark\n\n"
        "<!-- pf:sec=sec-intro -->\n"
        "## 1. Introduction\n\n"
        "We observe that continuous neural operators achieve "
        "94.2% detection accuracy across coastal stations [@Hulse2009].\n"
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

        # Observe invalidation before publication regardless of Windows scheduler load.
        # The complementary delayed-first-read case checks the actual new result and SSE.
        release = threading.Event()
        execute = manager._execute_audit

        def after_read(**kwargs):
            assert release.wait(timeout=3)
            execute(**kwargs)

        monkeypatch.setattr(manager, "_execute_audit", after_read)
        # 1) Pure rhetorical/punctuation polish re-anchors verified badge immediately
        doc_sha = client.get("/api/document").json()["doc_sha256"]
        polished_md = (
            "# Benchmark\n\n"
            "<!-- pf:sec=sec-intro -->\n"
            "## 1. Introduction\n\n"
            "Continuous neural operators achieve 94.2% detection accuracy "
            "across coastal stations [@Hulse2009];\n"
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
            "Continuous neural operators achieve 12.0% detection accuracy "
            "across coastal stations [@Hulse2009].\n"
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

        release.set()
        deadline2 = time.monotonic() + 3.0
        rechecked = []
        while time.monotonic() < deadline2:
            rechecked = client.get("/api/audit/annotations").json()["annotations"]
            if rechecked:
                break
            time.sleep(0.05)
        assert len(rechecked) == 1
        assert rechecked[0]["status"] == "mismatch"

        assert rechecked[0]["doc_sha256"] == put2.json()["doc_sha256"]
        assert rechecked[0]["doc_sha256"] != doc_sha2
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
