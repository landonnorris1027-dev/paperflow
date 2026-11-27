from __future__ import annotations

import hashlib
import json
import shutil
from contextlib import closing
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from paperflow.core.db import connect_database, init_workspace
from paperflow.engines.audit import finalize_slot_audit
from paperflow.engines.bibtex import BibtexSyncError, sync_bibtex
from paperflow.engines.outline import OutlineError, extract_citations, load_outline, read_slot_body
from paperflow.engines.refs import import_library
from paperflow.engines.verifier import emit_evidence_card
from paperflow.mcp_server.server import ServerBinding

VERIFIER_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "verifier"
B4_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "b4"
HASH = "a" * 64


def prepare(workspace: Path) -> str:
    init_workspace(workspace)
    shutil.copytree(VERIFIER_FIXTURE, workspace / "refs", dirs_exist_ok=True)
    shutil.copytree(B4_FIXTURE, workspace, dirs_exist_ok=True)
    import_library(workspace)
    return json.loads(
        (workspace / "refs" / "library.json").read_text(encoding="utf-8")
    )["items"][0]["citationKey"]


def literature_card(cite_key: str, content_hash: str) -> dict[str, Any]:
    return {
        "slot_id": "discussion_1",
        "content_hash": content_hash,
        "basis_type": "literature",
        "status": "green",
        "error_category": "none",
        "claim_text": "The measured increase was positive in the primary window.",
        "claim_judgment": {
            "supports_claim": True,
            "reasoning": "The matched excerpt reports the value.",
        },
        "literature_input": {
            "cite_key": cite_key,
            "page_num": 1,
            "verbatim_quote": "The measured increase was 1.2% in the primary window.",
        },
    }


def synthesis_card(content_hash: str) -> dict[str, Any]:
    return {
        "slot_id": "discussion_1",
        "content_hash": content_hash,
        "basis_type": "synthesis",
        "status": "orange",
        "error_category": "synthesis_risk",
        "claim_text": "The regional result generalises to all basins.",
        "claim_judgment": {
            "supports_claim": False,
            "reasoning": "Only one basin was sampled.",
        },
        "synthesis_input": {
            "risk_type": "omitted_limitation",
            "target_reasoning_step": "Generalising one basin to all basins.",
            "reviewer_question": "Which other basins were sampled in this study?",
            "suggested_fix": "Restrict the claim to the sampled basin.",
        },
    }


def test_server_binding_infers_single_slot(workspace: Path) -> None:
    prepare(workspace)
    binding = ServerBinding(workspace, None)
    assert binding.slot_id == "discussion_1"


def test_outline_whitelist_body_hash_and_citations(workspace: Path) -> None:
    key = prepare(workspace)
    outline = load_outline(workspace)
    slot = outline.slots["discussion_1"]
    assert slot.allowed_refs == (key,)
    body = read_slot_body(workspace, "discussion_1", outline=outline)
    assert "1.2%" in body.body
    assert extract_citations(body.body) == [key]
    assert body.content_hash == hashlib.sha256(
        body.body.encode("utf-8")
    ).hexdigest()


def test_extract_citations_excludes_code_and_comments() -> None:
    text = """
    [@first; @second] is a combined citation.
    A bare @third is also Pandoc.
    \\citep{fourth, fifth}
    `inline @ignored` and
    ```
    [@code_ignored]
    ```
    <!-- [@html_ignored] -->
    % \\cite{comment_ignored}
    """
    assert extract_citations(text) == ["fifth", "first", "fourth", "second", "third"]


def test_finalize_requires_orange_then_passes(workspace: Path) -> None:
    key = prepare(workspace)
    body = read_slot_body(workspace, "discussion_1")
    green = emit_evidence_card(
        workspace,
        literature_card(key, body.content_hash),
        allowed_refs=[key],
    )
    assert green.ok is True

    first = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert first.ok is False
    assert first.error_code == "ERR_MISSING_ORANGE_CARD"
    assert first.audit_status == "failed"
    assert first.summary == {"green": 1, "yellow": 0, "red": 0, "orange": 0}
    assert first.missing_citations == []
    assert first.unauthorized_citations == []

    orange = emit_evidence_card(workspace, synthesis_card(body.content_hash))
    assert orange.ok is True
    assert orange.audit_id == green.audit_id

    second = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert second.ok is True
    assert second.audit_status == "passed"
    assert second.audit_id == green.audit_id
    assert second.summary == {"green": 1, "yellow": 0, "red": 0, "orange": 1}
    assert second.missing_citations == []
    assert second.unauthorized_citations == []
    assert second.failure_reasons == []

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        audit = connection.execute(
            "SELECT status, total_cards, green_count, orange_count "
            "FROM slot_audits WHERE audit_id = ?",
            (str(second.audit_id),),
        ).fetchone()
    assert audit is not None
    assert audit["status"] == "passed"
    assert int(audit["total_cards"]) == 2
    assert int(audit["green_count"]) == 1
    assert int(audit["orange_count"]) == 1


def test_finalize_reports_missing_citation_and_stale_hash(workspace: Path) -> None:
    key = prepare(workspace)
    body = read_slot_body(workspace, "discussion_1")

    missing = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert missing.ok is False
    assert missing.missing_citations == [key]
    assert "ERR_MISSING_CITATION" in " ".join(missing.failure_reasons)
    assert missing.error_code == "ERR_MISSING_CITATION"

    stale = finalize_slot_audit(workspace, "discussion_1", HASH)
    assert stale.ok is False
    assert stale.error_code == "ERR_STALE_CONTENT"
    assert stale.audit_id is None


def test_finalize_rejects_unauthorized_body_and_revoked_whitelist(workspace: Path) -> None:
    key = prepare(workspace)
    body = read_slot_body(workspace, "discussion_1")
    assert emit_evidence_card(
        workspace, literature_card(key, body.content_hash), allowed_refs=[key]
    ).ok is True
    assert emit_evidence_card(workspace, synthesis_card(body.content_hash)).ok is True
    assert finalize_slot_audit(workspace, "discussion_1", body.content_hash).ok is True

    draft = workspace / "draft_md" / "draft.md"
    original = draft.read_text(encoding="utf-8")
    draft.write_text(
        original.replace(
            f"[@{key}]",
            f"[@{key}; @decoy_key]",
        ),
        encoding="utf-8",
        newline="\n",
    )
    changed = read_slot_body(workspace, "discussion_1")
    assert changed.content_hash != body.content_hash

    old = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert old.ok is False and old.error_code == "ERR_STALE_CONTENT"

    unauthorized = finalize_slot_audit(workspace, "discussion_1", changed.content_hash)
    assert unauthorized.ok is False
    assert unauthorized.error_code == "ERR_REF_NOT_WHITELISTED"
    assert "decoy_key" in unauthorized.unauthorized_citations
    assert "decoy_key" in unauthorized.missing_citations

    # Restore the body, then revoke the whitelist for the existing signed card.
    draft.write_text(original, encoding="utf-8", newline="\n")
    outline_path = workspace / "prewrite" / "outline.yaml"
    outline_text = outline_path.read_text(encoding="utf-8")
    outline_path.write_text(
        outline_text.replace(f"- {key}", "- decoy_key"),
        encoding="utf-8",
        newline="\n",
    )
    revoked = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert revoked.ok is False
    assert revoked.error_code == "ERR_REF_NOT_WHITELISTED"
    assert revoked.unauthorized_citations == [key]


def test_finalize_requires_current_pdf_fingerprint(workspace: Path) -> None:
    key = prepare(workspace)
    body = read_slot_body(workspace, "discussion_1")
    emit_evidence_card(workspace, literature_card(key, body.content_hash), allowed_refs=[key])
    emit_evidence_card(workspace, synthesis_card(body.content_hash))
    assert finalize_slot_audit(workspace, "discussion_1", body.content_hash).ok is True

    source_pdf = workspace / "refs" / "attachments" / "trap.pdf"
    document = pymupdf.open(str(source_pdf))
    try:
        document.new_page(width=612, height=792).insert_text(
            (72, 100), "A new page changes the PDF fingerprint.", fontsize=13
        )
        changed = source_pdf.with_name("changed.pdf")
        document.save(str(changed), garbage=4, deflate=True)
    finally:
        document.close()
    changed.replace(source_pdf)
    before_reimport = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert before_reimport.error_code == "ERR_MISSING_CITATION"
    import_library(workspace)

    result = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert result.ok is False
    assert result.error_code == "ERR_MISSING_CITATION"
    assert key in result.missing_citations


def test_finalize_is_idempotent_for_same_version(workspace: Path) -> None:
    key = prepare(workspace)
    body = read_slot_body(workspace, "discussion_1")
    emit_evidence_card(workspace, literature_card(key, body.content_hash), allowed_refs=[key])
    emit_evidence_card(workspace, synthesis_card(body.content_hash))
    first = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    second = finalize_slot_audit(workspace, "discussion_1", body.content_hash)
    assert first.ok is True and second.ok is True
    assert first.audit_id == second.audit_id
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        count = connection.execute(
            "SELECT count(*) FROM slot_audits WHERE slot_id = 'discussion_1' AND content_hash = ?",
            (body.content_hash,),
        ).fetchone()
    assert count is not None and int(count[0]) == 1


def test_sync_bibtex_is_idempotent_and_preserves_target(workspace: Path) -> None:
    key = prepare(workspace)
    target = workspace / "draft_md" / "references.bib"
    target.write_text("@misc{manual_entry,\n  title = {Manual}\n}\n", encoding="utf-8")
    source = workspace / "refs" / "references.bib"
    source_before = source.read_bytes()

    first = sync_bibtex(workspace, [key], target)
    assert first.added_keys == [key]
    assert first.skipped_existing_keys == []
    assert target.read_text(encoding="utf-8").startswith("@misc{manual_entry")
    assert key in target.read_text(encoding="utf-8")

    second = sync_bibtex(workspace, [key], target)
    assert second.added_keys == []
    assert second.skipped_existing_keys == [key]
    assert source.read_bytes() == source_before

    with pytest.raises(BibtexSyncError) as source_error:
        sync_bibtex(workspace, [key], workspace / "refs" / "references.bib")
    assert source_error.value.code == "ERR_TARGET_BIB_READONLY"

    with pytest.raises(BibtexSyncError) as whitelist_error:
        sync_bibtex(workspace, ["decoy_key"], target, allowed_refs=[key])
    assert whitelist_error.value.code == "ERR_REF_NOT_WHITELISTED"


def test_sync_bibtex_rejects_unknown_keys_without_touching_target(workspace: Path) -> None:
    prepare(workspace)
    target = workspace / "draft_md" / "references.bib"
    target.write_text("@misc{manual,\n  title={Keep}\n}\n", encoding="utf-8")
    before = target.read_bytes()
    with pytest.raises(BibtexSyncError) as error:
        sync_bibtex(workspace, ["missing_key"], target)
    assert error.value.code == "ERR_REF_NOT_FOUND"
    assert target.read_bytes() == before



def test_default_outline_path_and_exact_body_digest(workspace: Path) -> None:
    key = prepare(workspace)
    outline_path = workspace / "prewrite" / "outline.yaml"
    outline_path.write_text(
        f"slots:\n  discussion_1:\n    allowed_refs: [{key}]\n", encoding="utf-8",
    )
    draft = workspace / "draft_md" / "draft.md"
    expected = "Leading spaces survive.  \n\nNext line.  \n"
    draft.write_bytes(
        ("<!-- SLOT_START: discussion_1 -->\n" + expected + "<!-- SLOT_END: discussion_1 -->\n")
        .replace("\n", "\r\n").encode("utf-8")
    )
    body = read_slot_body(workspace, "discussion_1")
    assert body.body == expected
    assert body.content_hash == hashlib.sha256(expected.encode("utf-8")).hexdigest()

    outline_path.write_text(
        f"slots:\n  discussion_1:\n    allowed_refs: {key}\n", encoding="utf-8",
    )
    with pytest.raises(OutlineError, match="allowed_refs"):
        load_outline(workspace)


def test_citation_boundary_and_tex_comments() -> None:
    prose = r"See @paper. Also [@second; -@{third/key}] and \citep [p. 3] {fourth}."
    assert extract_citations(prose) == ["fourth", "paper", "second", "third/key"]
    tex = r"Rate 2\%. \cite {genuine} % \cite{comment} @not_cited"
    assert extract_citations(tex, latex=True) == ["genuine"]


def test_sync_bibtex_preserves_crlf_and_protects_custom_source(workspace: Path) -> None:
    key = prepare(workspace)
    custom = workspace / "prewrite" / "library-input.bib"
    shutil.copyfile(workspace / "refs" / "references.bib", custom)
    import_library(workspace, bib_path=custom)
    source = custom.read_bytes()
    with pytest.raises(BibtexSyncError, match="read-only") as rejected:
        sync_bibtex(workspace, [key], custom)
    assert rejected.value.code == "ERR_TARGET_BIB_READONLY"
    assert custom.read_bytes() == source

    target = workspace / "draft_md" / "references.bib"
    prefix = f"% @misc{{{key}, title={{Commented-out key}}}}\r\n@misc{{manual,title={{Keep}}}}\r\n"
    target.write_bytes(prefix.encode("utf-8"))
    assert sync_bibtex(workspace, [key], target).added_keys == [key]
    assert target.read_bytes().startswith(prefix.encode("utf-8"))
    assert sync_bibtex(workspace, [key], target).skipped_existing_keys == [key]
