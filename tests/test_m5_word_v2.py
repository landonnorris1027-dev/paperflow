"""Milestone 5 regression tests for v2 Word export, import, 3-way merge, and review routes."""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from lxml import etree

from paperflow.api.app import create_app
from paperflow.core.db import init_workspace
from paperflow.drafting import list_document_history
from paperflow.engines.word_bridge import V2_BOOKMARK_PREFIX, export_word_docx
from paperflow.engines.word_review import (
    WordBridgeError,
    _v2_find_span_in_markdown,
    approve_word_proposal,
    comment_word_proposal,
    import_word_proposals,
)
from paperflow.figures import update_figure, upload_figure
from paperflow.worktree import undo_worktree_merge

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{_W_NS}}}"
_XML_NS = "http://www.w3.org/XML/1998/namespace"


def _setup_v2_workspace(tmp_path: Path, *, multifile: bool = False, crlf: bool = False) -> Path:
    init_workspace(tmp_path)
    ms = tmp_path / "manuscript"
    ms.mkdir(parents=True, exist_ok=True)
    svg_bytes = (
        b'<svg xmlns="http://www.w3.org/2000/svg" width="120" height="80">'
        b'<rect x="10" y="10" width="100" height="60" fill="#2563EB"/>'
        b"</svg>"
    )
    upload_figure(
        tmp_path,
        filename="fig_pipeline.svg",
        data=svg_bytes,
        caption="End-to-end verification pipeline.",
        fig_key="fig:pipeline",
    )

    eol = "\r\n" if crlf else "\n"
    if multifile:
        p1 = ms / "01_intro.md"
        p1.write_bytes(
            (
                "<!-- pf:sec=intro -->"
                + eol
                + "# 1 Introduction"
                + eol
                + eol
                + "Graph retrieval improves multi-hop reasoning across benchmarks "
                + "[Fig:fig:pipeline]."
                + eol
                + eol
                + "Existing baselines ignore explicit citation boundaries."
                + eol
            ).encode("utf-8")
        )
        p2 = ms / "02_method.md"
        p2.write_bytes(
            (
                "<!-- pf:sec=method -->"
                + eol
                + "# 2 Method"
                + eol
                + eol
                + "Our verifier cross-checks every numerical statement against source tables."
                + eol
            ).encode("utf-8")
        )
    else:
        paper = ms / "paper.md"
        paper.write_bytes(
            (
                "<!-- pf:sec=intro -->"
                + eol
                + "# 1 Introduction"
                + eol
                + eol
                + "Graph retrieval improves multi-hop reasoning across benchmarks "
                + "[Fig:fig:pipeline]."
                + eol
                + eol
                + "Existing baselines ignore explicit citation boundaries."
                + eol
            ).encode("utf-8")
        )
    return tmp_path


def _rewrite_docx_xml(
    source_docx: Path,
    target_docx: Path,
    mutator: Any,
    *,
    comments_xml: bytes | None = None,
) -> Path:
    with zipfile.ZipFile(source_docx, "r") as zin:
        items = {name: zin.read(name) for name in zin.namelist()}

    root = etree.fromstring(items["word/document.xml"])
    mutator(root)
    items["word/document.xml"] = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    if comments_xml is not None:
        items["word/comments.xml"] = comments_xml

    with zipfile.ZipFile(target_docx, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, data in items.items():
            zout.writestr(name, data)
    return target_docx


def _replace_text_with_track_change(root: Any, old: str, new: str) -> bool:
    for t_el in root.iter(f"{_W}t"):
        text = t_el.text or ""
        idx = text.find(old)
        if idx < 0:
            continue
        run = t_el.getparent()
        parent = run.getparent()
        pos = list(parent).index(run)
        prefix = text[:idx]
        suffix = text[idx + len(old) :]
        t_el.text = prefix
        if prefix.endswith(" ") or prefix.startswith(" "):
            t_el.set(f"{{{_XML_NS}}}space", "preserve")

        del_el = etree.Element(f"{_W}del")
        del_el.set(f"{_W}id", "901")
        del_el.set(f"{_W}author", "Advisor")
        del_run = etree.SubElement(del_el, f"{_W}r")
        del_t = etree.SubElement(del_run, f"{_W}delText")
        del_t.set(f"{{{_XML_NS}}}space", "preserve")
        del_t.text = old

        ins_el = etree.Element(f"{_W}ins")
        ins_el.set(f"{_W}id", "902")
        ins_el.set(f"{_W}author", "Advisor")
        ins_run = etree.SubElement(ins_el, f"{_W}r")
        ins_t = etree.SubElement(ins_run, f"{_W}t")
        ins_t.set(f"{{{_XML_NS}}}space", "preserve")
        ins_t.text = new

        insert_cursor = pos + 1
        parent.insert(insert_cursor, del_el)
        parent.insert(insert_cursor + 1, ins_el)
        if suffix:
            suf_run = etree.Element(f"{_W}r")
            suf_t = etree.SubElement(suf_run, f"{_W}t")
            suf_t.set(f"{{{_XML_NS}}}space", "preserve")
            suf_t.text = suffix
            parent.insert(insert_cursor + 2, suf_run)
        return True
    return False


def test_v2_word_export_embeds_images_captions_and_multifile_bookmarks(tmp_path: Path) -> None:
    root = _setup_v2_workspace(tmp_path, multifile=True)
    caption = r"End-to-end verification pipeline A \ B ^ C ~ D; a*b*c and $x^2$."
    update_figure(root, "fig:pipeline", caption=caption)
    figure = next((root / "figures").glob("*.svg"))
    intro = root / "manuscript" / "01_intro.md"
    indented_example = f"![Example](../figures/{figure.name}) [Fig:fig:fake]"
    with intro.open("a", encoding="utf-8") as stream:
        stream.write(
            f"\n![Legacy caption](../figures/{figure.name})\n\n`[Fig:fig:pipeline]`\n"
            f"\n    {indented_example}\n"
        )
    res = export_word_docx(root)

    assert res.baseline.mode == "v2_manuscript"
    assert res.baseline.source_files == ["manuscript/01_intro.md", "manuscript/02_method.md"]
    assert len(res.baseline.anchors) == 8
    assert all(a.bookmark_name.startswith(V2_BOOKMARK_PREFIX) for a in res.baseline.anchors)

    with zipfile.ZipFile(res.docx_path) as zf:
        names = set(zf.namelist())
        media = [n for n in names if n.startswith("word/media/")]
        assert len(media) == 1, "The same registered SVG should be embedded once."
        doc_xml = zf.read("word/document.xml").decode("utf-8")
        doc_text = "".join(etree.fromstring(doc_xml.encode("utf-8")).itertext())
        assert "Fig. 1" in doc_xml
        assert caption in doc_text
        assert "Legacy caption" not in doc_xml
        assert "[Fig:fig:pipeline]" in doc_xml
        assert indented_example in doc_text


def test_word_approval_uses_bookmark_for_duplicate_paragraph_and_can_undo(tmp_path: Path) -> None:
    root = _setup_v2_workspace(tmp_path)
    paper = root / "manuscript" / "paper.md"
    duplicate = "The available evidence remains preliminary."
    original = f"# First\n\n{duplicate}\n\n$$E = mc^2$$\n\n---\n\n# Second\n\n{duplicate}\n"
    paper.write_text(original, encoding="utf-8", newline="\n")
    client = TestClient(create_app(workspace=root), base_url="http://127.0.0.1")
    response = client.post("/api/word/export", headers={"Origin": "http://127.0.0.1"}, json={})
    assert response.status_code == 200, response.text
    exported = response.json()
    anchors = {anchor["body"]: anchor for anchor in exported["anchors"]}
    assert "E" in anchors["$$E = mc^2$$"]["visible_text"]
    assert anchors["---"]["visible_text"] == ""
    exported_path = root / exported["docx_path"]
    with zipfile.ZipFile(exported_path) as archive:
        document = etree.fromstring(archive.read("word/document.xml"))
        assert document.xpath("//*[local-name()='oMath']")
    reviewed = root / "submissions" / "reviewed.docx"

    def revise_second(tree: Any) -> None:
        duplicates = [
            para for para in tree.iter(f"{_W}p")
            if duplicate in "".join(para.itertext())
        ]
        assert len(duplicates) == 2
        assert _replace_text_with_track_change(duplicates[1], "preliminary", "inconclusive")

    _rewrite_docx_xml(exported_path, reviewed, revise_second)
    notes = root / "notes.md"
    notes.write_text("Unrelated author material.\n", encoding="utf-8")
    assert not (root / ".git").exists()
    proposal, = import_word_proposals(root, reviewed).proposals
    result = approve_word_proposal(root, str(proposal.proposal_id))
    assert result.proposal.status.value == "accepted"
    git = shutil.which("git")
    assert git is not None
    tracked = subprocess.check_output(
        [git, "ls-tree", "-r", "--name-only", "HEAD"], cwd=root, encoding="utf-8",
    )
    assert tracked.splitlines() == ["manuscript/paper.md"]
    assert notes.read_text(encoding="utf-8") == "Unrelated author material.\n"
    decision = client.post(
        f"/api/word/proposals/{proposal.proposal_id}/comment",
        headers={"Origin": "http://127.0.0.1"},
        json={"comment": "Revise now", "action": "revise_now"},
    )
    assert decision.status_code == 409
    assert decision.json()["error_code"] == "ERR_WORD_PROPOSAL_NOT_PENDING"
    assert client.get("/api/tasks").json()["tasks"] == []
    expected = original.removesuffix(f"{duplicate}\n") + duplicate.replace(
        "preliminary", "inconclusive"
    ) + "\n"
    assert paper.read_text(encoding="utf-8") == expected
    acceptance = next(entry for entry in list_document_history(root) if entry.can_undo)
    undo_worktree_merge(root, acceptance.commit_sha)
    assert paper.read_text(encoding="utf-8") == original


def test_v2_word_import_three_way_merge_crlf_and_conflict(tmp_path: Path) -> None:
    root = _setup_v2_workspace(tmp_path, multifile=False, crlf=True)
    exported = export_word_docx(root)

    reviewed = root / "submissions" / "reviewed.docx"

    def _mutate(xml_root: Any) -> None:
        ok = _replace_text_with_track_change(
            xml_root,
            "multi-hop reasoning across benchmarks",
            "multi-hop biomedical reasoning across curated benchmarks",
        )
        assert ok

    _rewrite_docx_xml(exported.docx_path, reviewed, _mutate)
    report = import_word_proposals(root, reviewed)
    assert report.inserted == 1
    prop = report.proposals[0]
    assert prop.mode == "v2_manuscript"
    assert prop.file_path == "manuscript/paper.md"
    assert prop.before_markdown is not None
    assert prop.after_markdown is not None
    assert "multi-hop biomedical reasoning across curated benchmarks" in prop.after_markdown

    # External edit on a DIFFERENT paragraph succeeds cleanly via 3-way merge & preserves CRLF
    paper_path = root / "manuscript" / "paper.md"
    raw = paper_path.read_bytes().decode("utf-8")
    paper_path.write_bytes(
        raw.replace(
            "Existing baselines ignore explicit citation boundaries.",
            "Existing baselines ignore explicit citation boundaries and units.",
        ).encode("utf-8")
    )

    approval = approve_word_proposal(root, str(prop.proposal_id))
    assert approval.draft_changed is True
    updated_bytes = paper_path.read_bytes()
    assert b"\r\n" in updated_bytes
    updated_text = updated_bytes.decode("utf-8")
    assert "multi-hop biomedical reasoning across curated benchmarks" in updated_text
    assert "Existing baselines ignore explicit citation boundaries and units." in updated_text

    # Conflict scenario when external edit touches the SAME block
    exported2 = export_word_docx(root, output="submissions/round2.docx", force=True)
    reviewed2 = root / "submissions" / "reviewed2.docx"
    _rewrite_docx_xml(
        exported2.docx_path,
        reviewed2,
        lambda xr: _replace_text_with_track_change(
            xr,
            "multi-hop biomedical reasoning",
            "deep reasoning",
        ),
    )
    report2 = import_word_proposals(root, reviewed2, baseline=exported2.baseline_path)
    conflict_prop = report2.proposals[0]

    # Conflicting external edit on the same line
    raw2 = paper_path.read_bytes().decode("utf-8")
    paper_path.write_bytes(
        raw2.replace(
            "multi-hop biomedical reasoning across curated benchmarks",
            "manual rewrite breaking overlap",
        ).encode("utf-8")
    )

    client = TestClient(create_app(workspace=root), base_url="http://127.0.0.1")
    resp = client.post(
        f"/api/word/proposals/{conflict_prop.proposal_id}/approve",
        json={},
        headers={"Origin": "http://127.0.0.1"},
    )
    assert resp.status_code == 409
    assert resp.json()["error_code"] == "ERR_MERGE_CONFLICT"


def test_word_review_locates_overlapping_occurrences_by_both_contexts() -> None:
    paragraph = "The motif ABABA appears in both data sets."
    before = "The motif AB"
    after = " appears in both data sets."
    assert _v2_find_span_in_markdown(paragraph, "ABA", before, after) == (
        len(before), len(before) + len("ABA")
    )
    assert _v2_find_span_in_markdown(paragraph, "ABA", "The motif A", after) is None


@pytest.mark.parametrize(
    ("original", "word_old", "word_new", "author_old", "author_new", "status", "expected"),
    [
        ("我们认为估计稳定且冬季方差较低。", "稳定", "稳健", "冬季", "春季", 200,
         "我们认为估计稳健且春季方差较低。"),
        ("We measured low low during winter.", "low ", "", "low", "high", 409,
         "We measured high low during winter."),
        ("We measured low low during winter.", "low", "high", "low ", "", 409,
         "We measured low during winter."),
    ],
)
def test_word_review_merge_keeps_exact_revision_location(
    tmp_path: Path, original: str, word_old: str, word_new: str, author_old: str,
    author_new: str, status: int, expected: str,
) -> None:
    root = _setup_v2_workspace(tmp_path)
    paper = root / "manuscript" / "paper.md"
    paper.write_text(f"# Results\n\n{original}\n", encoding="utf-8", newline="\n")
    exported = export_word_docx(root)
    reviewed = root / "submissions" / "reviewed.docx"

    def revise(tree: Any) -> None:
        assert _replace_text_with_track_change(tree, word_old, word_new)
        if not word_new:
            for insertion in list(tree.iter(f"{_W}ins")):
                insertion.getparent().remove(insertion)

    _rewrite_docx_xml(exported.docx_path, reviewed, revise)
    origin = "http://127.0.0.1"
    app = create_app(root, offline=True)
    with TestClient(app, base_url=origin, headers={"Origin": origin}) as client:
        imported = client.post("/api/word/import", json={"docx_path": "submissions/reviewed.docx"})
        assert imported.status_code == 200, imported.text
        proposal, = imported.json()["proposals"]
        assert proposal["after_markdown"] == original.replace(word_old, word_new, 1)
        author_text = original.replace(author_old, author_new, 1)
        paper.write_text(f"# Results\n\n{author_text}\n", encoding="utf-8", newline="\n")
        approval = client.post(f"/api/word/proposals/{proposal['proposal_id']}/approve", json={})
        assert approval.status_code == status, approval.text
        if status == 409:
            assert approval.json()["error_code"] == "ERR_MERGE_CONFLICT"
    assert paper.read_text(encoding="utf-8") == f"# Results\n\n{expected}\n"


def test_word_review_uses_original_context_for_two_revisions_in_one_line(tmp_path: Path) -> None:
    root = _setup_v2_workspace(tmp_path)
    paper = root / "manuscript" / "paper.md"
    original = (
        "# Results\n\nWe conclude that\nin winter, estimates are stable and variances remain low.\n"
    )
    paper.write_text(original, encoding="utf-8", newline="\n")
    exported = export_word_docx(root)
    reviewed = root / "submissions" / "reviewed.docx"

    def revise(tree: Any) -> None:
        assert _replace_text_with_track_change(tree, "stable", "robust")
        assert _replace_text_with_track_change(tree, "low", "small")
        track_changes = [node for node in tree.iter() if node.tag in {f"{_W}ins", f"{_W}del"}]
        for word_id, node in enumerate(track_changes, start=1000):
            node.set(f"{_W}id", str(word_id))

    _rewrite_docx_xml(exported.docx_path, reviewed, revise)
    report = import_word_proposals(root, reviewed)
    assert len(report.proposals) == 2
    first, second = report.proposals
    assert approve_word_proposal(root, str(first.proposal_id)).draft_changed
    discussion = "\n## Discussion\n\nThe author added a separate section.\n"
    author_text = paper.read_text(encoding="utf-8").replace("winter", "spring") + discussion
    paper.write_text(author_text, encoding="utf-8", newline="\n")
    assert approve_word_proposal(root, str(second.proposal_id)).draft_changed
    assert paper.read_text(encoding="utf-8") == author_text.replace("low", "small")


def test_word_review_requires_explicit_markdown_for_unsafe_text_edits(tmp_path: Path) -> None:
    root = _setup_v2_workspace(tmp_path)
    paper = root / "manuscript" / "paper.md"
    sentence = "The test showed **marked** improvement. A follow-up found marked improvement."
    figure_sentence = "The overall setup is shown in [Fig:fig:pipeline]."
    original = f"# Results\n\n{sentence}\n\n{figure_sentence}\n"
    paper.write_text(original, encoding="utf-8", newline="\n")
    exported = export_word_docx(root)
    reviewed = root / "submissions" / "reviewed.docx"
    comments_xml = (
        f'<w:comments xmlns:w="{_W_NS}"><w:comment w:id="1" w:author="Advisor">'
        "<w:p><w:r><w:t>Clarify the caption.</w:t></w:r></w:p></w:comment></w:comments>"
    ).encode()

    def revise(tree: Any) -> None:
        paragraphs = list(tree.iter(f"{_W}p"))
        result = next(p for p in paragraphs if "The test showed" in "".join(p.itertext()))
        runs = list(result.iter(f"{_W}t"))
        marked = next(node for node in runs if node.text == "marked")
        ending = runs[runs.index(marked) + 1:]
        # Word presents the across-format selection as one continuous visible change.
        marked.text += "".join(node.text or "" for node in ending)
        for node in ending:
            node.getparent().getparent().remove(node.getparent())
        assert _replace_text_with_track_change(result, "marked improvement.", "modest gains.")

        figure = next(p for p in paragraphs if "The overall setup" in "".join(p.itertext()))
        before, anchor, after = "".join(figure.itertext()).partition("Fig. 1")
        assert anchor
        for run in list(figure.findall(f"{_W}r")):
            figure.remove(run)
        nodes = [etree.Element(f"{_W}r") for _ in range(3)]
        for node, value in zip(nodes, (before, "Fig. 1", after), strict=True):
            etree.SubElement(node, f"{_W}t", {f"{{{_XML_NS}}}space": "preserve"}).text = value
        start = etree.Element(f"{_W}commentRangeStart", {f"{_W}id": "1"})
        end = etree.Element(f"{_W}commentRangeEnd", {f"{_W}id": "1"})
        figure.extend((nodes[0], start, nodes[1], end, nodes[2]))

    _rewrite_docx_xml(exported.docx_path, reviewed, revise, comments_xml=comments_xml)
    origin = "http://127.0.0.1"
    with TestClient(create_app(root), base_url=origin, headers={"Origin": origin}) as client:
        imported = client.post("/api/word/import", json={"docx_path": "submissions/reviewed.docx"})
        assert imported.status_code == 200, imported.text
        proposals = {proposal["kind"]: proposal for proposal in imported.json()["proposals"]}
        revision = proposals["replace"]
        assert revision["before_markdown"] == revision["after_markdown"] == sentence
        revise_url = f"/api/word/proposals/{revision['proposal_id']}/approve"
        rejected_revision = client.post(revise_url, json={})
        assert rejected_revision.json()["error_code"] == "ERR_WORD_ANCHOR_NOT_FOUND"
        comment = proposals["comment"]
        assert comment["anchor_text"] == "Fig. 1"
        comment_url = f"/api/word/proposals/{comment['proposal_id']}/approve"
        comment_attempt = client.post(comment_url, json={"replacement": "the summary figure"})
        assert comment_attempt.json()["error_code"] == "ERR_WORD_ANCHOR_NOT_FOUND"
        assert paper.read_text(encoding="utf-8") == original
        edited = "The test showed **modest** gains. A follow-up found marked improvement."
        decision = client.post(revise_url, json={"after_markdown": edited})
        assert decision.status_code == 200, decision.text
        assert paper.read_text(encoding="utf-8") == original.replace(sentence, edited)


def test_v2_word_cross_paragraph_unmapped_and_comment(tmp_path: Path) -> None:
    root = _setup_v2_workspace(tmp_path, multifile=False)
    # Add two similar short paragraphs to test bookmark-less ambiguity -> unmapped
    paper_path = root / "manuscript" / "paper.md"
    paper_path.write_text(
        "<!-- pf:sec=intro -->\n"
        "# 1 Introduction\n\n"
        "Alpha metrics improved strongly across Dataset A with reproducible scripts.\n\n"
        "Beta metrics improved strongly across Dataset B with clean evaluation.\n",
        encoding="utf-8",
    )
    exported = export_word_docx(root)
    reviewed = root / "submissions" / "reviewed_x.docx"

    comments_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:comments xmlns:w="{_W_NS}">'
        '<w:comment w:id="1" w:author="Reviewer" w:date="2026-04-01T10:00:00Z">'
        "<w:p><w:r><w:t>Tighten both paragraphs together.</w:t></w:r></w:p>"
        "</w:comment>"
        "</w:comments>"
    ).encode()

    def _mutate_cross_and_unmapped(xml_root: Any) -> None:
        # 1) Cross-paragraph comment spanning Alpha and Beta paragraphs
        paragraphs = list(xml_root.iter(f"{_W}p"))
        p_alpha = next(p for p in paragraphs if "Alpha metrics" in "".join(p.itertext()))
        p_beta = next(p for p in paragraphs if "Beta metrics" in "".join(p.itertext()))
        c_start = etree.Element(f"{_W}commentRangeStart")
        c_start.set(f"{_W}id", "1")
        c_end = etree.Element(f"{_W}commentRangeEnd")
        c_end.set(f"{_W}id", "1")
        p_alpha.insert(0, c_start)
        p_beta.append(c_end)
        # 2) Track change whose bookmark is stripped cleanly -> unmapped short edit
        bms = list(xml_root.iter(f"{_W}bookmarkStart")) + list(xml_root.iter(f"{_W}bookmarkEnd"))
        for bm in bms:
            bm.getparent().remove(bm)
        # Short deletion not unique enough -> unmapped (single short token)
        _replace_text_with_track_change(xml_root, "strongly", "consistently")

    _rewrite_docx_xml(
        exported.docx_path,
        reviewed,
        _mutate_cross_and_unmapped,
        comments_xml=comments_xml,
    )
    # Also test bookmark intact cross-paragraph on clean second export
    exported_clean = export_word_docx(root, output="submissions/clean_cross.docx", force=True)
    reviewed_clean = root / "submissions" / "reviewed_clean_cross.docx"

    def _mutate_cross_with_bm(xml_root: Any) -> None:
        paragraphs = list(xml_root.iter(f"{_W}p"))
        p_alpha = next(p for p in paragraphs if "Alpha metrics" in "".join(p.itertext()))
        p_beta = next(p for p in paragraphs if "Beta metrics" in "".join(p.itertext()))
        c_start = etree.Element(f"{_W}commentRangeStart")
        c_start.set(f"{_W}id", "1")
        c_end = etree.Element(f"{_W}commentRangeEnd")
        c_end.set(f"{_W}id", "1")
        p_alpha.insert(0, c_start)
        p_beta.append(c_end)

    _rewrite_docx_xml(
        exported_clean.docx_path,
        reviewed_clean,
        _mutate_cross_with_bm,
        comments_xml=comments_xml,
    )
    report_cross = import_word_proposals(
        root,
        reviewed_clean,
        baseline=".paperflow/word_baselines/clean_cross.json",
    )
    cross_comment = report_cross.proposals[0]
    assert len(cross_comment.target_blocks) >= 2

    # Save author comment without mutating draft
    updated_prop = comment_word_proposal(
        root,
        str(cross_comment.proposal_id),
        comment="Will merge both metric sentences after re-running ablation.",
    )
    assert len(updated_prop.comments) == 1
    assert updated_prop.status.value == "pending"

    # Unmapped revision preserves content and requires explicit target_block_id
    report_unmapped = import_word_proposals(root, reviewed, baseline=exported.baseline_path)
    rev_unmapped = next(p for p in report_unmapped.proposals if p.kind.value == "replace")
    assert rev_unmapped.mapping_status.value == "unmapped"
    try:
        approve_word_proposal(root, str(rev_unmapped.proposal_id))
        raise AssertionError("Expected unmapped error without explicit target_block_id")
    except WordBridgeError as exc:
        assert exc.code == "ERR_WORD_PROPOSAL_UNMAPPED"

    # Author explicitly targets Alpha block to resolve unmapped revision
    alpha_block_id = next(
        a.block_id for a in exported.baseline.anchors if "Alpha metrics" in a.body
    )
    resolved = approve_word_proposal(
        root,
        str(rev_unmapped.proposal_id),
        target_block_id=alpha_block_id,
    )
    assert resolved.draft_changed is True
    updated_alpha = paper_path.read_text(encoding="utf-8")
    assert "Alpha metrics improved consistently across Dataset A" in updated_alpha
