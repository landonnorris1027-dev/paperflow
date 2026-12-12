from __future__ import annotations

import json
import shutil
from contextlib import closing
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from paperflow.core.db import connect_database, init_workspace
from paperflow.core.models import SynthesisEvidenceCardInput
from paperflow.engines.refs import import_library
from paperflow.engines.verifier import emit_evidence_card, normalize_with_offsets

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "verifier"
CITE_KEY = "trap2024"
HASH = "a" * 64


def prepare(workspace: Path) -> None:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    import_library(workspace)


def literature_card(
    quote: str,
    *,
    page: int = 1,
    slot: str = "slot_literature",
    content_hash: str = HASH,
) -> dict[str, Any]:
    return {
        "slot_id": slot,
        "content_hash": content_hash,
        "basis_type": "literature",
        "status": "green",
        "error_category": "none",
        "claim_text": "The measured increase was positive in the primary window.",
        "claim_judgment": {
            "supports_claim": True,
            "reasoning": "The quoted result directly reports the measured increase.",
        },
        "literature_input": {
            "cite_key": CITE_KEY,
            "page_num": page,
            "verbatim_quote": quote,
        },
    }


def synthesis_card(
    question: str = "Which basins outside the sampled region were evaluated?",
    *,
    status: str = "orange",
    error_category: str = "synthesis_risk",
    slot: str = "slot_synthesis",
    content_hash: str = HASH,
) -> dict[str, Any]:
    return {
        "slot_id": slot,
        "content_hash": content_hash,
        "basis_type": "synthesis",
        "status": status,
        "error_category": error_category,
        "claim_text": "The regional result generalises to all basins.",
        "claim_judgment": {
            "supports_claim": False,
            "reasoning": "The study only covered a subset of basins.",
        },
        "synthesis_input": {
            "risk_type": "omitted_limitation",
            "target_reasoning_step": "Generalising the regional result to all basins.",
            "reviewer_question": question,
            "suggested_fix": "Restrict the claim to the sampled basins.",
        },
    }


def test_literature_card_persists_quote_and_judgment_separately(workspace: Path) -> None:
    prepare(workspace)
    result = emit_evidence_card(
        workspace,
        literature_card("The measured increase was 1.2% in the primary window."),
        allowed_refs=[CITE_KEY],
    )

    assert result.ok is True
    assert result.quote_match is not None
    assert result.quote_match.match_score == 100.0
    assert result.quote_match.numeric_tokens_verified == ["1.2"]
    assert result.quote_match.physical_page == 1
    assert result.quote_match.soft_warnings == []
    assert "1.2%" in result.quote_match.matched_pdf_excerpt

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        raw_row = connection.execute(
            "SELECT raw_text FROM ref_pages WHERE cite_key = ? AND page_num = 1",
            (CITE_KEY,),
        ).fetchone()
        card = connection.execute(
            "SELECT quote_match_json, claim_judgment_json, status, basis_type "
            "FROM evidence_cards WHERE card_id = ?",
            (str(result.card_id),),
        ).fetchone()
        audit = connection.execute(
            "SELECT * FROM slot_audits WHERE audit_id = ?",
            (str(result.audit_id),),
        ).fetchone()

    assert raw_row is not None and card is not None and audit is not None
    quote_match = json.loads(card["quote_match_json"])
    claim_judgment = json.loads(card["claim_judgment_json"])
    raw_text = str(raw_row[0])
    assert quote_match["matched_pdf_excerpt"] == raw_text[
        quote_match["raw_start"] : quote_match["raw_end"]
    ]
    assert quote_match["matched_pdf_excerpt"] == result.quote_match.matched_pdf_excerpt
    assert "supports_claim" not in quote_match
    assert claim_judgment["supports_claim"] is True
    assert claim_judgment["reasoning"]
    assert card["status"] == "green"
    assert card["basis_type"] == "literature"
    assert audit["status"] == "in_progress"
    assert audit["total_cards"] == 1
    assert audit["green_count"] == 1
    assert audit["orange_count"] == 0


def test_numeric_tamper_rejected_with_12_percent_elsewhere_on_page(workspace: Path) -> None:
    prepare(workspace)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        raw = connection.execute(
            "SELECT raw_text FROM ref_pages WHERE cite_key = ? AND page_num = 1",
            (CITE_KEY,),
        ).fetchone()
    assert raw is not None
    assert "1.2%" in str(raw[0])
    assert "12%" in str(raw[0])

    result = emit_evidence_card(
        workspace,
        literature_card(
            "The measured increase was 12% in the primary window.",
            slot="slot_trap",
            content_hash="b" * 64,
        ),
        allowed_refs=[CITE_KEY],
    )

    assert result.ok is False
    assert result.error_code == "ERR_NUMERIC_MISMATCH"
    assert result.quote_match is None
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        cards = connection.execute(
            "SELECT count(*) FROM evidence_cards WHERE slot_id = 'slot_trap'"
        ).fetchone()
        audits = connection.execute(
            "SELECT count(*) FROM slot_audits WHERE slot_id = 'slot_trap'"
        ).fetchone()
    assert cards is not None and int(cards[0]) == 0
    assert audits is not None and int(audits[0]) == 0


def test_wrong_page_whitelist_and_unknown_quote_are_rejected(workspace: Path) -> None:
    prepare(workspace)

    page = emit_evidence_card(
        workspace,
        literature_card(
            "The measured increase was 1.2% in the primary window.",
            page=3,
            slot="slot_page",
        ),
        allowed_refs=[CITE_KEY],
    )
    assert page.ok is False and page.error_code == "ERR_PAGE_NOT_FOUND"

    whitelist = emit_evidence_card(
        workspace,
        literature_card(
            "The measured increase was 1.2% in the primary window.",
            slot="slot_whitelist",
        ),
        allowed_refs=["some_other_ref"],
    )
    assert whitelist.ok is False and whitelist.error_code == "ERR_REF_NOT_WHITELISTED"

    empty_whitelist = emit_evidence_card(
        workspace,
        literature_card(
            "The measured increase was 1.2% in the primary window.",
            slot="slot_empty_whitelist",
        ),
        allowed_refs=[],
    )
    assert empty_whitelist.ok is False
    assert empty_whitelist.error_code == "ERR_REF_NOT_WHITELISTED"

    not_found = emit_evidence_card(
        workspace,
        literature_card(
            "The measured increase was 1.2% in the primary window.",
            slot="slot_quote",
        ),
        allowed_refs=[CITE_KEY],
    )
    assert not_found.ok is True  # control: the same authorized quote is valid

    unrelated = emit_evidence_card(
        workspace,
        literature_card(
            "A completely unrelated sentence about a different experiment.",
            slot="slot_unrelated",
        ),
        allowed_refs=[CITE_KEY],
    )
    assert unrelated.ok is False and unrelated.error_code == "ERR_QUOTE_NOT_FOUND"


def test_crossline_and_unicode_offsets_use_raw_pdf_text(workspace: Path) -> None:
    prepare(workspace)
    crossline = emit_evidence_card(
        workspace,
        literature_card("The interannual comparison was consistent.", slot="slot_crossline"),
        allowed_refs=[CITE_KEY],
    )
    assert crossline.ok is True and crossline.quote_match is not None
    assert "inter-\nannual" in crossline.quote_match.matched_pdf_excerpt
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        raw = connection.execute(
            "SELECT raw_text FROM ref_pages WHERE cite_key = ? AND page_num = 1",
            (CITE_KEY,),
        ).fetchone()
    assert raw is not None
    raw_text = str(raw[0])
    assert crossline.quote_match.matched_pdf_excerpt == raw_text[
        crossline.quote_match.raw_start : crossline.quote_match.raw_end
    ]

    minus = emit_evidence_card(
        workspace,
        literature_card(
            "The temperature anomaly was -0.5% in the final check.",
            slot="slot_minus",
        ),
        allowed_refs=[CITE_KEY],
    )
    assert minus.ok is True and minus.quote_match is not None
    assert "\u2212" in minus.quote_match.matched_pdf_excerpt
    assert minus.quote_match.numeric_tokens_verified == ["-0.5"]
    assert minus.quote_match.matched_pdf_excerpt == raw_text[
        minus.quote_match.raw_start : minus.quote_match.raw_end
    ]


def test_unit_and_negation_differences_are_soft_warnings(workspace: Path) -> None:
    prepare(workspace)
    negation = emit_evidence_card(
        workspace,
        literature_card(
            "The treatment reduced the variance in the control group.",
            page=2,
            slot="slot_negation",
        ),
        allowed_refs=[CITE_KEY],
    )
    assert negation.ok is True and negation.quote_match is not None
    assert negation.quote_match.match_score >= 85.0
    assert any("negation" in warning for warning in negation.quote_match.soft_warnings)

    unit = emit_evidence_card(
        workspace,
        literature_card(
            "The sample mass was 12 g for the first batch.",
            page=2,
            slot="slot_unit",
        ),
        allowed_refs=[CITE_KEY],
    )
    assert unit.ok is True and unit.quote_match is not None
    assert unit.quote_match.numeric_tokens_verified == ["12"]
    assert "12 mg" in unit.quote_match.matched_pdf_excerpt
    assert any("unit drift" in warning for warning in unit.quote_match.soft_warnings)


def test_synthesis_card_and_shallow_rejection(workspace: Path) -> None:
    prepare(workspace)
    valid = emit_evidence_card(workspace, synthesis_card())
    assert valid.ok is True
    assert valid.status == "orange"
    assert valid.quote_match is None
    assert valid.synthesis_target is not None

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        row = connection.execute(
            "SELECT basis_type, status, quote_match_json, synthesis_target_json "
            "FROM evidence_cards WHERE card_id = ?",
            (str(valid.card_id),),
        ).fetchone()
        audit = connection.execute(
            "SELECT total_cards, orange_count FROM slot_audits WHERE audit_id = ?",
            (str(valid.audit_id),),
        ).fetchone()
    assert row is not None
    assert row["basis_type"] == "synthesis"
    assert row["status"] == "orange"
    assert row["quote_match_json"] is None
    assert json.loads(row["synthesis_target_json"])["reviewer_question"].startswith("Which")
    assert audit is not None and int(audit["total_cards"]) == 1
    assert int(audit["orange_count"]) == 1

    shallow = emit_evidence_card(
        workspace,
        synthesis_card("Why?", slot="slot_shallow"),
    )
    assert shallow.ok is False
    assert shallow.error_code == "ERR_SHALLOW_ORANGE_CARD"
    assert shallow.synthesis_target is None

    invalid_status = emit_evidence_card(
        workspace,
        synthesis_card(status="green", slot="slot_bad_synthesis"),
    )
    assert invalid_status.ok is False
    assert invalid_status.error_code == "ERR_INVALID_CARD"

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        cards = connection.execute(
            "SELECT count(*) FROM evidence_cards "
            "WHERE slot_id IN ('slot_shallow', 'slot_bad_synthesis')"
        ).fetchone()
    assert cards is not None and int(cards[0]) == 0


def test_same_slot_hash_shares_audit_and_updates_counts(workspace: Path) -> None:
    prepare(workspace)
    literal = emit_evidence_card(
        workspace,
        literature_card(
            "The measured increase was 1.2% in the primary window.",
            slot="same_slot",
        ),
        allowed_refs=[CITE_KEY],
    )
    orange = emit_evidence_card(
        workspace,
        synthesis_card(slot="same_slot"),
    )
    assert literal.ok is True and orange.ok is True
    assert literal.audit_id == orange.audit_id

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        audit = connection.execute(
            "SELECT total_cards, green_count, orange_count FROM slot_audits WHERE audit_id = ?",
            (str(literal.audit_id),),
        ).fetchone()
    assert audit is not None
    assert int(audit["total_cards"]) == 2
    assert int(audit["green_count"]) == 1
    assert int(audit["orange_count"]) == 1


def test_artifact_card_requires_a_locked_manifest(workspace: Path) -> None:
    prepare(workspace)
    card = {
        "slot_id": "slot_artifact",
        "content_hash": "c" * 64,
        "basis_type": "artifact",
        "status": "green",
        "error_category": "none",
        "claim_text": "The metric was 0.68.",
        "claim_judgment": {"supports_claim": True, "reasoning": "Matches the manifest."},
        "artifact_input": {
            "asset_id": "tbl",
            "metric_key": "r2",
            "claimed_value": 0.68,
            "claimed_unit": "dimensionless",
            "claimed_stat_method": "OLS",
        },
    }
    result = emit_evidence_card(workspace, card)
    assert result.ok is False
    assert result.error_code == "ERR_MANIFEST_NOT_LOCKED"


def test_normalize_with_offsets_matches_b1_and_maps_raw_excerpts(workspace: Path) -> None:
    prepare(workspace)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        row = connection.execute(
            "SELECT raw_text, normalized_text FROM ref_pages "
            "WHERE cite_key = ? AND page_num = 1",
            (CITE_KEY,),
        ).fetchone()
    assert row is not None
    raw = str(row["raw_text"])
    normalized, starts, ends = normalize_with_offsets(raw)
    assert normalized == str(row["normalized_text"])
    assert len(normalized) == len(starts) == len(ends)
    assert all(0 <= start <= end <= len(raw) for start, end in zip(starts, ends, strict=True))
    index = normalized.index("interannual")
    assert raw[starts[index] : ends[index + len("interannual") - 1]] == "inter-\nannual"
    percent_index = normalized.index("1.2%")
    assert raw[starts[percent_index] : ends[percent_index + 3]] == "1.2%"


def test_cli_card_command(workspace: Path, tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from paperflow.cli import app

    prepare(workspace)
    runner = CliRunner()
    card_file = tmp_path / "card.json"
    card_file.write_text(
        json.dumps(literature_card("The measured increase was 1.2% in the primary window.")),
        encoding="utf-8",
    )
    result = runner.invoke(
        app,
        [
            "refs",
            "card",
            "--card-file",
            str(card_file),
            "--workspace",
            str(workspace),
            "--allowed-ref",
            CITE_KEY,
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["quote_match"]["numeric_tokens_verified"] == ["1.2"]

    bad_file = tmp_path / "bad_card.json"
    bad_file.write_text(
        json.dumps(
            literature_card(
                "The measured increase was 12% in the primary window.",
                slot="slot_cli_bad",
                content_hash="d" * 64,
            )
        ),
        encoding="utf-8",
    )
    bad = runner.invoke(
        app,
        [
            "refs",
            "card",
            "--card-file",
            str(bad_file),
            "--workspace",
            str(workspace),
            "--allowed-ref",
            CITE_KEY,
        ],
    )
    assert bad.exit_code == 1
    bad_payload = json.loads(bad.output)
    assert bad_payload["ok"] is False
    assert bad_payload["error_code"] == "ERR_NUMERIC_MISMATCH"



def test_compact_numbers_are_verified_from_real_pdf(workspace: Path) -> None:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    excerpts = [
        ("Primary increase was 1.2mg over the threshold.",
         "Primary increase was 12mg over the threshold."),
        ("The reported final value after the experiment was 1.2.",
         "The reported final value after the experiment was 12."),
        ("整体监测期间观察到增幅1.2个百分点\uff0c此后指标保持一致。",
         "整体监测期间观察到增幅12个百分点\uff0c此后指标保持一致。"),
        ("The concentration was 1e-3 in the primary window.",
         "The concentration was 2e-3 in the primary window."),
        ("A rate was 312% at the high point.", "12% at the high point."),
        ("The count was 1,200 in the surveyed area.", "The count was 1200 in the surveyed area."),
    ]
    pdf = workspace / "refs" / "attachments" / "trap.pdf"
    with pymupdf.open() as document:
        for index, (source, _) in enumerate(excerpts):
            page = document.new_page()
            font = "china-s" if index == 2 else "helv"
            page.insert_text((50, 70), source, fontname=font)
        document.save(pdf)
    import_library(workspace)

    for page_num, (_, candidate) in enumerate(excerpts, 1):
        result = emit_evidence_card(workspace, literature_card(candidate, page=page_num))
        if page_num == len(excerpts):
            assert result.ok and result.quote_match is not None
            assert result.quote_match.numeric_tokens_verified == ["1200"]
        else:
            assert not result.ok and result.error_code == "ERR_NUMERIC_MISMATCH", result

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        assert connection.execute("SELECT count(*) FROM evidence_cards").fetchone()[0] == 1


def test_missing_source_pdf_blocks_new_card(workspace: Path) -> None:
    prepare(workspace)
    quote = "The measured increase was 1.2% in the primary window."
    assert emit_evidence_card(workspace, literature_card(quote)).ok
    (workspace / "refs" / "attachments" / "trap.pdf").unlink()

    rejected = emit_evidence_card(workspace, literature_card(quote, content_hash="b" * 64))
    assert not rejected.ok and rejected.error_code == "ERR_PDF_CHANGED"
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        assert connection.execute("SELECT count(*) FROM evidence_cards").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM slot_audits").fetchone()[0] == 1


def test_validated_synthesis_object_obeys_same_rules_as_json(workspace: Path) -> None:
    prepare(workspace)
    card = SynthesisEvidenceCardInput.model_validate(synthesis_card())
    card.synthesis_input.reviewer_question = "    Why?            "
    rejected = emit_evidence_card(workspace, card)
    assert not rejected.ok and rejected.error_code == "ERR_SHALLOW_ORANGE_CARD"

    blank_step = synthesis_card()
    blank_step["synthesis_input"]["target_reasoning_step"] = "   "
    rejected = emit_evidence_card(workspace, blank_step)
    assert not rejected.ok and rejected.error_code == "ERR_INVALID_CARD"


def test_emit_evidence_card_does_not_hold_write_lock_during_pdf_verification(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    prepare(workspace)
    entered_pdf_verify = threading.Event()
    concurrent_write_ok = threading.Event()
    writer_errors: list[BaseException] = []

    import paperflow.engines.verifier as verifier_mod

    orig_verify = verifier_mod._verify_literature

    def _wrapped_verify(*args: Any, **kwargs: Any) -> Any:
        entered_pdf_verify.set()

        def _concurrent_writer() -> None:
            try:
                with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute(
                        "UPDATE references_meta SET title = ? WHERE cite_key = ?",
                        ("Concurrent Update Title", CITE_KEY),
                    )
                    conn.commit()
                concurrent_write_ok.set()
            except BaseException as exc:  # pragma: no cover - asserted below
                writer_errors.append(exc)

        thread = threading.Thread(target=_concurrent_writer)
        thread.start()
        thread.join(timeout=5.0)
        return orig_verify(*args, **kwargs)

    monkeypatch.setattr(verifier_mod, "_verify_literature", _wrapped_verify)
    quote = "The measured increase was 1.2% in the primary window."
    result = emit_evidence_card(workspace, literature_card(quote))
    assert entered_pdf_verify.is_set()
    assert not writer_errors, writer_errors
    assert concurrent_write_ok.is_set()
    assert result.ok is True
