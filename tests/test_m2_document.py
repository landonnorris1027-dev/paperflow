"""M2 tests for Document-First endpoints, single/multi-file concurrency, and v1 compat migration."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.drafting import build_drafting_prompt, compute_files_sha256
from paperflow.engines.assets import register_results_manifest
from paperflow.selection import prepare_markdown_selection

FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "m2"


def _sha256_bytes(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_selection_splits_formatting_at_both_edges() -> None:
    original = "Before **Left edge**.\n\nAfter **other edge**.\n"
    start = original.index("edge")
    end = original.index("other edge") + len("other")
    selection = prepare_markdown_selection(original, start, end)
    assert selection.replace("replacement") == "Before **Left** replacement **edge**.\n"


def test_selection_preserves_fenced_code_on_both_sides() -> None:
    original = (
        "# Method\n\n~~~python\nKEEP_CODE = 1\nREWRITE_CODE = 2\n~~~\n\n"
        "Selected prose.\n\nKEEP_PROSE.\n\n```text\nchange\nkeep\n```\n"
    )
    selection = prepare_markdown_selection(
        original, original.index("REWRITE_CODE"), original.index("keep"),
    )
    assert selection.replace("Rewritten text.") == (
        "# Method\n\n~~~python\nKEEP_CODE = 1\n~~~\n\n"
        "Rewritten text.\n\n```text\nkeep\n```\n"
    )


def test_direct_selection_keeps_new_balanced_code_instead_of_source_delimiters() -> None:
    original = "Choose ``a`b`` here.\n\nInspect next.\n"
    start = original.index("a`b")
    end = len(original.rstrip())
    selection = prepare_markdown_selection(original, start, end)
    edited = "Choose ``new`code``.\n"
    replacement = selection.extract_direct(original, edited, start, end)
    assert replacement == "``new`code``."
    assert selection.replace(replacement) == edited


@pytest.mark.parametrize("leader", ["> ", "- ", "5. ", "> > ", "## "])
def test_selection_preserves_unselected_quote_and_list_fragments(leader: str) -> None:
    text = f"Opening sentence.\n\n{leader}Formatted ending.\n\nFinal paragraph.\n"
    end = text.index("ending.")
    selection = prepare_markdown_selection(text, 0, end)
    assert selection.replace("Refined passage.") == (
        f"Refined passage.\n\n{leader}ending.\n\nFinal paragraph.\n"
    )
    assert selection.extract_direct(text, "Refined passage." + text[end:], 0, end) == (
        "Refined passage."
    )

    reverse = f"{leader}Keep this fragment. Rewrite\n\nSelected passage.\n\nAfter.\n"
    start = reverse.index("Rewrite")
    end = reverse.index("Selected passage.") + len("Selected passage.")
    assert prepare_markdown_selection(reverse, start, end).replace("Refined passage.") == (
        f"{leader}Keep this fragment.\n\nRefined passage.\n\nAfter.\n"
    )


@pytest.mark.parametrize("selected_child", ["partial", "whole"])
def test_selection_keeps_detached_list_siblings_at_the_same_depth(selected_child: str) -> None:
    text = (
        "Opening.\n\n- Selected parent.\n    - Selected opening and kept ending.\n"
        "    - Keep sibling.\n        - Keep grandchild.\n\nFinal.\n"
    )
    end = text.index("kept ending.")
    retained = "- kept ending.\n"
    if selected_child == "whole":
        end += len("kept ending.")
        retained = ""
    selection = prepare_markdown_selection(text, 0, end)
    assert selection.replace("Refined passage.") == (
        f"Refined passage.\n\n{retained}- Keep sibling.\n    - Keep grandchild.\n\nFinal.\n"
    )


def test_selection_keeps_replacement_out_of_preceding_quote() -> None:
    text = "> Retain opening\n> Rewrite this\n\nSelected passage.\n\nAfter.\n"
    start = text.index("Rewrite this")
    end = text.index("Selected passage.") + len("Selected passage.")
    selection = prepare_markdown_selection(text, start, end)
    assert selection.replace("Refined passage.") == (
        "> Retain opening\n\nRefined passage.\n\nAfter.\n"
    )


def test_cross_format_selection_preserves_combined_emphasis() -> None:
    text = "***Retained and selected***\n\nNext paragraph.\n"
    start = text.index("and selected")
    end = text.index("Next paragraph.") + len("Next paragraph.")
    assert prepare_markdown_selection(text, start, end).replace("Updated.") == (
        "***Retained*** Updated.\n"
    )


def test_drafting_context_uses_only_locked_experimental_data(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    manuscript = tmp_path / "manuscript"
    manuscript.mkdir()
    shutil.copyfile(FIXTURE_DIR / "v2_single_paper.md", manuscript / "paper.md")
    artifacts = tmp_path / "artifacts"
    shutil.copytree(FIXTURE_DIR.parent / "c1/artifacts", artifacts, dirs_exist_ok=True)

    def prompt() -> str:
        return build_drafting_prompt(tmp_path, skill="custom", instruction="Summarize methods")[0]

    assert "temp_r2_monthly" not in prompt()
    registered = artifacts / "registered.json"
    shutil.copyfile(artifacts / "results_manifest.json", registered)
    register_results_manifest(tmp_path, registered)
    assert "temp_r2_monthly=0.68" in prompt()

    changed = registered.read_text(encoding="utf-8").replace("0.68", "0.99")
    registered.write_text(changed, encoding="utf-8")
    assert "temp_r2_monthly" not in prompt()


def test_v1_readonly_compat_then_explicit_migration_keeps_v1_bytes_identical(
    tmp_path: Path,
) -> None:
    init_workspace(tmp_path)
    (tmp_path / "draft_md").mkdir(parents=True, exist_ok=True)
    (tmp_path / "prewrite").mkdir(parents=True, exist_ok=True)
    draft_path = tmp_path / "draft_md" / "draft.md"
    outline_path = tmp_path / "prewrite" / "outline.yaml"
    shutil.copy2(FIXTURE_DIR / "v1_legacy_draft.md", draft_path)
    shutil.copy2(FIXTURE_DIR / "v1_legacy_outline.yaml", outline_path)

    draft_before = _sha256_bytes(draft_path)
    outline_before = _sha256_bytes(outline_path)

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        doc = client.get("/api/document")
        assert doc.status_code == 200
        payload = doc.json()
        assert payload["source_mode"] == "v1_readonly_compat"
        assert payload["read_only"] is True
        assert payload["migration_available"] is True

        # Saving while read-only compat is rejected with 409 ERR_DOC_READONLY_COMPAT
        put_ro = client.put(
            "/api/document",
            json={
                "content": "# Edited",
                "expected_doc_sha256": payload["doc_sha256"],
            },
        )
        assert put_ro.status_code == 409
        assert put_ro.json()["error_code"] == "ERR_DOC_READONLY_COMPAT"

        # Creating AI tasks while read-only compat is rejected with 409 ERR_DOC_READONLY_COMPAT
        task_ro = client.post("/api/tasks", json={"skill": "custom", "instruction": "rewrite"})
        assert task_ro.status_code == 409
        assert task_ro.json()["error_code"] == "ERR_DOC_READONLY_COMPAT"

        # Confirm phrase is strictly required
        bad_mig = client.post("/api/document/migrate", json={"confirm": "YES"})
        assert bad_mig.status_code == 400
        assert bad_mig.json()["error_code"] == "ERR_DOC_MIGRATION_CONFIRMATION_REQUIRED"

        # Wrong content-type returns 415 ERR_REQUEST_INVALID
        wrong_ct = client.put(
            "/api/document",
            data="{}",
            headers={"Content-Type": "text/plain"},
        )
        assert wrong_ct.status_code == 415

        # Explicit migration copies to manuscript/paper.md and leaves v1 files byte-identical
        mig = client.post(
            "/api/document/migrate",
            json={"confirm": "MIGRATE_TO_V2", "target_layout": "single_file"},
        )
        assert mig.status_code == 201
        mig_json = mig.json()
        assert mig_json["source_mode"] == "v2_manuscript"
        assert mig_json["files"] == ["manuscript/paper.md"]
        assert _sha256_bytes(draft_path) == draft_before
        assert _sha256_bytes(outline_path) == outline_before

        # Now editable in manuscript/
        updated = client.get("/api/document").json()
        assert updated["read_only"] is False
        assert updated["source_mode"] == "v2_manuscript"
        put_ok = client.put(
            "/api/document",
            json={
                "content": updated["content"] + "\nAdditional migrated paragraph.\n",
                "file_path": "manuscript/paper.md",
                "expected_doc_sha256": updated["doc_sha256"],
            },
        )
        assert put_ok.status_code == 200
        assert _sha256_bytes(draft_path) == draft_before
        assert _sha256_bytes(outline_path) == outline_before


def test_single_and_multifile_save_external_conflict_and_section_outline(tmp_path: Path) -> None:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURE_DIR / "v2_multi_intro.md", ms / "01-intro.md")
    shutil.copy2(FIXTURE_DIR / "v2_multi_method.md", ms / "02-method.md")

    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        doc = client.get("/api/document").json()
        assert doc["source_mode"] == "v2_manuscript"
        assert doc["file_path"] is None
        assert doc["files"] == ["manuscript/01-intro.md", "manuscript/02-method.md"]
        assert [s["section_id"] for s in doc["sections"]] == ["sec-intro", "sec-method"]

        # Multi-file save without file_path returns 422 ERR_DOC_PATH_INVALID
        missing_fp = client.put(
            "/api/document",
            json={"content": "abc", "expected_doc_sha256": doc["doc_sha256"]},
        )
        assert missing_fp.status_code == 422
        assert missing_fp.json()["error_code"] == "ERR_DOC_PATH_INVALID"

        # Path traversal rejected with 422 ERR_DOC_PATH_INVALID
        bad_fp = client.put(
            "/api/document",
            json={
                "content": "abc",
                "file_path": "../secrets.md",
                "expected_doc_sha256": doc["doc_sha256"],
            },
        )
        assert bad_fp.status_code == 422
        assert bad_fp.json()["error_code"] == "ERR_DOC_PATH_INVALID"

        # Single-file read via optional query param returns exact file text + full hash
        intro_doc = client.get(
            "/api/document", params={"file_path": "manuscript/01-intro.md"}
        ).json()
        assert intro_doc["file_path"] == "manuscript/01-intro.md"
        assert intro_doc["doc_sha256"] == compute_files_sha256(
            tmp_path, ["manuscript/01-intro.md", "manuscript/02-method.md"]
        )

        # Simulate external edit on 02-method.md on disk -> version conflict on save
        (ms / "02-method.md").write_text(
            "<!-- pf:sec=sec-method -->\n## 2. Method\n\nExternal disk edit.\n",
            encoding="utf-8",
            newline="\n",
        )
        conflict = client.put(
            "/api/document",
            json={
                "content": intro_doc["content"] + "\nEditor change.\n",
                "file_path": "manuscript/01-intro.md",
                "expected_doc_sha256": intro_doc["doc_sha256"],
            },
        )
        assert conflict.status_code == 409
        assert conflict.json()["error_code"] == "ERR_DOC_VERSION_CONFLICT"
        latest_sha = conflict.json()["details"]["current_doc_sha256"]

        # Saving with latest full-manuscript SHA succeeds and preserves anchors
        ok_save = client.put(
            "/api/document",
            json={
                "content": intro_doc["content"] + "\nConfirmed editor change.\n",
                "file_path": "manuscript/01-intro.md",
                "expected_doc_sha256": latest_sha,
            },
        )
        assert ok_save.status_code == 200
        assert ok_save.json()["file_path"] == "manuscript/01-intro.md"

        outline = client.get("/api/document/outline").json()
        assert [s["section_id"] for s in outline["sections"]] == ["sec-intro", "sec-method"]

        sec = client.get("/api/document/sections/sec-intro").json()
        assert sec["section"]["section_id"] == "sec-intro"
        assert "<!-- pf:sec=sec-intro -->" in sec["content"]
        assert "Confirmed editor change." in sec["content"]
        assert sec["word_count"] > 0

        hist = client.get("/api/document/history").json()
        assert hist["ok"] is True
        assert isinstance(hist["commits"], list)
