from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from paperflow.core.models import (
    AuditStatus,
    EvidenceCardInput,
    EvidenceCardRecord,
    EvidenceStatus,
    RefChunk,
    SlotAuditRecord,
)

HASH_A = "a" * 64
CARD_INPUT = TypeAdapter(EvidenceCardInput)


def literature_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "slot_id": "discussion_1",
        "content_hash": HASH_A,
        "basis_type": "literature",
        "status": "green",
        "error_category": "none",
        "claim_text": "Monthly composite temperature explained 68% of variance.",
        "claim_judgment": {
            "supports_claim": True,
            "reasoning": "The cited page states the same result.",
        },
        "literature_input": {
            "cite_key": "chen2022_scale",
            "page_num": 7,
            "verbatim_quote": "explained 68% of inter-annual variance",
        },
    }
    payload.update(overrides)
    return payload


def synthesis_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "slot_id": "discussion_1",
        "content_hash": HASH_A,
        "basis_type": "synthesis",
        "status": "orange",
        "error_category": "synthesis_risk",
        "claim_text": "The regional result generalises to all basins.",
        "claim_judgment": {
            "supports_claim": False,
            "reasoning": "The cited study only covered three basins.",
        },
        "synthesis_input": {
            "risk_type": "omitted_limitation",
            "target_reasoning_step": "Generalising three basins to all basins.",
            "reviewer_question": "Which basins outside the sampled three were evaluated?",
            "suggested_fix": "Restrict the claim to the sampled basins.",
        },
    }
    payload.update(overrides)
    return payload


def test_discriminated_union_accepts_literature_payload() -> None:
    card = CARD_INPUT.validate_python(literature_payload())

    assert card.basis_type == "literature"
    assert card.literature_input.page_num == 7
    assert card.status is EvidenceStatus.GREEN


def test_discriminated_union_rejects_unrelated_basis_payload() -> None:
    payload = literature_payload(
        artifact_input={
            "asset_id": "tbl",
            "metric_key": "r2",
            "claimed_value": 0.68,
            "claimed_unit": "dimensionless",
            "claimed_stat_method": "OLS",
        }
    )

    with pytest.raises(ValidationError):
        CARD_INPUT.validate_python(payload)


def test_fact_cards_cannot_be_orange() -> None:
    with pytest.raises(ValidationError, match="cannot use status 'orange'"):
        CARD_INPUT.validate_python(literature_payload(status="orange"))


def test_synthesis_cards_must_be_orange() -> None:
    with pytest.raises(ValidationError, match="must use status 'orange'"):
        CARD_INPUT.validate_python(synthesis_payload(status="green"))


def test_shallow_orange_card_is_rejected() -> None:
    payload = synthesis_payload()
    synthesis = payload["synthesis_input"]
    assert isinstance(synthesis, dict)
    synthesis["reviewer_question"] = "Why?"

    with pytest.raises(ValidationError):
        CARD_INPUT.validate_python(payload)


def test_content_hash_must_be_sha256_hex() -> None:
    with pytest.raises(ValidationError):
        CARD_INPUT.validate_python(literature_payload(content_hash="not-a-hash"))


def test_slot_audit_counts_must_add_up() -> None:
    audit = SlotAuditRecord(
        audit_id=uuid4(),
        slot_id="discussion_1",
        content_hash=HASH_A,
        status=AuditStatus.PASSED,
        total_cards=2,
        green_count=1,
        yellow_count=0,
        red_count=0,
        orange_count=1,
        created_at=datetime.now(UTC),
    )
    assert audit.orange_count == 1

    with pytest.raises(ValidationError, match="total_cards"):
        SlotAuditRecord(
            audit_id=uuid4(),
            slot_id="discussion_1",
            content_hash=HASH_A,
            status=AuditStatus.FAILED,
            total_cards=2,
            green_count=1,
            yellow_count=0,
            red_count=0,
            orange_count=0,
            created_at=datetime.now(UTC),
        )


def test_evidence_card_record_requires_matching_payload() -> None:
    with pytest.raises(ValidationError, match="missing its basis payload"):
        EvidenceCardRecord(
            card_id=uuid4(),
            audit_id=uuid4(),
            slot_id="discussion_1",
            content_hash=HASH_A,
            basis_type="literature",
            status="green",
            error_category="none",
            claim_text="A claim.",
            claim_judgment={"supports_claim": True, "reasoning": "Reason."},
            created_at=datetime.now(UTC),
        )


def test_ref_chunk_offsets_are_ordered() -> None:
    chunk = RefChunk(
        cite_key="chen2022_scale",
        page_num=1,
        chunk_index=0,
        content="text",
        char_start=5,
        char_end=9,
    )
    assert chunk.char_end > chunk.char_start

    with pytest.raises(ValidationError, match="char_end"):
        RefChunk(
            cite_key="chen2022_scale",
            page_num=1,
            chunk_index=0,
            content="text",
            char_start=9,
            char_end=5,
        )
