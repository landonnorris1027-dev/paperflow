"""Core domain models shared by the CLI, storage and MCP layers.

The models in this module are the Python source of truth for the JSON Schemas
checked into ``schemas/``.  Database rows use the shapes in the A1 specification;
these models describe the logical payloads before they are serialised into
``*_json`` columns.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import (
    UUID4,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

ContentHash = Annotated[
    str,
    Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description="SHA-256 of the normalised slot body (lowercase hex).",
    ),
]
PdfSha256 = Annotated[
    str,
    Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description="SHA-256 fingerprint of the source PDF (lowercase hex).",
    ),
]
NonEmptyText = Annotated[str, Field(min_length=1)]


class _StrictModel(BaseModel):
    """Reject undeclared fields so contract changes are explicit."""

    model_config = ConfigDict(extra="forbid")


class EvidenceStatus(StrEnum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"
    ORANGE = "orange"


class ErrorCategory(StrEnum):
    NUMERIC = "numeric"
    POLARITY = "polarity"
    CAUSALITY = "causality"
    TARGET = "target"
    SCOPE = "scope"
    DEFINITION = "definition"
    SYNTHESIS_RISK = "synthesis_risk"
    NONE = "none"


class BasisType(StrEnum):
    LITERATURE = "literature"
    ARTIFACT = "artifact"
    SYNTHESIS = "synthesis"


class AuditStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    PASSED = "passed"
    FAILED = "failed"


class RiskType(StrEnum):
    ASSUMPTION_MISMATCH = "assumption_mismatch"
    OMITTED_LIMITATION = "omitted_limitation"
    LOGICAL_LEAP = "logical_leap"


class ParserEngine(StrEnum):
    PYMUPDF = "pymupdf"
    DOCLING = "docling"


class ClaimJudgment(_StrictModel):
    """Agent's semantic judgement, kept separate from deterministic quote matching."""

    supports_claim: bool
    reasoning: NonEmptyText


class LiteratureInput(_StrictModel):
    cite_key: NonEmptyText
    page_num: int = Field(ge=1, description="1-based physical PDF page number.")
    verbatim_quote: NonEmptyText


class ArtifactInput(_StrictModel):
    asset_id: NonEmptyText
    metric_key: NonEmptyText
    claimed_value: float = Field(allow_inf_nan=False)
    claimed_unit: NonEmptyText
    claimed_stat_method: NonEmptyText


class SynthesisInput(_StrictModel):
    risk_type: RiskType
    target_reasoning_step: NonEmptyText
    reviewer_question: str = Field(
        min_length=15,
        description="Reviewer-style question; shallow questions are rejected by the verifier.",
    )
    suggested_fix: str = ""


class _EvidenceCardInputBase(_StrictModel):
    slot_id: NonEmptyText
    content_hash: ContentHash
    status: EvidenceStatus
    error_category: ErrorCategory
    claim_text: NonEmptyText
    claim_judgment: ClaimJudgment


class LiteratureEvidenceCardInput(_EvidenceCardInputBase):
    basis_type: Literal[BasisType.LITERATURE]
    literature_input: LiteratureInput

    @model_validator(mode="after")
    def _literature_constraints(self) -> LiteratureEvidenceCardInput:
        if self.status is EvidenceStatus.ORANGE:
            raise ValueError("literature fact cards cannot use status 'orange'")
        if self.error_category is ErrorCategory.SYNTHESIS_RISK:
            raise ValueError("literature cards cannot use error_category 'synthesis_risk'")
        return self


class ArtifactEvidenceCardInput(_EvidenceCardInputBase):
    basis_type: Literal[BasisType.ARTIFACT]
    artifact_input: ArtifactInput

    @model_validator(mode="after")
    def _artifact_constraints(self) -> ArtifactEvidenceCardInput:
        if self.status is EvidenceStatus.ORANGE:
            raise ValueError("artifact fact cards cannot use status 'orange'")
        if self.error_category is ErrorCategory.SYNTHESIS_RISK:
            raise ValueError("artifact cards cannot use error_category 'synthesis_risk'")
        return self


class SynthesisEvidenceCardInput(_EvidenceCardInputBase):
    basis_type: Literal[BasisType.SYNTHESIS]
    synthesis_input: SynthesisInput

    @model_validator(mode="after")
    def _synthesis_constraints(self) -> SynthesisEvidenceCardInput:
        if self.status is not EvidenceStatus.ORANGE:
            raise ValueError("synthesis cards must use status 'orange'")
        if self.error_category is not ErrorCategory.SYNTHESIS_RISK:
            raise ValueError("synthesis cards must use error_category 'synthesis_risk'")
        return self


EvidenceCardInput = Annotated[
    LiteratureEvidenceCardInput | ArtifactEvidenceCardInput | SynthesisEvidenceCardInput,
    Field(discriminator="basis_type"),
]


class QuoteMatch(_StrictModel):
    """Deterministic excerpt match persisted with a literature card."""

    verified: bool
    match_score: float = Field(ge=0.0, le=100.0)
    cite_key: NonEmptyText
    numeric_tokens_verified: list[str] = Field(default_factory=list)
    physical_page: int = Field(ge=1)
    pdf_sha256: PdfSha256
    matched_pdf_excerpt: str
    soft_warnings: list[str] = Field(default_factory=list)
    raw_start: int = Field(ge=0)
    raw_end: int = Field(ge=0)

    @model_validator(mode="after")
    def _offsets_are_ordered(self) -> QuoteMatch:
        if self.raw_end <= self.raw_start:
            raise ValueError("raw_end must be greater than raw_start")
        return self


class ArtifactRef(_StrictModel):
    """Manifest comparison persisted with an artifact card."""

    asset_id: NonEmptyText
    metric_key: NonEmptyText
    manifest_value: float = Field(allow_inf_nan=False)
    manifest_unit: NonEmptyText
    manifest_stat_method: NonEmptyText
    claimed_value: float = Field(allow_inf_nan=False)
    claimed_unit: NonEmptyText
    claimed_stat_method: NonEmptyText
    source_file: NonEmptyText
    verified: bool


class SynthesisTarget(_StrictModel):
    """Reasoning step challenged by an orange synthesis card."""

    risk_type: RiskType
    target_reasoning_step: NonEmptyText
    reviewer_question: str = Field(min_length=15)
    suggested_fix: str = ""


class EvidenceCardRecord(_StrictModel):
    """Persisted evidence card (one row of ``evidence_cards``)."""

    card_id: UUID4
    audit_id: UUID4
    slot_id: NonEmptyText
    content_hash: ContentHash
    basis_type: BasisType
    status: EvidenceStatus
    error_category: ErrorCategory
    claim_text: NonEmptyText
    claim_judgment: ClaimJudgment
    quote_match: QuoteMatch | None = None
    artifact_ref: ArtifactRef | None = None
    synthesis_target: SynthesisTarget | None = None
    created_at: datetime

    @model_validator(mode="after")
    def _payload_matches_basis(self) -> EvidenceCardRecord:
        expected = {
            BasisType.LITERATURE: self.quote_match,
            BasisType.ARTIFACT: self.artifact_ref,
            BasisType.SYNTHESIS: self.synthesis_target,
        }[self.basis_type]
        if expected is None:
            raise ValueError(f"{self.basis_type.value} card is missing its basis payload")
        extra = [
            name
            for name, value in (
                ("quote_match", self.quote_match),
                ("artifact_ref", self.artifact_ref),
                ("synthesis_target", self.synthesis_target),
            )
            if value is not None and name != _payload_field(self.basis_type)
        ]
        if extra:
            raise ValueError(f"{self.basis_type.value} card has unrelated payloads: {extra}")
        if self.basis_type is not BasisType.SYNTHESIS:
            if self.status is EvidenceStatus.ORANGE:
                raise ValueError("fact cards cannot use status 'orange'")
            if self.error_category is ErrorCategory.SYNTHESIS_RISK:
                raise ValueError("fact cards cannot use error_category 'synthesis_risk'")
        else:
            if self.status is not EvidenceStatus.ORANGE:
                raise ValueError("synthesis cards must use status 'orange'")
            if self.error_category is not ErrorCategory.SYNTHESIS_RISK:
                raise ValueError("synthesis cards must use error_category 'synthesis_risk'")
        return self


def _payload_field(basis_type: BasisType) -> str:
    return {
        BasisType.LITERATURE: "quote_match",
        BasisType.ARTIFACT: "artifact_ref",
        BasisType.SYNTHESIS: "synthesis_target",
    }[basis_type]


class SlotAuditRecord(_StrictModel):
    """Persisted slot audit round (one row of ``slot_audits``)."""

    audit_id: UUID4
    slot_id: NonEmptyText
    content_hash: ContentHash
    status: AuditStatus
    total_cards: int = Field(ge=0)
    green_count: int = Field(ge=0)
    yellow_count: int = Field(ge=0)
    red_count: int = Field(ge=0)
    orange_count: int = Field(ge=0)
    missing_citations: list[str] = Field(default_factory=list)
    unauthorized_citations: list[str] = Field(default_factory=list)
    failure_reasons: list[str] = Field(default_factory=list)
    created_at: datetime
    finalized_at: datetime | None = None

    @model_validator(mode="after")
    def _counts_add_up(self) -> SlotAuditRecord:
        actual = self.green_count + self.yellow_count + self.red_count + self.orange_count
        if self.total_cards != actual:
            raise ValueError("total_cards must equal the sum of the four status counts")
        return self


class ReferenceMeta(_StrictModel):
    """Logical shape of a ``references_meta`` row."""

    cite_key: NonEmptyText
    title: NonEmptyText
    authors: list[str] = Field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    bibtex_raw: NonEmptyText
    pdf_path: str | None = None
    pdf_sha256: PdfSha256 | None = None
    page_count: int = Field(default=0, ge=0)
    parser_engine: ParserEngine = ParserEngine.PYMUPDF
    indexed_at: datetime | None = None

    @field_validator("authors")
    @classmethod
    def _authors_are_not_blank(cls, value: list[str]) -> list[str]:
        if any(not author.strip() for author in value):
            raise ValueError("authors must not contain blank names")
        return value


class RefPage(_StrictModel):
    """Logical shape of a ``ref_pages`` row."""

    id: int | None = Field(default=None, ge=1)
    cite_key: NonEmptyText
    pdf_sha256: PdfSha256
    page_num: int = Field(ge=1, description="1-based physical page number.")
    raw_text: str
    normalized_text: str
    image_cache_path: str | None = None


class RefChunk(_StrictModel):
    """Logical shape of a ``ref_chunks`` row."""

    id: int | None = Field(default=None, ge=1)
    cite_key: NonEmptyText
    page_num: int = Field(ge=1)
    chunk_index: int = Field(ge=0)
    section_hint: str = ""
    content: NonEmptyText
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)

    @model_validator(mode="after")
    def _offsets_are_ordered(self) -> RefChunk:
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be greater than char_start")
        return self


class SystemMetaEntry(_StrictModel):
    key: NonEmptyText
    value: str
    updated_at: datetime | None = None


__all__ = [
    "ArtifactEvidenceCardInput",
    "ArtifactInput",
    "ArtifactRef",
    "AuditStatus",
    "BasisType",
    "ClaimJudgment",
    "ContentHash",
    "ErrorCategory",
    "EvidenceCardInput",
    "EvidenceCardRecord",
    "EvidenceStatus",
    "LiteratureEvidenceCardInput",
    "LiteratureInput",
    "PdfSha256",
    "QuoteMatch",
    "RefChunk",
    "RefPage",
    "ReferenceMeta",
    "RiskType",
    "SlotAuditRecord",
    "SynthesisEvidenceCardInput",
    "SynthesisInput",
    "SynthesisTarget",
    "SystemMetaEntry",
]
