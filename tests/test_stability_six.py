"""Batch 6 regressions: #21 demo evidence, #22 onboarding, #24 no-Git diff, #28 build identity."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.audit_async import (
    generate_current_audit_annotations,
    list_audit_annotations,
)
from paperflow.core.db import init_workspace
from paperflow.core.models import MetricsCellUpdate
from paperflow.demo import (
    DEMO_DIFF_AFTER_PARAGRAPH,
    DEMO_DIFF_BEFORE_PARAGRAPH,
    bootstrap_demo_workspace,
)
from paperflow.metrics import (
    get_metrics_table,
    patch_metrics_table,
)
from paperflow.onboarding import create_blank_paper, import_markdown

_ORIGIN = "http://127.0.0.1"


def _demo_annotations(root: Path) -> dict[str, Any]:
    items, counts, recheck = list_audit_annotations(root)
    return {"items": items, "counts": counts, "recheck": recheck}


def _by_metric(items: list[Any], row_label: str) -> Any:
    for item in items:
        if (
            item.kind.value == "metric"
            and item.metric_ref
            and item.metric_ref.experiment == row_label
        ):
            return item
    raise AssertionError(f"missing metric annotation for {row_label}")


def test_batch6_item21_demo_evidence_matches_real_sources(tmp_path: Path) -> None:
    root = tmp_path / "demo"
    root.mkdir()
    result = bootstrap_demo_workspace(root)
    paper_bytes = (root / "manuscript" / "paper.md").read_bytes()
    expected_doc = hashlib.sha256(
        paper_bytes.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
    ).hexdigest()
    assert result.doc_sha256 == expected_doc

    state = _demo_annotations(root)
    items = state["items"]
    assert state["recheck"] is False
    assert state["counts"].verified >= 2
    assert state["counts"].mismatch >= 1
    assert state["counts"].risk >= 1

    # Citation evidence comes from the real PDF physical page and matched window.
    with sqlite3.connect(root / ".paperflow" / "state.sqlite") as conn:
        conn.row_factory = sqlite3.Row
        pages = {
            (str(r["cite_key"]), int(r["page_num"])): dict(r)
            for r in conn.execute("SELECT * FROM ref_pages").fetchall()
        }
        refs = {
            str(r["cite_key"]): dict(r)
            for r in conn.execute("SELECT * FROM references_meta").fetchall()
        }
    citations = [item for item in items if item.kind.value == "citation"]
    vaswani = next(item for item in citations if item.cite_key == "vaswani2023")
    page1 = pages[("vaswani2023", 1)]
    expected_sha = hashlib.sha256(
        (root / str(refs["vaswani2023"]["pdf_path"])).read_bytes()
    ).hexdigest()
    assert vaswani.status.value == "verified"
    assert vaswani.physical_page == 1
    assert vaswani.pdf_sha256 == expected_sha == refs["vaswani2023"]["pdf_sha256"]
    assert vaswani.matched_pdf_excerpt and "on CPU hardware" in vaswani.matched_pdf_excerpt
    assert vaswani.matched_pdf_excerpt in str(page1["raw_text"])
    assert vaswani.match_score is not None and 0.0 < vaswani.match_score <= 100.0
    assert " ".join(vaswani.matched_pdf_excerpt.split()) in " ".join(str(page1["raw_text"]).split())

    # Metrics evidence binds to the real imported table row ids, columns and metadata.
    tables = get_metrics_table(root, "tbl_demo_benchmarks")
    assert tables is not None
    table = tables.table
    rows_by_method = {str(row.values["Method"]): row for row in table.rows}
    real_ids = {row.row_id for row in table.rows}
    accuracy_col = next(col for col in table.columns if col.key == "Accuracy")
    assert accuracy_col.unit == "%" and accuracy_col.stat_method == "mean"

    verified_metric = _by_metric(items, "PaperFlow-v2")
    assert verified_metric.status.value == "verified"
    assert verified_metric.metric_ref is not None
    assert verified_metric.metric_ref.table_id == "tbl_demo_benchmarks"
    assert verified_metric.metric_ref.row_id == rows_by_method["PaperFlow-v2"].row_id
    assert verified_metric.metric_ref.row_id in real_ids
    assert verified_metric.metric_ref.row_id != "PaperFlow-v2"
    assert len(verified_metric.metric_ref.row_id) == 32
    assert verified_metric.metric_ref.metric_key == "Accuracy"
    assert verified_metric.metric_ref.claimed_value == 94.2
    assert verified_metric.metric_ref.table_value == 94.2
    assert verified_metric.metric_ref.claimed_unit == "%"
    assert verified_metric.metric_ref.table_unit == "%"
    assert verified_metric.metric_ref.claimed_stat_method == "mean"
    assert verified_metric.metric_ref.table_stat_method == "mean"

    mismatch_metric = _by_metric(items, "Unverified-LLM")
    assert mismatch_metric.status.value == "mismatch"
    assert mismatch_metric.metric_ref is not None
    assert mismatch_metric.metric_ref.row_id == rows_by_method["Unverified-LLM"].row_id
    assert mismatch_metric.metric_ref.claimed_value == 94.2
    assert mismatch_metric.metric_ref.table_value == 76.4

    # Real API output exposes the same rows and evidence.
    client = TestClient(create_app(workspace=root), base_url=_ORIGIN)
    api_anns = client.get("/api/audit/annotations").json()
    assert api_anns["annotations"]
    assert api_anns["metric_coverage"]["verified_count"] >= 1
    tbl_resp = client.get("/api/metrics/tables/tbl_demo_benchmarks")
    assert tbl_resp.status_code == 200
    api_rows = {row["row_id"] for row in tbl_resp.json()["table"]["rows"]}
    assert verified_metric.metric_ref.row_id in api_rows


def test_batch6_item21_counterexamples_and_evidence_invalidation(tmp_path: Path) -> None:
    root = tmp_path / "demo_counter"
    root.mkdir()
    bootstrap_demo_workspace(root)
    paper = root / "manuscript" / "paper.md"
    original = paper.read_text(encoding="utf-8")

    def regenerate_with(content: str) -> list[Any]:
        paper.write_text(content, encoding="utf-8", newline="\n")
        return generate_current_audit_annotations(root)

    # Missing trailing wording in the demo claim cannot be verified as the full page sentence.
    missing_word = original.replace(" on CPU hardware", "")
    items = regenerate_with(missing_word)
    vas = next(a for a in items if a.kind.value == "citation" and a.cite_key == "vaswani2023")
    assert vas.status.value != "verified"

    # Different number is rejected.
    items = regenerate_with(
        original.replace("94.2% citation precision", "98.2% citation precision", 1)
    )
    vas = next(a for a in items if a.kind.value == "citation" and a.cite_key == "vaswani2023")
    assert vas.status.value == "mismatch"

    # Misplaced decimal point is rejected.
    items = regenerate_with(original.replace("38.6 ms", "386 ms", 1))
    vas = next(a for a in items if a.kind.value == "citation" and a.cite_key == "vaswani2023")
    assert vas.status.value == "mismatch"

    # Physical page selection: page-2 sentence must locate page 2, not page 1.
    page2_claim = (
        "Numeric mismatches occurred in 12.1% of unguarded drafts, whereas "
        "window-locked verification eliminated 96.4% of scale errors [@vaswani2023]."
    )
    page2_content = original.replace(
        "Therefore, our approach universally guarantees zero errors across all unseen journals.",
        page2_claim,
    )
    items = regenerate_with(page2_content)
    vas2 = next(
        a
        for a in items
        if a.kind.value == "citation"
        and a.cite_key == "vaswani2023"
        and "window-locked verification" in a.target_text
    )
    assert vas2.physical_page == 2
    assert vas2.status.value != "mismatch"
    assert not any(
        a.kind.value == "citation"
        and a.cite_key == "vaswani2023"
        and "96.4%" in a.target_text
        and a.physical_page == 1
        for a in items
    )

    # Wrong row label is not verified against another row's number.
    wrong_row = regenerate_with(
        original.replace("For Unverified-LLM, the Accuracy (mean) was 94.2%.",
                         "For GhostRow, the Accuracy (mean) was 94.2%.")
    )
    ghost_metrics = [
        a
        for a in wrong_row
        if a.kind.value == "metric" and a.target_text.startswith("For GhostRow")
    ]
    assert all(a.status.value != "verified" for a in ghost_metrics)

    # Wrong column name is not silently bound to Accuracy.
    wrong_col = regenerate_with(
        original.replace("For PaperFlow-v2, the Accuracy (mean) was 94.2%.",
                         "For PaperFlow-v2, the AccuracyX (mean) was 94.2%.")
    )
    assert not any(
        a.kind.value == "metric"
        and a.status.value == "verified"
        and a.target_text.startswith("For PaperFlow-v2")
        for a in wrong_col
    )

    # Unit inconsistency is flagged as warning, never verified.
    unit_bad = regenerate_with(
        original.replace("For PaperFlow-v2, the Accuracy (mean) was 94.2%.",
                         "For PaperFlow-v2, the Accuracy (mean) was 94.2.")
    )
    bad_unit_items = [
        a
        for a in unit_bad
        if a.kind.value == "metric" and a.target_text.startswith("For PaperFlow-v2")
    ]
    assert bad_unit_items and all(a.status.value != "verified" for a in bad_unit_items)
    assert any(a.status.value == "warning" for a in bad_unit_items)

    # Restore the exact seeded text and verify table update invalidates old annotations.
    regenerate_with(original)
    before_items, _, _ = list_audit_annotations(root)
    assert any(a.kind.value == "metric" and a.status.value == "verified" for a in before_items)
    with sqlite3.connect(root / ".paperflow" / "state.sqlite") as conn:
        manifest_sha = str(
            conn.execute(
                "SELECT manifest_sha256 FROM metrics_manifest_state WHERE id = 1"
            ).fetchone()[0]
        )
    table = get_metrics_table(root, "tbl_demo_benchmarks")
    assert table is not None
    alpha_id = next(r.row_id for r in table.table.rows if r.values.get("Method") == "PaperFlow-v2")
    patch_metrics_table(
        root,
        "tbl_demo_benchmarks",
        expected_manifest_sha256=manifest_sha,
        updates=[
            MetricsCellUpdate(
                row_id=alpha_id,
                column="Accuracy",
                value=80.0,
                unit="%",
                stat_method="mean",
            )
        ],
    )
    after_items, _, _ = list_audit_annotations(root)
    assert not any(
        a.kind.value == "metric" and a.status.value == "verified" for a in after_items
    )

    # PDF fingerprint change invalidates prior citation evidence.
    regenerate_with(original)
    with sqlite3.connect(root / ".paperflow" / "state.sqlite") as conn:
        conn.execute(
            "UPDATE references_meta SET pdf_sha256 = ? WHERE cite_key = 'vaswani2023'",
            ("f" * 64,),
        )
        conn.commit()
    stale_items, _, _ = list_audit_annotations(root)
    assert not any(
        a.kind.value == "citation" and a.cite_key == "vaswani2023" and a.status.value == "verified"
        for a in stale_items
    )


def test_batch6_item22_reject_redirected_manuscript_before_writing(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    outside.mkdir()
    init_workspace(workspace)
    link = workspace / "manuscript"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(outside), str(link))
    else:
        link.symlink_to(outside, target_is_directory=True)
    with TestClient(create_app(workspace), base_url="http://127.0.0.1") as client:
        for route, body in (
            ("new-paper", {"title": "Test"}),
            ("import-markdown", {"filename": "safe.md", "content": "# Test"}),
        ):
            response = client.post(
                f"/api/workspace/{route}", json=body, headers={"Origin": _ORIGIN}
            )
            assert response.status_code == 422
            assert "ERR_DOC_PATH_INVALID" in response.text
            assert not list(outside.iterdir())


def test_batch6_item22_blank_paper_and_import_from_empty_workspace(tmp_path: Path) -> None:
    root = tmp_path / "我的 论文 工作区"
    root.mkdir()
    app = create_app(workspace=root)
    with TestClient(app, base_url=_ORIGIN) as client:
        assert client.get("/api/document").status_code == 404
        workspace_before = client.get("/api/workspace").json()
        assert workspace_before["document_available"] is False
        assert not (root / "manuscript" / "paper.md").exists()

        created = client.post(
            "/api/workspace/new-paper",
            json={"title": "第一篇 中文论文"},
            headers={"Origin": _ORIGIN},
        )
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["file_path"] == "manuscript/paper.md"
        paper_path = root / "manuscript" / "paper.md"
        assert paper_path.is_file()
        assert "# 第一篇 中文论文" in paper_path.read_text(encoding="utf-8")

        doc = client.get("/api/document")
        assert doc.status_code == 200
        content = doc.json()["content"]
        saved = client.put(
            "/api/document",
            json={
                "content": content + "中文正文与 English paragraph marker.",
                "expected_doc_sha256": doc.json()["doc_sha256"],
            },
            headers={"Origin": _ORIGIN},
        )
        assert saved.status_code == 200, saved.text

        # Repeat creation must never overwrite the saved manuscript.
        repeat = client.post(
            "/api/workspace/new-paper",
            json={"title": "另一个标题"},
            headers={"Origin": _ORIGIN},
        )
        assert repeat.status_code == 409
        assert repeat.json()["error_code"] == "ERR_PAPER_ALREADY_EXISTS"
        assert "中文正文与 English paragraph marker." in paper_path.read_text(encoding="utf-8")

        # Import Unicode / space filename with CRLF preserved and conflicts refused.
        crlf = "<!-- pf:sec=two -->\r\n# 第二章 Two\r\n\r\n中文正文二\r\n"
        imported = client.post(
            "/api/workspace/import-markdown",
            json={"filename": "章节 二.md", "content": crlf},
            headers={"Origin": _ORIGIN},
        )
        assert imported.status_code == 200, imported.text
        imported_file = root / "manuscript" / "章节 二.md"
        assert imported_file.read_bytes() == crlf.encode("utf-8")
        duplicate = client.post(
            "/api/workspace/import-markdown",
            json={"filename": "章节 二.md", "content": "覆盖尝试"},
            headers={"Origin": _ORIGIN},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error_code"] == "ERR_DOC_ALREADY_EXISTS"
        assert imported_file.read_bytes() == crlf.encode("utf-8")

        for bad_name in ("../escape.md", "sub/dir.md", "C:evil.md", "bad.txt", "CON.md"):
            bad = client.post(
                "/api/workspace/import-markdown",
                json={"filename": bad_name, "content": "x"},
                headers={"Origin": _ORIGIN},
            )
            assert bad.status_code == 422, bad_name

        empty = client.post(
            "/api/workspace/import-markdown",
            json={"filename": "empty.md", "content": "   "},
            headers={"Origin": _ORIGIN},
        )
        assert empty.status_code == 422
        assert empty.json()["error_code"] == "ERR_IMPORT_EMPTY"

    # Reopen in a fresh app process state: saved content still present.
    with TestClient(create_app(workspace=root), base_url=_ORIGIN) as reopened:
        doc_again = reopened.get("/api/document")
        assert doc_again.status_code == 200
        assert "中文正文与 English paragraph marker." in doc_again.json()["content"]


def test_batch6_item22_legacy_workspace_not_silently_migrated_and_concurrent_new(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / "legacy"
    legacy.mkdir()
    draft = legacy / "draft_md" / "draft.md"
    draft.parent.mkdir(parents=True)
    draft.write_text("# Old draft\n", encoding="utf-8")
    with TestClient(create_app(workspace=legacy), base_url=_ORIGIN) as client:
        new_resp = client.post(
            "/api/workspace/new-paper", json={}, headers={"Origin": _ORIGIN}
        )
        assert new_resp.status_code == 409
        assert new_resp.json()["error_code"] == "ERR_WORKSPACE_LEGACY_PRESENT"
        imp = client.post(
            "/api/workspace/import-markdown",
            json={"filename": "new.md", "content": "# New\n"},
            headers={"Origin": _ORIGIN},
        )
        assert imp.status_code == 409
        assert draft.read_text(encoding="utf-8") == "# Old draft\n"
        assert not (legacy / "manuscript").exists()

    # Concurrent initialization: concurrent request gets a structured conflict, not corruption.
    from concurrent.futures import ThreadPoolExecutor

    fresh = tmp_path / "concurrent"
    fresh.mkdir()

    def attempt() -> str:
        try:
            create_blank_paper(fresh, title="Concurrent")
            return "ok"
        except Exception as exc:  # pragma: no cover - assertion inspects code
            return getattr(exc, "code", type(exc).__name__)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: attempt(), range(4)))
    assert results.count("ok") == 1
    assert all(code == "ok" or code == "ERR_PAPER_ALREADY_EXISTS" for code in results)
    assert (fresh / "manuscript" / "paper.md").is_file()

    # Failed/partial initialization still allows a later retry without overwriting.
    readonly = tmp_path / "legacy_import_conflict"
    readonly.mkdir()
    init_workspace(readonly)
    (readonly / "manuscript").mkdir(exist_ok=True)
    sentinel = readonly / "manuscript" / "chapter.md"
    sentinel.write_text("# Sentinel\n", encoding="utf-8")
    assert not (readonly / "manuscript" / "paper.md").exists()
    imported = import_markdown(readonly, filename="paper.md", content="# Added\n")
    assert imported["file_path"] == "manuscript/paper.md"
    assert sentinel.read_text(encoding="utf-8") == "# Sentinel\n"


def test_batch6_item24_missing_git_demo_readonly_diff(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("PATH", "")
    assert shutil.which("git") is None
    root = tmp_path / "无Git示例"
    root.mkdir()
    res = bootstrap_demo_workspace(root)
    assert res.seeded_worktree_task_id is None
    meta = json.loads((root / ".paperflow" / "demo_meta.json").read_text(encoding="utf-8"))
    assert meta["seeded_worktree_task_id"] is None

    with sqlite3.connect(root / ".paperflow" / "state.sqlite") as conn:
        wt_count = conn.execute("SELECT COUNT(*) FROM worktree_tasks").fetchone()[0]
        task_count = conn.execute("SELECT COUNT(*) FROM agent_tasks").fetchone()[0]
    assert wt_count == 0 and task_count == 0

    with TestClient(create_app(workspace=root), base_url=_ORIGIN) as client:
        health = client.get("/api/health").json()
        assert health["mode"] == "demo"
        assert health["capabilities"]["git"] is False
        worktrees = client.get("/api/worktrees").json()
        assert worktrees["tasks"] == []
        readonly = client.get("/api/demo/readonly-diff")
        assert readonly.status_code == 200
        payload = readonly.json()
        assert payload["ok"] is True
        assert payload["readonly"] is True
        assert payload["mode"] == "demo_readonly_example"
        assert payload["unavailable_reason"]
        section = payload["sections"][0]
        assert section["file_path"] == "manuscript/paper.md"
        assert section["title"] == "2 Experimental Results"
        assert section["before"] == (
            f"{DEMO_DIFF_BEFORE_PARAGRAPH} Furthermore, [Fig:fig:ablation] shows that numeric "
            "window validation eliminates 96.4% of scale errors."
        )
        assert section["after"] == (
            f"{DEMO_DIFF_AFTER_PARAGRAPH} Furthermore, [Fig:fig:ablation] shows that numeric "
            "window validation eliminates 96.4% of scale errors."
        )
        assert "89.5%" in section["before"] and "94.2%" in section["after"]
        assert section["removed"] and section["added"]
        # Cannot pretend to accept a fabricated read-only task.
        fake = client.post(
            "/api/worktrees/demo-readonly/accept",
            json={
                "scope": "all",
                "expected_base_commit": "0" * 40,
                "expected_head_commit": "0" * 40,
                "expected_doc_sha256": "0" * 64,
            },
            headers={"Content-Type": "application/json", "Origin": _ORIGIN},
        )
        assert fake.status_code in {404, 422}

        # Onboarding also works while demo is open in an empty/other workspace.
        fresh = tmp_path / "fresh during demo"
        fresh.mkdir()
        with TestClient(create_app(workspace=fresh), base_url=_ORIGIN) as other:
            created = other.post(
                "/api/workspace/new-paper", json={}, headers={"Origin": _ORIGIN}
            )
            assert created.status_code == 200

    # Normal Git path still creates real worktree task and diff when Git is available.
    if shutil.which("git") is not None:  # pragma: no cover - environment dependent
        git_root = tmp_path / "with_git"
        git_root.mkdir()
        seeded = bootstrap_demo_workspace(git_root)
        assert seeded.seeded_worktree_task_id
        with TestClient(create_app(workspace=git_root), base_url=_ORIGIN) as client:
            tasks = client.get("/api/worktrees").json()["tasks"]
            assert len(tasks) == 1
            assert tasks[0]["task_id"] == seeded.seeded_worktree_task_id


def test_batch6_item28_health_exposes_build_identity(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("PAPERFLOW_BUILD_ID", "b6-test-build")
    monkeypatch.setenv("PAPERFLOW_BUILD_COMMIT", "beb64f16b7c24693f2ec46b068c4d3ca5ed9c7cf")
    monkeypatch.setenv("PAPERFLOW_PRODUCT_SHA256", "a" * 64)
    monkeypatch.setenv("PAPERFLOW_BUILT_AT", "2026-12-16T00:00:00Z")
    with TestClient(create_app(workspace=tmp_path), base_url=_ORIGIN) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        body = health.json()
        assert body["version"] == "0.3.2"
        assert body["build_id"] == "b6-test-build"
        assert body["git_commit"] == "beb64f16b7c24693f2ec46b068c4d3ca5ed9c7cf"
        assert body["product_snapshot_sha256"] == "a" * 64
        assert body["built_at_utc"] == "2026-12-16T00:00:00Z"
        assert body["identity_source"] in {"environment", "bundled"}
