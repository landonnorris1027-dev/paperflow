from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import zipfile
from pathlib import Path

import pytest
from lxml import etree  # type: ignore[import-untyped]

from paperflow.core.db import init_workspace
from paperflow.core.models import (
    WordExportBaseline,
    WordMappingStatus,
    WordProposalKind,
    WordProposalStatus,
)
from paperflow.engines import word_review
from paperflow.engines.word_bridge import WordBridgeError
from paperflow.engines.word_review import (
    approve_word_proposal,
    get_word_proposal,
    import_word_proposals,
    list_word_proposals,
    reject_word_proposal,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "word_review"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def prepare(workspace: Path, docx_name: str = "reviewed.docx") -> tuple[Path, Path]:
    init_workspace(workspace)
    shutil.copytree(FIXTURE / "prewrite", workspace / "prewrite", dirs_exist_ok=True)
    shutil.copytree(FIXTURE / "draft_md", workspace / "draft_md", dirs_exist_ok=True)
    baseline_path = workspace / ".paperflow" / "word_baselines" / "draft_advisor.json"
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE / "baseline.json", baseline_path)
    (workspace / "submissions").mkdir(exist_ok=True)
    docx_path = workspace / "submissions" / docx_name
    shutil.copyfile(FIXTURE / docx_name, docx_path)
    return docx_path, baseline_path


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def find_proposal(report, **criteria):
    for proposal in report.proposals:
        if all(getattr(proposal, key) == value for key, value in criteria.items()):
            return proposal
    raise AssertionError(f"No proposal matched {criteria}: {report.proposals!r}")


def test_import_maps_cross_slot_and_revisions_without_touching_source(
    workspace: Path,
) -> None:
    docx_path, baseline_path = prepare(workspace)
    draft_path = workspace / "draft_md" / "draft.md"
    outline_path = workspace / "prewrite" / "outline.yaml"
    draft_before = draft_path.read_bytes()
    outline_before = outline_path.read_bytes()
    baseline_before = baseline_path.read_bytes()
    docx_before = docx_path.read_bytes()

    report = import_word_proposals(workspace, docx_path, baseline=baseline_path)

    assert report.inserted == 8
    assert report.skipped == 0
    assert report.to_dict()["mapped"] == 6
    assert report.to_dict()["protected"] == 2
    assert report.to_dict()["unmapped"] == 0
    assert draft_path.read_bytes() == draft_before
    assert outline_path.read_bytes() == outline_before
    assert baseline_path.read_bytes() == baseline_before
    assert docx_path.read_bytes() == docx_before

    cross = next(
        proposal
        for proposal in report.proposals
        if proposal.kind is WordProposalKind.COMMENT
        and len(proposal.affected_slots) == 2
    )
    assert cross.mapping_status is WordMappingStatus.MAPPED
    assert cross.affected_slots == ["results_a", "results_b"]
    assert "15%" in cross.anchor_text
    assert "12%" in cross.anchor_text
    assert "cross-slot" in cross.mapping_reason

    ambiguous = find_proposal(report, original_text="southern basin remained stable")
    assert ambiguous.kind is WordProposalKind.COMMENT
    assert ambiguous.mapping_status is WordMappingStatus.MAPPED
    assert ambiguous.affected_slots == ["results_a"]

    b_comment = find_proposal(report, original_text="stable")
    assert b_comment.affected_slots == ["results_b"]
    assert "unchanged" in b_comment.proposed_text

    a_replace = find_proposal(report, kind=WordProposalKind.REPLACE, original_text="12%")
    assert a_replace.affected_slots == ["results_a"]
    assert a_replace.proposed_text == "15%"

    b_delete = find_proposal(report, kind=WordProposalKind.DELETE)
    assert b_delete.original_text == " in the second year"
    assert b_delete.affected_slots == ["results_b"]

    b_insert = find_proposal(report, kind=WordProposalKind.INSERT)
    assert b_insert.affected_slots == ["results_b"]
    assert b_insert.proposed_text == "also "
    assert b_insert.mapping_status is WordMappingStatus.MAPPED

    topic = find_proposal(
        report,
        kind=WordProposalKind.REPLACE,
        original_text="primary test region",
    )
    assert topic.mapping_status is WordMappingStatus.PROTECTED
    assert topic.affected_slots == []
    assert topic.proposed_text == "primary validation region"

    closing = find_proposal(
        report,
        kind=WordProposalKind.REPLACE,
        original_text="remains provisional",
    )
    assert closing.mapping_status is WordMappingStatus.PROTECTED
    assert closing.proposed_text == "remains preliminary"

    again = import_word_proposals(workspace, docx_path, baseline=baseline_path)
    assert again.inserted == 0
    assert again.skipped == 8
    assert draft_path.read_bytes() == draft_before
    assert baseline_path.read_bytes() == baseline_before
    assert len(list_word_proposals(workspace)) == 8


def test_bookmark_loss_falls_back_and_preserves_ambiguity(workspace: Path) -> None:
    docx_path, baseline_path = prepare(workspace, "reviewed_no_bookmarks.docx")
    draft_before = (workspace / "draft_md" / "draft.md").read_bytes()
    baseline_before = baseline_path.read_bytes()

    report = import_word_proposals(workspace, docx_path, baseline=baseline_path)

    assert report.inserted == 8
    assert report.to_dict()["mapped"] == 2
    assert report.to_dict()["protected"] == 2
    assert report.to_dict()["unmapped"] == 4
    assert (workspace / "draft_md" / "draft.md").read_bytes() == draft_before
    assert baseline_path.read_bytes() == baseline_before

    cross = next(
        proposal
        for proposal in report.proposals
        if proposal.kind is WordProposalKind.COMMENT
        and len(proposal.affected_slots) == 2
    )
    assert cross.mapping_status is WordMappingStatus.MAPPED
    assert cross.affected_slots == ["results_a", "results_b"]
    assert "multiple slot texts" in cross.mapping_reason

    topic = find_proposal(
        report,
        kind=WordProposalKind.REPLACE,
        original_text="primary test region",
    )
    assert topic.mapping_status is WordMappingStatus.PROTECTED
    assert "protected text" in topic.mapping_reason

    closing = find_proposal(
        report,
        kind=WordProposalKind.REPLACE,
        original_text="remains provisional",
    )
    assert closing.mapping_status is WordMappingStatus.PROTECTED

    b_delete = find_proposal(report, kind=WordProposalKind.DELETE)
    assert b_delete.affected_slots == ["results_b"]
    assert b_delete.mapping_status is WordMappingStatus.MAPPED

    b_insert = find_proposal(report, kind=WordProposalKind.INSERT)
    assert b_insert.mapping_status is WordMappingStatus.UNMAPPED
    assert b_insert.proposed_text == "also "

    ambiguous = find_proposal(report, original_text="southern basin remained stable")
    assert ambiguous.kind is WordProposalKind.COMMENT
    assert ambiguous.mapping_status is WordMappingStatus.UNMAPPED
    assert ambiguous.affected_slots == []
    assert ambiguous.anchor_text == "southern basin remained stable"
    assert ambiguous.proposed_text == "Ambiguous: does this apply to both basins?"


def test_approve_slot_replace_and_delete_updates_only_draft(workspace: Path) -> None:
    docx_path, baseline_path = prepare(workspace)
    report = import_word_proposals(workspace, docx_path, baseline=baseline_path)
    draft_path = workspace / "draft_md" / "draft.md"
    outline_path = workspace / "prewrite" / "outline.yaml"
    baseline_before = baseline_path.read_bytes()
    outline_before = outline_path.read_bytes()

    a_replace = find_proposal(report, kind=WordProposalKind.REPLACE, original_text="12%")
    first = approve_word_proposal(workspace, str(a_replace.proposal_id))
    assert first.draft_changed is True
    assert first.outline_changed is False
    assert first.baseline_refreshed is False
    assert "15%" in read_text(draft_path)
    assert "12%" not in read_text(draft_path).split("<!-- SLOT_START: results_a -->")[1].split(
        "<!-- SLOT_END: results_a -->"
    )[0]
    assert baseline_path.read_bytes() == baseline_before
    assert outline_path.read_bytes() == outline_before

    with pytest.raises(WordBridgeError) as already:
        approve_word_proposal(workspace, str(a_replace.proposal_id))
    assert already.value.code == "ERR_WORD_PROPOSAL_NOT_PENDING"

    again = import_word_proposals(workspace, docx_path, baseline=baseline_path)
    assert again.inserted == 0
    assert again.skipped == 8
    assert (
        get_word_proposal(workspace, str(a_replace.proposal_id)).status
        is WordProposalStatus.ACCEPTED
    )

    b_delete = find_proposal(report, kind=WordProposalKind.DELETE)
    second = approve_word_proposal(workspace, str(b_delete.proposal_id))
    assert second.draft_changed is True
    assert "in the second year" not in read_text(draft_path)
    assert baseline_path.read_bytes() == baseline_before

    b_insert = find_proposal(report, kind=WordProposalKind.INSERT)
    inserted = approve_word_proposal(workspace, str(b_insert.proposal_id))
    assert inserted.draft_changed is True
    assert "also remained stable." in read_text(draft_path)
    assert baseline_path.read_bytes() == baseline_before

    rejected = reject_word_proposal(
        workspace,
        str(find_proposal(report, original_text="southern basin remained stable").proposal_id),
    )
    assert rejected.status is WordProposalStatus.REJECTED
    assert baseline_path.read_bytes() == baseline_before


def test_approve_comment_replacement_requires_human_text(workspace: Path) -> None:
    docx_path, baseline_path = prepare(workspace)
    report = import_word_proposals(workspace, docx_path, baseline=baseline_path)
    draft_path = workspace / "draft_md" / "draft.md"
    baseline_before = baseline_path.read_bytes()
    b_comment = find_proposal(report, original_text="stable")

    with pytest.raises(WordBridgeError) as missing:
        approve_word_proposal(workspace, str(b_comment.proposal_id))
    assert missing.value.code == "ERR_WORD_COMMENT_REPLACEMENT_REQUIRED"

    accepted = approve_word_proposal(
        workspace,
        str(b_comment.proposal_id),
        replacement="unchanged",
    )
    assert accepted.draft_changed is True
    text = read_text(draft_path)
    assert "southern basin remained unchanged in the second year." in text
    assert baseline_path.read_bytes() == baseline_before

    acknowledged = approve_word_proposal(
        workspace,
        str(find_proposal(report, original_text="southern basin remained stable").proposal_id),
        acknowledge=True,
    )
    assert acknowledged.draft_changed is False
    assert acknowledged.proposal.status is WordProposalStatus.ACCEPTED


def test_protected_edit_requires_explicit_baseline_refresh(workspace: Path) -> None:
    docx_path, baseline_path = prepare(workspace)
    report = import_word_proposals(workspace, docx_path, baseline=baseline_path)
    draft_path = workspace / "draft_md" / "draft.md"
    outline_path = workspace / "prewrite" / "outline.yaml"
    topic = find_proposal(
        report,
        kind=WordProposalKind.REPLACE,
        original_text="primary test region",
    )
    draft_before = draft_path.read_bytes()
    outline_before = outline_path.read_bytes()
    baseline_before = baseline_path.read_bytes()
    before = json.loads(baseline_before)

    with pytest.raises(WordBridgeError) as required:
        approve_word_proposal(workspace, str(topic.proposal_id))
    assert required.value.code == "ERR_WORD_BASELINE_REFRESH_REQUIRED"
    assert draft_path.read_bytes() == draft_before
    assert outline_path.read_bytes() == outline_before
    assert baseline_path.read_bytes() == baseline_before

    result = approve_word_proposal(
        workspace,
        str(topic.proposal_id),
        refresh_baseline=True,
    )
    assert result.draft_changed is True
    assert result.outline_changed is True
    assert result.baseline_refreshed is True
    assert "primary validation region" in read_text(draft_path)
    outline_text = read_text(outline_path)
    assert "topic_sentence: The northern basin was the primary validation region." in outline_text
    assert "topic_sentence: The northern basin was the primary test region." not in outline_text

    refreshed = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert refreshed["protected_text_sha256"] != before["protected_text_sha256"]
    assert refreshed["source_sha256"] != before["source_sha256"]
    assert refreshed["docx_sha256"] == before["docx_sha256"]
    assert refreshed["refreshed_at"]
    assert refreshed["refresh_reason"].startswith("approved proposal")
    WordExportBaseline.model_validate_json(
        baseline_path.read_text(encoding="utf-8")
    )

    closing = find_proposal(
        report,
        kind=WordProposalKind.REPLACE,
        original_text="remains provisional",
    )
    closing_result = approve_word_proposal(
        workspace,
        str(closing.proposal_id),
        refresh_baseline=True,
    )
    assert closing_result.outline_changed is True
    assert (
        "closing_bridge: The second-year result remains preliminary."
        in read_text(outline_path)
    )


def test_unmapped_comment_is_rejected_or_acknowledged_without_edit(workspace: Path) -> None:
    docx_path, baseline_path = prepare(workspace, "reviewed_no_bookmarks.docx")
    report = import_word_proposals(workspace, docx_path, baseline=baseline_path)
    draft_path = workspace / "draft_md" / "draft.md"
    draft_before = draft_path.read_bytes()
    baseline_before = baseline_path.read_bytes()
    ambiguous = find_proposal(report, original_text="southern basin remained stable")
    assert ambiguous.mapping_status is WordMappingStatus.UNMAPPED

    with pytest.raises(WordBridgeError) as unmapped:
        approve_word_proposal(workspace, str(ambiguous.proposal_id))
    assert unmapped.value.code == "ERR_WORD_PROPOSAL_UNMAPPED"
    assert draft_path.read_bytes() == draft_before
    assert baseline_path.read_bytes() == baseline_before

    acknowledged = approve_word_proposal(
        workspace,
        str(ambiguous.proposal_id),
        acknowledge=True,
    )
    assert acknowledged.proposal.status is WordProposalStatus.ACCEPTED
    assert draft_path.read_bytes() == draft_before

    another = find_proposal(
        report,
        kind=WordProposalKind.REPLACE,
        original_text="12%",
    )
    rejected = reject_word_proposal(workspace, str(another.proposal_id))
    assert rejected.status is WordProposalStatus.REJECTED
    assert draft_path.read_bytes() == draft_before
    assert baseline_path.read_bytes() == baseline_before


def test_real_word_fixture_contains_word_saved_comments_and_revisions() -> None:
    baseline = json.loads((FIXTURE / "baseline.json").read_text(encoding="utf-8"))
    exported = FIXTURE / "exported.docx"
    assert baseline["docx_sha256"] == hashlib.sha256(exported.read_bytes()).hexdigest()
    with zipfile.ZipFile(FIXTURE / "reviewed.docx") as archive:
        names = set(archive.namelist())
        assert "word/comments.xml" in names
        assert "word/document.xml" in names
        app_xml = archive.read("docProps/app.xml")
        document_xml = archive.read("word/document.xml")
    app_root = etree.fromstring(app_xml)
    application = next(
        (
            element.text
            for element in app_root.iter()
            if element.tag.rsplit("}", 1)[-1] == "Application"
        ),
        "",
    )
    assert application and "Word" in application
    root = etree.fromstring(document_xml)
    assert list(root.iter(W + "ins"))
    assert list(root.iter(W + "del"))
    assert list(root.iter(W + "commentRangeStart"))
    with zipfile.ZipFile(FIXTURE / "reviewed_no_bookmarks.docx") as archive:
        no_bookmarks = etree.fromstring(archive.read("word/document.xml"))
    names = [
        element.get(W + "name")
        for element in no_bookmarks.iter(W + "bookmarkStart")
    ]
    assert not any(name and name.startswith("pf_slot_") for name in names)

def test_approval_cannot_refresh_unrelated_protected_edits(workspace: Path) -> None:
    docx_path, baseline = prepare(workspace)
    report = import_word_proposals(workspace, docx_path, baseline=baseline)
    proposal = find_proposal(report, original_text="primary test region")
    draft = workspace / "draft_md" / "draft.md"
    outline = workspace / "prewrite" / "outline.yaml"
    draft.write_text(read_text(draft).replace("# Results", "# Other results"), encoding="utf-8")
    paths = (draft, outline, baseline)
    before = [path.read_bytes() for path in paths]

    with pytest.raises(WordBridgeError) as error:
        approve_word_proposal(workspace, str(proposal.proposal_id), refresh_baseline=True)
    assert error.value.code == "ERR_WORD_BASELINE_STALE"
    assert [path.read_bytes() for path in paths] == before
    current = get_word_proposal(workspace, str(proposal.proposal_id))
    assert current.status is WordProposalStatus.PENDING


def test_approval_restores_all_files_when_status_write_fails(
    workspace: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    docx_path, baseline = prepare(workspace)
    report = import_word_proposals(workspace, docx_path, baseline=baseline)
    proposal = find_proposal(report, original_text="primary test region")
    paths = (workspace / "draft_md" / "draft.md", workspace / "prewrite" / "outline.yaml", baseline)
    before = [path.read_bytes() for path in paths]
    decide = word_review._decide_record

    def fail_decision(connection, record, status):
        decide(connection, record, status)
        raise sqlite3.OperationalError("simulated approval write failure")

    monkeypatch.setattr(word_review, "_decide_record", fail_decision)
    with pytest.raises(sqlite3.OperationalError, match="approval write failure"):
        approve_word_proposal(workspace, str(proposal.proposal_id), refresh_baseline=True)
    assert [path.read_bytes() for path in paths] == before
    current = get_word_proposal(workspace, str(proposal.proposal_id))
    assert current.status is WordProposalStatus.PENDING
