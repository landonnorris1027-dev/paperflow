from __future__ import annotations

import hashlib
import json
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from lxml import etree  # type: ignore[import-untyped]

from paperflow.core.db import init_workspace
from paperflow.engines.outline import (
    extract_protected_text,
    load_outline,
    read_slot_body,
    read_slot_spans,
)
from paperflow.engines.word_bridge import WordBridgeError, export_word_docx

WORD_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "word"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _find_pandoc() -> Path | None:
    found = shutil.which("pandoc")
    if found is not None:
        return Path(found)
    candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Pandoc" / "pandoc.exe"
    return candidate if candidate.is_file() else None


PANDOC = _find_pandoc()
requires_pandoc = pytest.mark.skipif(
    PANDOC is None,
    reason="Pandoc is not installed or not on PATH.",
)


def pandoc_path() -> Path:
    assert PANDOC is not None
    return PANDOC


def prepare(workspace: Path) -> None:
    init_workspace(workspace)
    shutil.copytree(WORD_FIXTURE, workspace, dirs_exist_ok=True)


def normalized_text(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def inspect_bookmarks(docx_path: Path) -> dict[str, dict[str, Any]]:
    with zipfile.ZipFile(docx_path) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    body = root.find(W + "body")
    assert body is not None
    elements = list(body.iter())
    starts = [element for element in elements if element.tag == W + "bookmarkStart"]
    ends = {
        element.get(W + "id"): element
        for element in elements
        if element.tag == W + "bookmarkEnd"
    }
    bookmarks: dict[str, dict[str, Any]] = {}
    for start in starts:
        name = start.get(W + "name")
        bookmark_id = start.get(W + "id")
        assert name is not None and bookmark_id is not None
        end = ends.get(bookmark_id)
        assert end is not None
        parts: list[str] = []
        collecting = False
        for element in elements:
            if element is start:
                collecting = True
                continue
            if element is end:
                break
            if not collecting:
                continue
            if element.tag == W + "p":
                if parts:
                    parts.append("\n")
                continue
            if element.tag == W + "t":
                parts.append(element.text or "")
            elif element.tag == W + "tab":
                parts.append("\t")
            elif element.tag == W + "br":
                parts.append("\n")
        start_index = elements.index(start)
        end_index = elements.index(end)
        bookmarks[name] = {
            "id": bookmark_id,
            "text": "".join(parts),
            "ordered": start_index < end_index,
            "start_index": start_index,
            "end_index": end_index,
        }
    return bookmarks


@requires_pandoc
def test_export_creates_visible_text_and_distinct_bookmarks(workspace: Path) -> None:
    prepare(workspace)
    draft_before = (workspace / "draft_md" / "draft.md").read_bytes()
    outline_before = (workspace / "prewrite" / "outline.yaml").read_bytes()
    result = export_word_docx(workspace, pandoc=pandoc_path())

    assert (workspace / "draft_md" / "draft.md").read_bytes() == draft_before
    assert (workspace / "prewrite" / "outline.yaml").read_bytes() == outline_before
    assert result.docx_path.is_file()
    assert result.baseline_path.is_file()
    document = Document(str(result.docx_path))
    texts = [paragraph.text for paragraph in document.paragraphs]
    full_text = "\n".join(texts)
    assert "Results" in texts
    assert "The following results were approved by the advisor for review." in full_text
    assert "A short bridge separates the two similar paragraphs." in full_text
    assert "End of the advisor review draft." in full_text
    assert full_text.count("The northern basin showed") == 2
    assert "in the second year" in full_text
    assert "pf_slot_" not in full_text

    bookmarks = inspect_bookmarks(result.docx_path)
    assert {"pf_slot_results_a", "pf_slot_results_b"} <= set(bookmarks)
    bookmark_a = bookmarks["pf_slot_results_a"]
    bookmark_b = bookmarks["pf_slot_results_b"]
    assert "southern basin remained stable." in bookmark_a["text"]
    assert "in the second year" not in bookmark_a["text"]
    assert "in the second year" in bookmark_b["text"]
    assert bookmark_a["ordered"] is True
    assert bookmark_b["ordered"] is True
    assert bookmark_a["end_index"] < bookmark_b["start_index"]
    assert bookmark_a["id"] != bookmark_b["id"]

    baseline = json.loads(result.baseline_path.read_text(encoding="utf-8"))
    assert baseline["version"] == 1
    assert baseline["docx_path"] == "submissions/draft_advisor.docx"
    assert baseline["source_draft"] == "draft_md/draft.md"
    assert baseline["outline_path"] == "prewrite/outline.yaml"
    assert baseline["pandoc_version"].startswith("pandoc ")
    assert baseline["docx_sha256"] == hashlib.sha256(result.docx_path.read_bytes()).hexdigest()

    draft_text = normalized_text(workspace / "draft_md" / "draft.md")
    outline = load_outline(workspace)
    spans = read_slot_spans(draft_text, outline)
    assert baseline["source_sha256"] == sha256_text(draft_text)
    assert baseline["protected_text_sha256"] == sha256_text(
        extract_protected_text(draft_text, spans.values())
    )
    assert [slot["slot_id"] for slot in baseline["slots"]] == [
        "results_a",
        "results_b",
    ]
    for slot in baseline["slots"]:
        assert slot["bookmark_name"] == f"pf_slot_{slot['slot_id']}"
        assert slot["body_sha256"] == sha256_text(slot["body"])
        assert slot["paragraph_count"] == 1
        assert slot["visible_text"] in full_text


@requires_pandoc
def test_existing_output_requires_force(workspace: Path) -> None:
    prepare(workspace)
    first = export_word_docx(workspace, pandoc=pandoc_path())

    with pytest.raises(WordBridgeError) as error:
        export_word_docx(workspace, pandoc=pandoc_path())
    assert error.value.code == "ERR_WORD_OUTPUT_EXISTS"

    second = export_word_docx(workspace, pandoc=pandoc_path(), force=True)
    assert second.baseline.baseline_id != first.baseline.baseline_id
    assert second.baseline.docx_sha256 == hashlib.sha256(
        second.docx_path.read_bytes()
    ).hexdigest()


@requires_pandoc
def test_protected_hash_ignores_slot_body_but_tracks_intro(workspace: Path) -> None:
    prepare(workspace)
    first = export_word_docx(workspace, pandoc=pandoc_path())
    first_baseline = json.loads(first.baseline_path.read_text(encoding="utf-8"))

    draft = workspace / "draft_md" / "draft.md"
    text = normalized_text(draft)
    draft.write_text(
        text.replace(
            "southern basin remained stable.",
            "southern basin remained stable and wetter.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    second = export_word_docx(workspace, pandoc=pandoc_path(), force=True)
    second_baseline = json.loads(second.baseline_path.read_text(encoding="utf-8"))

    assert (
        second_baseline["protected_text_sha256"]
        == first_baseline["protected_text_sha256"]
    )
    assert second_baseline["source_sha256"] != first_baseline["source_sha256"]
    assert (
        second_baseline["slots"][0]["body_sha256"]
        != first_baseline["slots"][0]["body_sha256"]
    )
    assert (
        second_baseline["slots"][1]["body_sha256"]
        == first_baseline["slots"][1]["body_sha256"]
    )

    text = normalized_text(draft)
    draft.write_text(
        text.replace(
            "The following results were approved by the advisor for review.",
            "The following results were approved by the advisor for review and revised.",
        ),
        encoding="utf-8",
        newline="\n",
    )
    third = export_word_docx(workspace, pandoc=pandoc_path(), force=True)
    third_baseline = json.loads(third.baseline_path.read_text(encoding="utf-8"))
    assert (
        third_baseline["protected_text_sha256"]
        != second_baseline["protected_text_sha256"]
    )


@requires_pandoc
def test_multiple_paragraphs_inside_one_slot(workspace: Path) -> None:
    prepare(workspace)
    draft = workspace / "draft_md" / "draft.md"
    text = normalized_text(draft)
    draft.write_text(
        text.replace(
            "stable.\n<!-- SLOT_END: results_a -->",
            "stable.\n\nA second paragraph inside the same slot.\n"
            "<!-- SLOT_END: results_a -->",
        ),
        encoding="utf-8",
        newline="\n",
    )

    result = export_word_docx(workspace, pandoc=pandoc_path())
    baseline = json.loads(result.baseline_path.read_text(encoding="utf-8"))
    assert baseline["slots"][0]["paragraph_count"] == 2
    assert "A second paragraph inside the same slot." in baseline["slots"][0][
        "visible_text"
    ]
    bookmarks = inspect_bookmarks(result.docx_path)
    assert "A second paragraph inside the same slot." in bookmarks[
        "pf_slot_results_a"
    ]["text"]
    assert "in the second year" not in bookmarks["pf_slot_results_a"]["text"]


@requires_pandoc
def test_identical_slot_text_still_maps_by_bookmark(workspace: Path) -> None:
    prepare(workspace)
    draft = workspace / "draft_md" / "draft.md"
    text = normalized_text(draft)
    draft.write_text(
        text.replace(
            "southern basin remained stable in the second year.",
            "southern basin remained stable.",
        ),
        encoding="utf-8",
        newline="\n",
    )

    result = export_word_docx(workspace, pandoc=pandoc_path())
    bookmarks = inspect_bookmarks(result.docx_path)
    bookmark_a = bookmarks["pf_slot_results_a"]
    bookmark_b = bookmarks["pf_slot_results_b"]
    assert bookmark_a["text"] == bookmark_b["text"]
    assert bookmark_a["start_index"] != bookmark_b["start_index"]
    assert bookmark_a["end_index"] < bookmark_b["start_index"]

    baseline = json.loads(result.baseline_path.read_text(encoding="utf-8"))
    assert baseline["slots"][0]["body"] == baseline["slots"][1]["body"]
    assert baseline["slots"][0]["body_sha256"] == baseline["slots"][1]["body_sha256"]
    assert (
        baseline["slots"][0]["bookmark_name"]
        != baseline["slots"][1]["bookmark_name"]
    )


def test_slot_spans_match_read_slot_body(workspace: Path) -> None:
    prepare(workspace)
    draft_text = normalized_text(workspace / "draft_md" / "draft.md")
    outline = load_outline(workspace)
    spans = read_slot_spans(draft_text, outline)

    for slot_id in outline.slots:
        body = read_slot_body(workspace, slot_id, outline=outline)
        assert draft_text[spans[slot_id].body_start : spans[slot_id].body_end] == body.body
        assert sha256_text(body.body) == body.content_hash

    protected = extract_protected_text(draft_text, spans.values())
    assert "The following results were approved by the advisor for review." in protected
    assert "A short bridge separates the two similar paragraphs." in protected
    assert "northern basin" not in protected
    assert "SLOT_START: results_a" in protected
    assert "SLOT_END: results_b" in protected


def test_missing_pandoc_is_reported(workspace: Path) -> None:
    prepare(workspace)
    with pytest.raises(WordBridgeError) as error:
        export_word_docx(workspace, pandoc=workspace / "missing-pandoc.exe")
    assert error.value.code == "ERR_PANDOC_MISSING"


def test_invalid_bookmark_name_is_rejected(workspace: Path) -> None:
    prepare(workspace)
    outline = workspace / "prewrite" / "outline.yaml"
    outline.write_text(
        outline.read_text(encoding="utf-8").replace("results_a:", "results-a:"),
        encoding="utf-8",
        newline="\n",
    )
    draft = workspace / "draft_md" / "draft.md"
    draft.write_text(
        normalized_text(draft).replace("results_a", "results-a"),
        encoding="utf-8",
        newline="\n",
    )

    with pytest.raises(WordBridgeError) as error:
        export_word_docx(workspace)
    assert error.value.code == "ERR_INVALID_BOOKMARK_NAME"


def test_missing_fence_is_rejected(workspace: Path) -> None:
    prepare(workspace)
    draft = workspace / "draft_md" / "draft.md"
    draft.write_text(
        normalized_text(draft).replace("<!-- SLOT_END: results_b -->\n", ""),
        encoding="utf-8",
        newline="\n",
    )

    with pytest.raises(WordBridgeError) as error:
        export_word_docx(workspace)
    assert error.value.code == "ERR_WORD_SLOT_CONTEXT"


def test_output_outside_workspace_is_rejected(workspace: Path) -> None:
    prepare(workspace)
    with pytest.raises(WordBridgeError) as error:
        export_word_docx(workspace, output=workspace.parent / "outside.docx")
    assert error.value.code == "ERR_WORD_PATH_OUTSIDE"

@requires_pandoc
def test_export_preserves_late_baseline_and_unrelated_files(
    workspace: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare(workspace)
    output = workspace / "submissions" / "draft_advisor.docx"
    baseline = workspace / ".paperflow" / "word_baselines" / "draft_advisor.json"
    baseline.parent.mkdir()
    neighbor = output.with_suffix(".docx.bak")
    neighbor.write_bytes(b"unrelated backup")
    from paperflow.engines import word_bridge

    verify = word_bridge._verify_docx

    def verify_with_concurrent_output(path: Path, spans: Any) -> Any:
        visible = verify(path, spans)
        baseline.write_bytes(b"another export")
        return visible

    monkeypatch.setattr(word_bridge, "_verify_docx", verify_with_concurrent_output)
    with pytest.raises(WordBridgeError) as error:
        export_word_docx(workspace, pandoc=pandoc_path())
    assert error.value.code == "ERR_WORD_BASELINE_EXISTS"
    assert not output.exists()
    assert baseline.read_bytes() == b"another export"
    assert neighbor.read_bytes() == b"unrelated backup"


@requires_pandoc
def test_force_rolls_back_docx_when_baseline_replacement_fails(
    workspace: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepare(workspace)
    result = export_word_docx(workspace, pandoc=pandoc_path())
    before = [path.read_bytes() for path in (result.docx_path, result.baseline_path)]
    original_replace = Path.replace

    def fail_for_baseline(self: Path, target: Path) -> Path:
        if target == result.baseline_path:
            raise PermissionError("baseline is locked")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_for_baseline)
    with pytest.raises(WordBridgeError) as error:
        export_word_docx(workspace, pandoc=pandoc_path(), force=True)
    assert error.value.code == "ERR_WORD_WRITE_FAILED"
    assert [path.read_bytes() for path in (result.docx_path, result.baseline_path)] == before
