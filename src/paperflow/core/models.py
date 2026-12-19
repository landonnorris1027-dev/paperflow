"""Core domain models shared by the CLI, storage and MCP layers.

The models in this module are the Python source of truth for the JSON Schemas
checked into ``schemas/``.  Database rows use the shapes in the A1 specification;
these models describe the logical payloads before they are serialised into
``*_json`` columns.
"""

from __future__ import annotations

import math
import re
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Self, get_args

from pydantic import (
    UUID4,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    RootModel,
    StrictBool,
    StrictStr,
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
Sha256Hex = Annotated[
    str,
    Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
        description="Lowercase SHA-256 hex digest.",
    ),
]
BookmarkName = Annotated[
    str,
    Field(
        min_length=9,
        max_length=40,
        pattern=r"^pf_slot_[A-Za-z0-9_]+$",
        description="OOXML bookmark name generated from a slot id.",
    ),
]
SlotId = Annotated[
    str,
    Field(
        min_length=1,
        pattern=r"^[A-Za-z0-9_]+$",
        description="Slot id safe for a Word bookmark.",
    ),
]
NonEmptyText = Annotated[str, Field(min_length=1)]


class _StrictModel(BaseModel):
    """Reject undeclared fields so contract changes are explicit."""

    model_config = ConfigDict(extra="forbid")


class DoctorCheckStatus(StrEnum):
    OK = "ok"
    MISSING = "missing"
    BROKEN = "broken"
    FAIL = "fail"


class _DoctorDiagnostic(_StrictModel):
    name: str
    status: DoctorCheckStatus
    detail: str


class DoctorCheckDiagnostic(_DoctorDiagnostic):
    required: bool


class DoctorToolDiagnostic(_DoctorDiagnostic):
    executable: Path | None


class DoctorResponse(_StrictModel):
    ok: Literal[True]
    passed: bool
    exit_code: Literal[0, 1]
    strict: bool
    workspace: Path
    checks: tuple[DoctorCheckDiagnostic, ...]
    tools: tuple[DoctorToolDiagnostic, ...]
    features: tuple[DoctorCheckDiagnostic, ...]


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


class WordProposalKind(StrEnum):
    COMMENT = "comment"
    INSERT = "insert"
    DELETE = "delete"
    REPLACE = "replace"


class WordMappingStatus(StrEnum):
    MAPPED = "mapped"
    PARTIAL = "partial"
    PROTECTED = "protected"
    UNMAPPED = "unmapped"


class WordProposalStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class ParserEngine(StrEnum):
    PYMUPDF = "pymupdf"
    DOCLING = "docling"


class SlotLanguage(StrEnum):
    """Primary language used by the deterministic slot budget."""

    ENGLISH = "en"
    CHINESE = "zh"


class AgentPromptMode(StrEnum):
    """How the local Agent CLI receives the expansion prompt."""

    STDIN = "stdin"
    FILE = "file"


class AgentOutputMode(StrEnum):
    """Where the local Agent CLI writes its final answer."""

    STDOUT = "stdout"
    FILE = "file"


class AgentDeliveryMode(StrEnum):
    """What the agent is asked to return."""

    SLOT_BODY = "slot_body"
    CANDIDATE_DRAFT = "candidate_draft"


class AgentOutputFormat(StrEnum):
    """How E2 extracts the agent answer from captured output."""

    MARKERS = "markers"
    RAW = "raw"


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


FactStatus = Literal[EvidenceStatus.GREEN, EvidenceStatus.YELLOW, EvidenceStatus.RED]
FactErrorCategory = Literal[
    ErrorCategory.NUMERIC,
    ErrorCategory.POLARITY,
    ErrorCategory.CAUSALITY,
    ErrorCategory.TARGET,
    ErrorCategory.SCOPE,
    ErrorCategory.DEFINITION,
    ErrorCategory.NONE,
]


class _EvidenceCardInputBase(_StrictModel):
    slot_id: NonEmptyText
    content_hash: ContentHash
    claim_text: NonEmptyText
    claim_judgment: ClaimJudgment


class _FactCardInput(_EvidenceCardInputBase):
    status: FactStatus
    error_category: FactErrorCategory


class LiteratureEvidenceCardInput(_FactCardInput):
    basis_type: Literal[BasisType.LITERATURE]
    literature_input: LiteratureInput


class ArtifactEvidenceCardInput(_FactCardInput):
    basis_type: Literal[BasisType.ARTIFACT]
    artifact_input: ArtifactInput


class SynthesisEvidenceCardInput(_EvidenceCardInputBase):
    basis_type: Literal[BasisType.SYNTHESIS]
    status: Literal[EvidenceStatus.ORANGE]
    error_category: Literal[ErrorCategory.SYNTHESIS_RISK]
    synthesis_input: SynthesisInput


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


class ManifestMetric(_StrictModel):
    """One locked numerical metric in the local results manifest."""

    metric_key: NonEmptyText
    value: float = Field(allow_inf_nan=False, strict=True)
    unit: NonEmptyText
    stat_method: NonEmptyText

    @field_validator("metric_key", "unit", "stat_method")
    @classmethod
    def _strip_nonblank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped


class ManifestAsset(_StrictModel):
    """One table, figure or result block in the locked results manifest."""

    asset_id: NonEmptyText
    source_file: NonEmptyText
    description: str = ""
    metrics: list[ManifestMetric] = Field(default_factory=list)

    @field_validator("asset_id", "source_file")
    @classmethod
    def _strip_nonblank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str) -> str:
        return value.strip()


class ResultsManifest(_StrictModel):
    """Locked experiment facts stored in ``artifacts/results_manifest.json``."""

    version: int = Field(default=1, ge=1, strict=True)
    assets: list[ManifestAsset] = Field(min_length=1)

    @model_validator(mode="after")
    def _identifiers_are_unique(self) -> ResultsManifest:
        asset_ids = [asset.asset_id for asset in self.assets]
        if len(asset_ids) != len(set(asset_ids)):
            raise ValueError("asset_id values must be unique")
        for asset in self.assets:
            metric_keys = [metric.metric_key for metric in asset.metrics]
            if len(metric_keys) != len(set(metric_keys)):
                raise ValueError(
                    f"metric_key values must be unique within asset {asset.asset_id!r}"
                )
        return self


class WordExportSlot(_StrictModel):
    """One exported slot in an advisor-review DOCX baseline."""

    slot_id: SlotId
    bookmark_name: BookmarkName
    body: NonEmptyText
    body_sha256: Sha256Hex
    visible_text: NonEmptyText
    paragraph_count: int = Field(ge=1)

    @field_validator("slot_id")
    @classmethod
    def _slot_id_is_bookmark_safe(cls, value: str) -> str:
        stripped = value.strip()
        if not re.fullmatch(r"[A-Za-z0-9_]+", stripped):
            raise ValueError("slot_id must contain only letters, digits and underscores")
        return stripped

    @field_validator("body", "visible_text")
    @classmethod
    def _word_text_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must contain visible text")
        return value

    @field_validator("bookmark_name")
    @classmethod
    def _bookmark_name_is_valid(cls, value: str) -> str:
        if len(value) > 40 or not re.fullmatch(r"pf_slot_[A-Za-z0-9_]+", value):
            raise ValueError("bookmark_name must match pf_slot_<slot_id> and be <= 40 chars")
        return value

    @model_validator(mode="after")
    def _bookmark_matches_slot(self) -> WordExportSlot:
        if self.bookmark_name != f"pf_slot_{self.slot_id}":
            raise ValueError("bookmark_name must equal pf_slot_<slot_id>")
        return self


class WordExportV2Anchor(_StrictModel):
    """One exported section/block anchor in a v2 manuscript DOCX baseline."""

    anchor_id: NonEmptyText
    bookmark_name: Annotated[
        str,
        Field(
            min_length=7,
            max_length=40,
            pattern=r"^pf_v2_[A-Za-z0-9_]+$",
            description="OOXML bookmark name generated from a v2 section/block anchor.",
        ),
    ]
    file_path: NonEmptyText
    section_id: str | None = None
    block_id: NonEmptyText
    kind: Literal["heading", "block"] = "block"
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    body: NonEmptyText
    body_sha256: Sha256Hex
    visible_text: str
    paragraph_count: int = Field(ge=1)


class WordExportFigureLocation(_StrictModel):
    """Source location of a figure reference in a manuscript."""

    file_path: NonEmptyText
    section_id: str | None = None
    line: int = Field(ge=1)


class WordExportMissingFigure(_StrictModel):
    """Diagnostic record for a missing, corrupted, or unembedded figure in Word export."""

    fig_key: str | None = None
    figure_name: NonEmptyText
    display_number: int | None = Field(default=None, ge=1)
    file_path: str = ""
    reason: Literal[
        "missing_file",
        "corrupted",
        "unregistered_key",
        "invalid_path",
        "convert_failed",
        "ooxml_missing",
    ]
    message: NonEmptyText
    locations: list[WordExportFigureLocation] = Field(default_factory=list)
    has_record: bool = False
    placeholder_inserted: bool = False


class WordExportEmbeddedFigure(_StrictModel):
    """Verified figure embedded into an exported Word DOCX."""

    fig_key: str | None = None
    figure_name: NonEmptyText
    display_number: int | None = Field(default=None, ge=1)
    file_path: str = ""
    media_sha256: Sha256Hex
    occurrence_count: int = Field(default=1, ge=1)


class WordExportBaseline(_StrictModel):
    """JSON baseline written after a verified advisor DOCX export."""

    version: int = Field(default=1, ge=1)
    mode: Literal["v1_slot", "v2_manuscript"] = "v1_slot"
    baseline_id: UUID4
    docx_path: NonEmptyText
    docx_sha256: Sha256Hex
    source_draft: NonEmptyText
    source_sha256: Sha256Hex
    doc_sha256: Sha256Hex | None = None
    outline_path: str = ""
    protected_text_sha256: Sha256Hex
    pandoc_version: NonEmptyText
    exported_at: datetime
    slots: list[WordExportSlot] = Field(default_factory=list)
    source_files: list[str] = Field(default_factory=list)
    anchors: list[WordExportV2Anchor] = Field(default_factory=list)
    file_snapshots: dict[str, str] = Field(default_factory=dict)
    export_status: Literal["complete", "partial_with_placeholders"] = "complete"
    has_missing_figures: bool = False
    missing_figures: list[WordExportMissingFigure] = Field(default_factory=list)
    embedded_figures: list[WordExportEmbeddedFigure] = Field(default_factory=list)
    refreshed_at: datetime | None = None
    refresh_reason: str = ""

    @model_validator(mode="after")
    def _slot_identifiers_are_unique(self) -> WordExportBaseline:
        # Old baselines have only the missing-figure flag.
        expected = "partial_with_placeholders" if self.has_missing_figures else "complete"
        if "export_status" in self.model_fields_set and self.export_status != expected:
            raise ValueError("export_status disagrees with has_missing_figures")
        object.__setattr__(self, "export_status", expected)
        slot_ids = [slot.slot_id for slot in self.slots]
        if len(slot_ids) != len(set(slot_ids)):
            raise ValueError("slot_id values must be unique")
        bookmarks = [slot.bookmark_name for slot in self.slots]
        if len(bookmarks) != len(set(bookmarks)):
            raise ValueError("bookmark_name values must be unique")
        anchor_ids = [anchor.anchor_id for anchor in self.anchors]
        if len(anchor_ids) != len(set(anchor_ids)):
            raise ValueError("anchor_id values must be unique")
        v2_bookmarks = [anchor.bookmark_name for anchor in self.anchors]
        if len(v2_bookmarks) != len(set(v2_bookmarks)):
            raise ValueError("v2 bookmark_name values must be unique")
        if self.mode == "v1_slot":
            if not self.outline_path.strip():
                raise ValueError("v1_slot baseline requires outline_path")
            if not self.slots:
                raise ValueError("v1_slot baseline requires at least one slot")
        else:
            if not self.source_files:
                raise ValueError("v2_manuscript baseline requires source_files")
            if not self.anchors:
                raise ValueError("v2_manuscript baseline requires at least one anchor")
        return self


class WordProposalTargetBlock(_StrictModel):
    """One v2 manuscript block targeted by an imported Word proposal."""

    file_path: NonEmptyText
    section_id: str | None = None
    block_id: NonEmptyText
    anchor_id: NonEmptyText
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class WordProposalComment(_StrictModel):
    """Review comment persisted on a Word proposal in the unified Diff view."""

    comment_id: NonEmptyText
    comment: NonEmptyText
    followup_task_id: str | None = None
    created_at: NonEmptyText


class WordProposalRecord(_StrictModel):
    """One imported Word comment/revision awaiting human approval."""

    proposal_id: UUID4
    fingerprint: Sha256Hex
    import_id: UUID4
    docx_path: NonEmptyText
    baseline_path: NonEmptyText
    kind: WordProposalKind
    mode: Literal["v1_slot", "v2_manuscript"] = "v1_slot"
    author: str | None = None
    occurred_at: datetime | None = None
    anchor_text: str = ""
    original_text: str = ""
    proposed_text: str = ""
    context_before: str = ""
    context_after: str = ""
    affected_slots: list[str] = Field(default_factory=list)
    file_path: str | None = None
    section_id: str | None = None
    block_id: str | None = None
    target_blocks: list[WordProposalTargetBlock] = Field(default_factory=list)
    before_markdown: str = ""
    after_markdown: str = ""
    comments: list[WordProposalComment] = Field(default_factory=list)
    mapping_status: WordMappingStatus
    mapping_reason: str = ""
    status: WordProposalStatus = WordProposalStatus.PENDING
    raw_payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    decided_at: datetime | None = None

    @model_validator(mode="after")
    def _mapping_and_decision_are_consistent(self) -> WordProposalRecord:
        if len(self.affected_slots) != len(set(self.affected_slots)):
            raise ValueError("affected_slots values must be unique")
        if self.mapping_status in {WordMappingStatus.MAPPED, WordMappingStatus.PARTIAL}:
            if self.mode == "v1_slot" and not self.affected_slots:
                raise ValueError("mapped proposals must name at least one slot")
            if self.mode == "v2_manuscript" and not (self.target_blocks or self.affected_slots):
                raise ValueError("mapped v2 proposals must name at least one target block")
        if self.mapping_status is WordMappingStatus.PROTECTED and self.affected_slots:
            raise ValueError("protected proposals must not name slots")
        if self.status is not WordProposalStatus.PENDING and self.decided_at is None:
            raise ValueError("decided proposals need decided_at")
        if self.kind is WordProposalKind.COMMENT and not self.proposed_text.strip():
            raise ValueError("comment proposals need comment text")
        if self.kind is WordProposalKind.REPLACE and not self.original_text.strip():
            raise ValueError("replace proposals need original text")
        return self


_BASIS_PAYLOAD = {
    BasisType.LITERATURE: "quote_match",
    BasisType.ARTIFACT: "artifact_ref",
    BasisType.SYNTHESIS: "synthesis_target",
}
_FACT_STATUSES = get_args(FactStatus)
_FACT_ERROR_CATEGORIES = get_args(FactErrorCategory)


def _record_basis_schema(schema: dict[str, Any]) -> None:
    """Expose record validation in JSON Schema while preserving nullable DB fields."""
    branches = []
    for basis, payload in _BASIS_PAYLOAD.items():
        properties: dict[str, Any] = {
            name: {"type": "object" if name == payload else "null"}
            for name in _BASIS_PAYLOAD.values()
        }
        if basis is BasisType.SYNTHESIS:
            properties["status"] = {"const": EvidenceStatus.ORANGE.value}
            properties["error_category"] = {"const": ErrorCategory.SYNTHESIS_RISK.value}
        else:
            properties["status"] = {"enum": [item.value for item in _FACT_STATUSES]}
            properties["error_category"] = {"enum": [item.value for item in _FACT_ERROR_CATEGORIES]}
        properties["basis_type"] = {"const": basis.value}
        branches.append({"properties": properties, "required": [payload]})
    schema["oneOf"] = branches


class EvidenceCardRecord(_StrictModel):
    """Persisted evidence card (one row of ``evidence_cards``)."""

    model_config = ConfigDict(json_schema_extra=_record_basis_schema)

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
        payload = _BASIS_PAYLOAD[self.basis_type]
        if getattr(self, payload) is None:
            raise ValueError(f"{self.basis_type.value} card is missing its basis payload")
        if any(
            getattr(self, name) is not None for name in _BASIS_PAYLOAD.values() if name != payload
        ):
            raise ValueError(f"{self.basis_type.value} card has unrelated payloads")
        if self.basis_type is BasisType.SYNTHESIS:
            if self.status is not EvidenceStatus.ORANGE:
                raise ValueError("synthesis cards must use status 'orange'")
            if self.error_category is not ErrorCategory.SYNTHESIS_RISK:
                raise ValueError("synthesis cards must use error_category 'synthesis_risk'")
        else:
            if self.status not in _FACT_STATUSES:
                raise ValueError("fact cards cannot use status 'orange'")
            if self.error_category not in _FACT_ERROR_CATEGORIES:
                raise ValueError("fact cards cannot use error_category 'synthesis_risk'")
        return self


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


class OutlineSlotInput(BaseModel):
    """Slot fields consumed by the B4 outline reader and E1 compiler."""

    model_config = ConfigDict(extra="allow")
    id: NonEmptyText | None = None
    slot_id: NonEmptyText | None = None
    allowed_refs: list[str] = Field(default_factory=list)
    draft_file: NonEmptyText | None = None
    topic_sentence: str = ""
    closing_bridge: str = ""
    language: SlotLanguage = SlotLanguage.ENGLISH
    word_budget: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Configured ceiling; must not exceed 280 English words or "
            "450 Chinese characters."
        ),
    )


class OutlineInput(BaseModel):
    """Workspace outline document, shared with later outline tooling."""

    model_config = ConfigDict(extra="allow")
    version: int = 1
    draft_file: NonEmptyText = "draft_md/draft.md"
    slots: dict[str, OutlineSlotInput] | list[OutlineSlotInput] = Field(min_length=1)


class OutlineBaseline(_StrictModel):
    """Human-approved protected text for one draft/outline pair.

    The hash uses the D2 rule: CRLF/CR become LF, slot bodies are removed but
    fence lines are retained, and all other characters are preserved.  Compile
    only reads this file; refreshing it requires the explicit baseline command.
    """

    version: int = Field(default=1, ge=1)
    baseline_id: UUID4
    draft_file: NonEmptyText
    source_sha256: Sha256Hex
    outline_path: NonEmptyText
    protected_text_sha256: Sha256Hex
    approved_at: datetime


class ProtocolAgent(StrEnum):
    CODEX = "codex"
    OPENCODE = "opencode"
    ANTIGRAVITY = "antigravity"


class ProtocolAgentConfig(_StrictModel):
    agent: ProtocolAgent
    model: NonEmptyText | None = None
    executable: NonEmptyText | None = None


class AgentTaskIdentity(_StrictModel):
    workspace: NonEmptyText
    slot_id: NonEmptyText
    agent: ProtocolAgent
    model: NonEmptyText | None
    session_id: NonEmptyText | None
    turn_id: NonEmptyText | None
    run_id: NonEmptyText


class AgentPermissionChoice(StrEnum):
    ALLOW_ONCE = "allow_once"
    DENY = "deny"


class AgentPermissionPrompt(_StrictModel):
    request_id: UUID4
    agent: ProtocolAgent
    title: Annotated[str, Field(min_length=1, max_length=200)]
    read_paths: list[NonEmptyText] = Field(max_length=20)


class AgentPermissionReply(_StrictModel):
    request_id: UUID4
    decision: AgentPermissionChoice


class PapilotEvidenceItem(_StrictModel):
    slot_id: NonEmptyText
    audit_id: UUID4
    card_id: UUID4
    content_hash: ContentHash
    citation: NonEmptyText
    page: Annotated[int, Field(ge=1)]
    pdf_sha256: PdfSha256
    excerpt: NonEmptyText
    claim: NonEmptyText
    judgment: ClaimJudgment


class PapilotEvidenceSelection(_StrictModel):
    items: list[PapilotEvidenceItem] = Field(default_factory=list, max_length=50)


class OpenAICompatibleConfig(_StrictModel):
    """User-selectable OpenAI-compatible HTTP endpoint configuration."""

    base_url: NonEmptyText
    api_key: str = Field(default="", repr=False)
    credential_ref: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    model: NonEmptyText
    timeout_seconds: int = Field(default=120, ge=1, le=3600)

    @field_validator("api_key", mode="before")
    @classmethod
    def _coerce_empty_api_key(cls, value: object) -> object:
        return "" if value is None else value

    @field_validator("base_url", "model")
    @classmethod
    def _strip_required_fields(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("must not be blank")
        return stripped

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str) -> str:
        from urllib.parse import urlsplit

        url = urlsplit(value)
        if (url.scheme not in {"http", "https"} or not url.hostname
                or any(c in value for c in "\\?#@") or re.search(r"[\x00-\x20]", value)):
            raise ValueError("Expected a service URL without credentials, query or fragment")
        host = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        port = url.port
        if port is not None and port != (443 if url.scheme == "https" else 80):
            host = f"{host}:{port}"
        return f"{url.scheme}://{host}{url.path.rstrip('/')}"


class AgentRuntimeConfig(_StrictModel):
    """Local Agent CLI configuration stored in ``.paperflow/runtime.yaml``.

    ``command`` is an argv template, never a shell string. Known placeholders are
    ``{workspace}``, ``{prompt_file}``, ``{output_file}``, ``{run_dir}`` and
    ``{slot_id}``.  File prompt/output modes require the corresponding placeholder.
    """

    model_config = ConfigDict(json_schema_extra={
        "if": {
            "properties": {
                "protocol": {"type": "null"},
                "openai_compat": {"type": "null"},
                "default_runner": {"type": "null"},
            }
        },
        "then": {"required": ["command"], "properties": {"command": {"minItems": 1}}},
    })

    version: int = Field(default=1, ge=1)
    command: list[str] = Field(default_factory=list)
    protocol: ProtocolAgentConfig | None = None
    default_runner: AgentRunnerKind | None = None
    default_model: str | None = None
    cursor_executable: str | None = None
    runner_models: dict[str, str] = Field(default_factory=dict)
    # Only a verified, in-memory input binding may identify an auto-discovered call.
    _confirmed_call_key: str | None = PrivateAttr(default=None)
    _restricted_materials: bool = PrivateAttr(default=False)
    runner_paths: dict[AgentRunnerKind, str | None] = Field(default_factory=dict)
    runner_modes: dict[AgentRunnerKind, Literal["exec", "app_server", "acp"]] = Field(
        default_factory=dict
    )
    workspace_runners: list[AgentRunnerKind] | None = None
    openai_compat: OpenAICompatibleConfig | None = None
    prompt_mode: AgentPromptMode = AgentPromptMode.STDIN
    output_mode: AgentOutputMode = AgentOutputMode.STDOUT
    delivery_mode: AgentDeliveryMode = AgentDeliveryMode.SLOT_BODY
    output_format: AgentOutputFormat = AgentOutputFormat.MARKERS
    timeout_seconds: int = Field(default=300, ge=1, le=3600)
    max_output_chars: int = Field(default=200_000, ge=1)
    working_directory: str = "."
    env: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_transport(self) -> Self:
        for kind, protocol in self.runner_modes.items():
            allowed = {
                "codex": {"exec", "app_server"},
                "cursor": {"exec"},
                "grok": {"exec"},
                "claude_code": {"exec"},
                "antigravity": {"acp"},
                "opencode": {"acp"},
            }
            if protocol not in allowed.get(kind.value, set()):
                raise ValueError("Invalid protocol for runner")
        if any(value is not None and not value.strip() for value in self.runner_paths.values()):
            raise ValueError("Blank path")
        if (
            self.protocol is None
            and self.openai_compat is None
            and self.default_runner is None
            and not self.command
        ):
            raise ValueError("command is required for the CLI transport")
        return self

    @field_validator("command")
    @classmethod
    def _command_tokens_are_not_blank(cls, value: list[str]) -> list[str]:
        if any(not token.strip() for token in value):
            raise ValueError("command tokens must not be blank")
        return value

    @field_validator("working_directory")
    @classmethod
    def _working_directory_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("working_directory must not be blank")
        return value

    @field_validator("env")
    @classmethod
    def _env_names_are_not_blank(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not key.strip() for key in value):
            raise ValueError("env variable names must not be blank")
        return value


class MigrationCounts(_StrictModel):
    """Content counts compared before and after a Markdown-to-LaTeX migration."""

    formulas: int = Field(ge=0)
    figures: int = Field(ge=0)
    tables: int = Field(ge=0)
    citations: int = Field(ge=0)
    cross_references: int = Field(ge=0)
    labels: list[str] = Field(default_factory=list)
    citation_keys: list[str] = Field(default_factory=list)
    reference_keys: list[str] = Field(default_factory=list)


class MigrationDifference(_StrictModel):
    """One deterministic before/after migration difference."""

    kind: str
    container: str
    message: str
    key: str = ""
    source_count: int | None = Field(default=None, ge=0)
    latex_count: int | None = Field(default=None, ge=0)
    source_lines: list[int] = Field(default_factory=list)
    source_locations: list[str] = Field(default_factory=list)
    latex_lines: list[int] = Field(default_factory=list)


class MigrationLogIssue(_StrictModel):
    """One compile-log problem, preferably with a source location."""

    kind: str
    message: str
    key: str = ""
    file: str = ""
    line: int | None = Field(default=None, ge=1)


class MigrationCompile(_StrictModel):
    """Deterministic LaTeX compile result and parsed problems."""

    ok: bool
    command: list[str] = Field(default_factory=list)
    exit_code: int
    log_path: NonEmptyText
    log_sha256: Sha256Hex
    pdf_path: str | None = None
    pdf_sha256: Sha256Hex | None = None
    undefined_references: list[MigrationLogIssue] = Field(default_factory=list)
    undefined_citations: list[MigrationLogIssue] = Field(default_factory=list)
    errors: list[MigrationLogIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class PapilotLoadCheck(_StrictModel):
    """Result of loading the candidate branch in the external Papilot app."""

    ok: bool
    method: str
    version: str = ""
    startup_command: str = ""
    command: list[str] = Field(default_factory=list)
    project_id: str | None = None
    detail: str = ""


class MigrationReport(_StrictModel):
    """F1 migration report persisted with the candidate submission."""

    version: int = Field(default=1, ge=1)
    migration_id: UUID4
    created_at: datetime
    workspace: str
    branch: str
    draft_file: str
    source_files: list[str] = Field(default_factory=list)
    source_doc_sha256: Sha256Hex | None = None
    submission_dir: str
    template_path: str
    template_sha256: Sha256Hex
    pandoc_version: str
    pandoc_command: list[str] = Field(default_factory=list)
    document_class: str
    class_path: str
    class_sha256: Sha256Hex
    class_version: str
    source: MigrationCounts
    latex: MigrationCounts
    differences: list[MigrationDifference] = Field(default_factory=list)
    compile: MigrationCompile
    papilot: PapilotLoadCheck
    markdown_source_of_truth: bool
    latex_source_of_truth: bool
    handoff_commit: str | None = None
    failure_reasons: list[str] = Field(default_factory=list)

    @field_validator("handoff_commit")
    @classmethod
    def _commit_is_a_git_sha(cls, value: str | None) -> str | None:
        if value is not None and re.fullmatch(r"[0-9a-f]{40}", value) is None:
            raise ValueError("handoff_commit must be a 40-character git SHA")
        return value


class SystemMetaEntry(_StrictModel):
    key: NonEmptyText
    value: str
    updated_at: datetime | None = None


class RebuttalTreatment(StrEnum):
    MANUSCRIPT_CHANGE = "manuscript_change"
    EXPLAIN_ONLY = "explain_only"


class RebuttalStatus(StrEnum):
    PENDING = "pending"
    DRAFTING = "drafting"
    COMPLETED = "completed"


RebuttalText = Annotated[str, Field(strict=True, min_length=1, pattern=r"\S")]
RebuttalNumber = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]
RebuttalTime = Annotated[AwareDatetime, Field(strict=True)]
RebuttalTexPath = Annotated[
    str,
    Field(
        strict=True,
        pattern=re.compile(
            r'^(?:[^/\\:\x00-\x1f<>"|?*]*[^/\\:\x00-\x1f<>"|?*. ]/)*'
            r'[^/\\:\x00-\x1f<>"|?*]+\.[tT][eE][xX](?![\s\S])'
        ),
        description="Relative TeX path from the main manuscript directory, using slashes.",
    ),
]


class DesktopReady(_StrictModel):
    event: Literal["ready"] = "ready"
    id: str
    workspace: str
    port: Annotated[int, Field(ge=1, le=65535)]
    pid: Annotated[int, Field(gt=0)]


class DesktopUninitialized(_StrictModel):
    event: Literal["uninitialized"] = "uninitialized"
    id: str
    workspace: str


class DesktopFailure(_StrictModel):
    event: Literal["error"] = "error"
    id: str
    message: str


class DesktopPaused(_StrictModel):
    event: Literal["paused"] = "paused"
    request: str
    active: Annotated[int, Field(ge=0)]


class DesktopResumed(_StrictModel):
    event: Literal["resumed"] = "resumed"
    request: str


class DesktopPapilotOpened(_StrictModel):
    event: Literal["papilot_opened"] = "papilot_opened"
    request: str
    origin: str
    version: str
    pid: Annotated[int, Field(gt=0)]
    project_id: str
    main_file: str
    handoff_commit: str
    branch: str = ""


class DesktopPapilotClosed(_StrictModel):
    event: Literal["papilot_closed"] = "papilot_closed"
    request: str


class DesktopPapilotFailure(_StrictModel):
    event: Literal["papilot_error"] = "papilot_error"
    request: str
    message: str


class DesktopEvent(RootModel[
    Annotated[
        DesktopReady | DesktopUninitialized | DesktopFailure | DesktopPaused | DesktopResumed
        | DesktopPapilotOpened | DesktopPapilotClosed | DesktopPapilotFailure,
        Field(discriminator="event"),
    ]
]):
    """Messages sent to the desktop controller over its private stdout pipe."""


class RebuttalRoundInput(_StrictModel):
    display_name: RebuttalText

    @field_validator("display_name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        return value.strip()


class RebuttalVersionPreview(_StrictModel):
    migration_id: UUID4
    branch: NonEmptyText
    main_file: NonEmptyText
    base_commit: NonEmptyText
    revised_commit: NonEmptyText
    dirty_paths: list[str]


class RebuttalRoundRecord(RebuttalRoundInput):
    round_id: UUID4
    created_at: RebuttalTime


class RebuttalAnchorInput(_StrictModel):
    anchor_id: UUID4 | None = None
    tex_path: RebuttalTexPath
    source_quote: RebuttalText
    context_before: StrictStr | None = None
    context_after: StrictStr | None = None
    visible_quote: RebuttalText | None = None
    source_line_hint: RebuttalNumber | None = None


class RebuttalAnchorRecord(RebuttalAnchorInput):
    anchor_id: UUID4


class _RebuttalItemFields(_StrictModel):
    round_id: UUID4
    reviewer: RebuttalText
    order: RebuttalNumber
    comment: RebuttalText
    reply: StrictStr
    treatment: RebuttalTreatment

    @field_validator("reviewer")
    @classmethod
    def _strip_reviewer(cls, value: str) -> str:
        return value.strip()


class RebuttalItemInput(_RebuttalItemFields):
    reply: StrictStr = ""
    treatment: RebuttalTreatment = RebuttalTreatment.EXPLAIN_ONLY
    anchors: list[RebuttalAnchorInput] = Field(default_factory=list)


class RebuttalItemUpdate(_StrictModel):
    """Omitted or null values leave a field unchanged."""

    expected_version: RebuttalNumber
    comment: RebuttalText | None = None
    reply: StrictStr | None = None
    treatment: RebuttalTreatment | None = None
    status: RebuttalStatus | None = None
    anchors: list[RebuttalAnchorInput] | None = None


class RebuttalItemRecord(_RebuttalItemFields):
    model_config = ConfigDict(json_schema_extra={
        "allOf": [
            {
                "if": {"properties": {"status": {"const": "completed"}}},
                "then": {"properties": {"reply": {"pattern": r"\S"}}},
            },
            {
                "if": {
                    "properties": {
                        "status": {"const": "completed"},
                        "treatment": {"const": "manuscript_change"},
                    },
                },
                "then": {"properties": {"anchors": {"minItems": 1}}},
            },
        ],
    })

    item_id: UUID4
    status: RebuttalStatus
    version: RebuttalNumber
    created_at: RebuttalTime
    updated_at: RebuttalTime
    anchors: list[RebuttalAnchorRecord]

    @model_validator(mode="after")
    def _check_item(self) -> RebuttalItemRecord:
        anchor_ids = [anchor.anchor_id for anchor in self.anchors]
        if len(anchor_ids) != len(set(anchor_ids)):
            raise ValueError("stored anchor IDs must be unique")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at cannot precede created_at")
        if self.status is RebuttalStatus.COMPLETED:
            if not self.reply.strip():
                raise ValueError("completion requires a non-blank reply")
            if self.treatment is RebuttalTreatment.MANUSCRIPT_CHANGE and not self.anchors:
                raise ValueError("completion of a manuscript change requires an anchor")
        return self


class RebuttalItemHistory(_StrictModel):
    item_id: UUID4
    version: RebuttalNumber
    changed_at: RebuttalTime
    snapshot: RebuttalItemRecord

    @model_validator(mode="after")
    def _check_snapshot(self) -> RebuttalItemHistory:
        if (self.item_id, self.version, self.changed_at) != (
            self.snapshot.item_id, self.snapshot.version, self.snapshot.updated_at
        ):
            raise ValueError("history identity, version and time must match its snapshot")
        return self


class RebuttalDraftRecord(_StrictModel):
    """Persisted full rebuttal reply draft (standalone or item-bound) with disk artifact."""

    draft_id: NonEmptyText
    task_id: NonEmptyText
    round_id: str | None = None
    item_id: str | None = None
    mode: Literal["item", "standalone"] = "standalone"
    status: Literal["unlinked", "linked", "conflict_preserved"] = "unlinked"
    draft_path: NonEmptyText
    content: str
    content_sha256: Sha256Hex
    created_at: NonEmptyText
    updated_at: NonEmptyText


class RebuttalDiffCommand(_StrictModel):
    stage: NonEmptyText
    argv: list[str] = Field(min_length=1)
    cwd: NonEmptyText
    timeout_seconds: int = Field(ge=1)
    exit_code: int | None
    stdout_path: NonEmptyText
    stderr_path: NonEmptyText


class RebuttalDiffTool(_StrictModel):
    path: NonEmptyText
    version: NonEmptyText


class RebuttalDiffArtifact(_StrictModel):
    path: NonEmptyText
    sha256: Sha256Hex
    size: int = Field(gt=0)


class RebuttalDiffFailure(_StrictModel):
    stage: NonEmptyText
    code: NonEmptyText
    message: NonEmptyText


GitCommitId = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


class RebuttalDiffReport(_StrictModel):
    """R2 run manifest. Artifact and log paths are relative to the run directory."""

    version: Literal[1] = 1
    run_id: UUID4
    round_id: UUID4
    migration_id: UUID4
    base_ref: NonEmptyText
    revised_ref: NonEmptyText
    base_commit: GitCommitId | None = None
    revised_commit: GitCommitId | None = None
    handoff_commit: GitCommitId | None = None
    submission_dir: str | None = None
    main_file: str | None = None
    started_at: RebuttalTime
    finished_at: RebuttalTime
    status: Literal["succeeded", "failed"]
    failure: RebuttalDiffFailure | None = None
    dirty_paths: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    tools: dict[str, RebuttalDiffTool] = Field(default_factory=dict)
    commands: list[RebuttalDiffCommand] = Field(default_factory=list)
    compiles: dict[str, MigrationCompile] = Field(default_factory=dict)
    changed_images: list[str] = Field(default_factory=list)
    original_only_files: list[str] = Field(default_factory=list)
    artifacts: dict[str, RebuttalDiffArtifact] = Field(default_factory=dict)
    revised_tree: str | None = None
    revised_files: dict[str, Sha256Hex] = Field(default_factory=dict)
    synctex_inputs: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_result(self) -> RebuttalDiffReport:
        if self.status == "failed":
            if self.failure is None or self.artifacts:
                raise ValueError("failed builds require diagnostics and no published artifacts")
            return self
        required = {
            "original_pdf", "revised_pdf", "changes_tex", "changes_pdf", "revised_synctex",
            "revised_recorder",
        }
        if (
            self.failure is not None
            or self.artifacts.keys() != required
            or not all((self.base_commit, self.revised_commit, self.handoff_commit,
                        self.submission_dir, self.main_file, self.revised_tree))
            or not self.synctex_inputs
            or not self.revised_files
            or self.compiles.keys() != {"original", "revised", "changes"}
            or any(not compile.ok for compile in self.compiles.values())
        ):
            raise ValueError("a successful build requires verified artifacts and snapshot metadata")
        return self


class RebuttalLocationStatus(StrEnum):
    VERIFIED_LINE = "verified_line"
    PAGE_ONLY = "page_only"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"


class RebuttalLocationSource(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class RebuttalLetterMode(StrEnum):
    DRAFT = "draft"
    FINAL = "final"


class RebuttalPdfSpan(_StrictModel):
    """One physical PDF page bounding box and optional printed margin line range."""

    page: RebuttalNumber
    x0: float
    y0: float
    x1: float
    y1: float
    printed_line_start: RebuttalNumber | None = None
    printed_line_end: RebuttalNumber | None = None
    matched_text: str = ""

    @model_validator(mode="after")
    def _check_span(self) -> RebuttalPdfSpan:
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("PDF span coordinates must be ordered (x0 <= x1, y0 <= y1)")
        if (self.printed_line_start is None) != (self.printed_line_end is None):
            raise ValueError("printed_line_start and printed_line_end must both be set or null")
        if (
            self.printed_line_start is not None
            and self.printed_line_end is not None
            and self.printed_line_end < self.printed_line_start
        ):
            raise ValueError("printed_line_end cannot be less than printed_line_start")
        return self


class RebuttalLocationCandidate(_StrictModel):
    """One candidate resolution produced during R3 location refresh."""

    candidate_index: RebuttalNumber
    tex_path: RebuttalTexPath
    tex_line_start: RebuttalNumber
    tex_line_end: RebuttalNumber
    pdf_page_start: RebuttalNumber | None = None
    pdf_page_end: RebuttalNumber | None = None
    printed_line_start: RebuttalNumber | None = None
    printed_line_end: RebuttalNumber | None = None
    has_printed_lines: bool = False
    pdf_spans: list[RebuttalPdfSpan] = Field(default_factory=list)
    synctex_boxes: list[RebuttalPdfSpan] = Field(default_factory=list)
    matched_pdf_excerpt: str = ""
    reason: str = ""

    @model_validator(mode="after")
    def _check_candidate(self) -> RebuttalLocationCandidate:
        if self.tex_line_end < self.tex_line_start:
            raise ValueError("tex_line_end cannot be less than tex_line_start")
        if (self.pdf_page_start is None) != (self.pdf_page_end is None):
            raise ValueError("pdf_page_start and pdf_page_end must both be set or null")
        if (
            self.pdf_page_start is not None
            and self.pdf_page_end is not None
            and self.pdf_page_end < self.pdf_page_start
        ):
            raise ValueError("pdf_page_end cannot be less than pdf_page_start")
        if (self.printed_line_start is None) != (self.printed_line_end is None):
            raise ValueError("printed_line_start and printed_line_end must both be set or null")
        if self.has_printed_lines and self.printed_line_start is None:
            raise ValueError("has_printed_lines requires printed line numbers")
        return self


class RebuttalLocationRecord(_StrictModel):
    """Persisted R3 anchor location version bound to an R2 build and R1 item/anchor version."""

    location_id: UUID4
    location_version: RebuttalNumber
    round_id: UUID4
    item_id: UUID4
    item_version: RebuttalNumber
    anchor_id: UUID4
    anchor_fingerprint: Sha256Hex
    run_id: UUID4
    revised_commit: GitCommitId
    revised_pdf_sha256: Sha256Hex
    status: RebuttalLocationStatus
    source: RebuttalLocationSource
    page_only_approved: bool = False
    manual_note: StrictStr | None = None
    selected_candidate_index: RebuttalNumber | None = None
    reviewed_at: RebuttalTime | None = None
    tex_path: RebuttalTexPath
    tex_line_start: RebuttalNumber | None = None
    tex_line_end: RebuttalNumber | None = None
    pdf_page_start: RebuttalNumber | None = None
    pdf_page_end: RebuttalNumber | None = None
    printed_line_start: RebuttalNumber | None = None
    printed_line_end: RebuttalNumber | None = None
    pdf_spans: list[RebuttalPdfSpan] = Field(default_factory=list)
    synctex_boxes: list[RebuttalPdfSpan] = Field(default_factory=list)
    matched_pdf_excerpt: str = ""
    diagnostic_code: str = ""
    diagnostic_message: str = ""
    candidates: list[RebuttalLocationCandidate] = Field(default_factory=list)
    created_at: RebuttalTime

    @model_validator(mode="after")
    def _check_location(self) -> RebuttalLocationRecord:
        if (self.tex_line_start is None) != (self.tex_line_end is None):
            raise ValueError("tex_line_start and tex_line_end must both be set or null")
        if (
            self.tex_line_start is not None
            and self.tex_line_end is not None
            and self.tex_line_end < self.tex_line_start
        ):
            raise ValueError("tex_line_end cannot be less than tex_line_start")
        if (self.pdf_page_start is None) != (self.pdf_page_end is None):
            raise ValueError("pdf_page_start and pdf_page_end must both be set or null")
        if (
            self.pdf_page_start is not None
            and self.pdf_page_end is not None
            and self.pdf_page_end < self.pdf_page_start
        ):
            raise ValueError("pdf_page_end cannot be less than pdf_page_start")
        if (self.printed_line_start is None) != (self.printed_line_end is None):
            raise ValueError("printed_line_start and printed_line_end must both be set or null")
        if self.status is RebuttalLocationStatus.VERIFIED_LINE:
            if self.pdf_page_start is None or self.printed_line_start is None:
                raise ValueError("verified_line requires physical pages and printed line numbers")
            if self.page_only_approved:
                raise ValueError("verified_line cannot set page_only_approved")
        elif self.status is RebuttalLocationStatus.PAGE_ONLY:
            if self.pdf_page_start is None or self.printed_line_start is not None:
                raise ValueError("page_only requires physical pages and no printed line numbers")
        else:
            if self.page_only_approved:
                raise ValueError("page_only_approved is only valid for page_only status")
        if self.source is RebuttalLocationSource.MANUAL:
            if self.manual_note is None or not self.manual_note.strip():
                raise ValueError("manual location records require a non-blank manual_note")
            if self.reviewed_at is None:
                raise ValueError("manual location records require reviewed_at")
        elif self.page_only_approved:
            raise ValueError("page_only_approved requires manual confirmation")
        return self


class RebuttalLocationView(_StrictModel):
    """Location record enriched with runtime staleness against the active round state."""

    location: RebuttalLocationRecord
    reviewer: RebuttalText
    order: RebuttalNumber
    is_current: bool
    stale_reasons: list[str] = Field(default_factory=list)
    current_item_version: RebuttalNumber | None = None
    current_anchor_fingerprint: Sha256Hex | None = None


class RebuttalConcurrentConflict(_StrictModel):
    """Item skipped during refresh because of a concurrent edit."""

    item_id: UUID4
    reviewer: RebuttalText
    order: RebuttalNumber
    expected_version: RebuttalNumber
    current_version: RebuttalNumber | None = None
    reason: NonEmptyText


class RebuttalLocationRefreshResult(_StrictModel):
    """Result payload returned by ``pf rebuttal locations refresh``."""

    round_id: UUID4
    run_id: UUID4
    revised_commit: GitCommitId
    revised_pdf_sha256: Sha256Hex
    refreshed_at: RebuttalTime
    locations: list[RebuttalLocationView] = Field(default_factory=list)
    abandoned_items: list[RebuttalConcurrentConflict] = Field(default_factory=list)
    preserved_manual: list[UUID4] = Field(default_factory=list)
    summary: dict[str, int] = Field(default_factory=dict)


class RebuttalLocationConfirmInput(_StrictModel):
    """Human review decision selecting a candidate or confirming page/line numbers."""

    run_id: UUID4
    anchor_id: UUID4
    candidate_index: RebuttalNumber | None = None
    accept_page_only: bool = False
    tex_line_start: RebuttalNumber | None = None
    tex_line_end: RebuttalNumber | None = None
    pdf_page_start: RebuttalNumber | None = None
    pdf_page_end: RebuttalNumber | None = None
    printed_line_start: RebuttalNumber | None = None
    printed_line_end: RebuttalNumber | None = None
    note: RebuttalText


class RebuttalExportBlocker(_StrictModel):
    """One unresolved item or anchor blocking a final rebuttal letter export."""

    item_id: UUID4
    reviewer: RebuttalText
    order: RebuttalNumber
    anchor_id: UUID4 | None = None
    reason: NonEmptyText
    message: NonEmptyText


class RebuttalLetterExportAnchor(_StrictModel):
    """Versioned anchor and location provenance included in a letter export."""

    anchor_id: UUID4
    anchor_fingerprint: Sha256Hex
    tex_path: RebuttalTexPath
    source_quote: RebuttalText
    location_id: UUID4 | None = None
    location_version: RebuttalNumber | None = None
    location_status: RebuttalLocationStatus | None = None
    location_source: RebuttalLocationSource | None = None
    page_only_approved: bool = False
    is_stale: bool = False
    stale_reasons: list[str] = Field(default_factory=list)


class RebuttalLetterExportItem(_StrictModel):
    """Versioned item provenance included in a letter export."""

    item_id: UUID4
    item_version: RebuttalNumber
    reviewer: RebuttalText
    order: RebuttalNumber
    status: RebuttalStatus
    treatment: RebuttalTreatment
    anchors: list[RebuttalLetterExportAnchor] = Field(default_factory=list)


class RebuttalLetterExportRecord(_StrictModel):
    """Persisted R3 letter export record and reproducibility manifest."""

    export_id: UUID4
    round_id: UUID4
    round_name: RebuttalText
    mode: RebuttalLetterMode
    run_id: UUID4 | None = None
    base_commit: GitCommitId | None = None
    revised_commit: GitCommitId | None = None
    original_pdf_sha256: Sha256Hex | None = None
    revised_pdf_sha256: Sha256Hex | None = None
    changes_pdf_sha256: Sha256Hex | None = None
    explain_only_batch: bool = False
    output_path: NonEmptyText
    markdown_sha256: Sha256Hex
    markdown: StrictStr
    exported_at: RebuttalTime
    items: list[RebuttalLetterExportItem] = Field(default_factory=list)
    unresolved_items: list[RebuttalExportBlocker] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_export(self) -> RebuttalLetterExportRecord:
        if self.mode is RebuttalLetterMode.FINAL and self.unresolved_items:
            raise ValueError("final exports cannot contain unresolved_items")
        if not self.explain_only_batch and self.run_id is None:
            raise ValueError("non-explain-only exports require run_id")
        return self


class EventCursor(_StrictModel):
    """Atomic SSE stream watermark sampled together with a snapshot."""

    workspace_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    server_epoch: NonEmptyText
    event_id: int = Field(ge=0)


class DocumentSourceMode(StrEnum):
    V2_MANUSCRIPT = "v2_manuscript"
    V1_READONLY_COMPAT = "v1_readonly_compat"


class DocumentSection(_StrictModel):
    """One logical section heading and line span inside a manuscript file."""

    section_id: NonEmptyText
    title: str
    file_path: NonEmptyText
    level: int = Field(ge=1, le=6)
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class WorktreeStatus(StrEnum):
    RUNNING = "running"
    DIFF_READY = "diff_ready"
    MERGED = "merged"
    PARTIAL = "partial"
    REJECTED = "rejected"
    ABORTED = "aborted"
    FAILED = "failed"


class DiffHunkOp(StrEnum):
    INSERT = "insert"
    DELETE = "delete"
    REPLACE = "replace"


class DiffHunkStatus(StrEnum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CONFLICTED = "conflicted"


class DiffHunkComment(_StrictModel):
    comment_id: NonEmptyText
    hunk_id: NonEmptyText
    comment: NonEmptyText
    followup_task_id: str | None = None
    created_at: NonEmptyText


class DiffHunk(_StrictModel):
    hunk_id: NonEmptyText
    file_path: NonEmptyText
    section_id: str | None = None
    op: DiffHunkOp
    before_start_line: int = Field(ge=1)
    before_end_line: int = Field(ge=0)
    after_start_line: int = Field(ge=1)
    after_end_line: int = Field(ge=0)
    before_markdown: str
    after_markdown: str
    unified_patch: str
    status: DiffHunkStatus = DiffHunkStatus.PENDING
    comments: list[DiffHunkComment] = Field(default_factory=list)


class WorktreeTask(_StrictModel):
    task_id: NonEmptyText
    branch_name: NonEmptyText
    worktree_path: NonEmptyText
    base_commit: GitCommitId
    head_commit: GitCommitId | None = None
    status: WorktreeStatus
    target_files: list[str] = Field(default_factory=list)
    created_at: NonEmptyText
    cleaned_at: str | None = None


class BlockDiffDocument(_StrictModel):
    ok: Literal[True] = True
    task_id: NonEmptyText
    base_commit: GitCommitId
    current_head_commit: GitCommitId
    current_doc_sha256: Sha256Hex
    has_concurrent_user_edits: bool
    hunks: list[DiffHunk] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    event_cursor: EventCursor


class AgentSkill(StrEnum):
    DRAFT_SECTION = "draft-section"
    POLISH = "polish"
    FACT_CHECK = "fact-check"
    REVIEWER_ATTACK = "reviewer-attack"
    SYNC_METRICS = "sync-metrics"
    REBUTTAL_DRAFT = "rebuttal-draft"
    CUSTOM = "custom"


class AgentRunnerKind(StrEnum):
    CODEX = "codex"
    CLAUDE_CODE = "claude_code"
    CURSOR = "cursor"
    GROK = "grok"
    OPENAI_COMPAT = "openai_compat"
    OPENCODE = "opencode"
    ANTIGRAVITY = "antigravity"


class AgentTaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_PERMISSION = "waiting_permission"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ABORTED = "aborted"


class AgentSelectionRange(_StrictModel):
    start: int = Field(ge=0)
    end: int = Field(ge=0)
    doc_sha256: Sha256Hex | None = None
    file_sha256: Sha256Hex | None = None
    selected_text: str | None = None
    occurrence_count: int | None = Field(default=None, ge=1)
    context_before: str | None = None
    context_after: str | None = None

    @model_validator(mode="after")
    def _check_order(self) -> AgentSelectionRange:
        if self.end < self.start:
            raise ValueError("selection end must be >= start")
        return self


class MaterialScope(_StrictModel):
    excluded_refs: list[str] = Field(default_factory=list)
    excluded_tables: list[str] = Field(default_factory=list)
    excluded_figures: list[str] = Field(default_factory=list)
    rows: dict[str, list[str]] = Field(default_factory=dict)
    columns: dict[str, list[str]] = Field(default_factory=dict)
    include_context: bool = True
    context_sources: list[Literal["outline", "neighbors", "terms", "section", "document"]] = Field(
        default_factory=list, max_length=5
    )
    include_reviews: bool = False


class AgentTaskScope(_StrictModel):
    deny_extra_reads: bool = False
    effort: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    materials: MaterialScope = Field(default_factory=MaterialScope)
    file_path: str | None = None
    section_id: str | None = None
    selection: AgentSelectionRange | None = None
    annotation_ids: list[str] = Field(default_factory=list)
    figure_keys: list[str] = Field(default_factory=list)
    rebuttal_round_id: str | None = None
    rebuttal_item_id: str | None = None
    rebuttal_mode: Literal["item", "standalone"] | None = None
    rebuttal_expected_version: int | None = Field(default=None, ge=1)


class AgentTaskPermissionPrompt(_StrictModel):
    request_id: NonEmptyText
    title: NonEmptyText
    read_paths: list[str] = Field(default_factory=list)
    expires_at: NonEmptyText


class TaskErrorDetail(_StrictModel):
    error_code: NonEmptyText
    message: str
    hint: str = ""
    details: dict[str, Any] | None = None


class AgentTaskFigureRecord(_StrictModel):
    fig_key: NonEmptyText
    fig_number: int = Field(ge=1)
    mime_type: str = ""
    sha256: str = ""
    byte_size: int = Field(default=0, ge=0)
    delivery: Literal["multimodal_image", "readonly_tool", "metadata_only", "unavailable"]
    fallback_reason: str = ""


class AgentTaskImageProvenance(_StrictModel):
    image_input_mode: Literal[
        "none",
        "multimodal_image",
        "readonly_tool",
        "metadata_only",
        "mixed",
        "unavailable",
    ] = "none"
    selected_figures: list[AgentTaskFigureRecord] = Field(default_factory=list)
    transmitted_figures: list[str] = Field(default_factory=list)
    tool_authorized: bool = False
    tool_authorized_figures: list[str] = Field(default_factory=list)
    tool_invoked: bool = False
    tool_read_figures: list[str] = Field(default_factory=list)
    metadata_only_figures: list[str] = Field(default_factory=list)
    model_returned: bool = False
    warning_message: str = ""


class AgentTask(_StrictModel):
    confirmed_model: str | None = None
    task_id: NonEmptyText
    skill: AgentSkill
    instruction: str = ""
    runner: AgentRunnerKind
    model: str | None = None
    status: AgentTaskStatus
    permission_prompt: AgentTaskPermissionPrompt | None = None
    scope: AgentTaskScope = Field(default_factory=AgentTaskScope)
    ref_keys: list[str] = Field(default_factory=list)
    metric_table_ids: list[str] = Field(default_factory=list)
    worktree_task_id: str | None = None
    parent_task_id: str | None = None
    error: TaskErrorDetail | None = None
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)
    image_provenance: AgentTaskImageProvenance | None = None
    owner_instance_id: str | None = None
    recovery_state: Literal["none", "recovering", "recovered"] = "none"
    worktree_status: (
        Literal[
            "running",
            "diff_ready",
            "merged",
            "partial",
            "rejected",
            "aborted",
            "failed",
            "cleaned",
        ]
        | None
    ) = None
    created_at: NonEmptyText
    finished_at: str | None = None


class AuditAnnotationKind(StrEnum):
    CITATION = "citation"
    METRIC = "metric"
    SYNTHESIS_RISK = "synthesis_risk"


class AuditAnnotationStatus(StrEnum):
    VERIFIED = "verified"
    WARNING = "warning"
    MISMATCH = "mismatch"
    RISK = "risk"


class PdfHighlightBox(_StrictModel):
    page: int = Field(ge=1)
    x0: float = Field(ge=0.0, le=1.0)
    y0: float = Field(ge=0.0, le=1.0)
    x1: float = Field(ge=0.0, le=1.0)
    y1: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_box_order(self) -> PdfHighlightBox:
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("highlight box coordinates must satisfy x1 >= x0 and y1 >= y0")
        return self


class EditorRecoveryDraft(_StrictModel):
    draft_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    workspace_id: str = Field(pattern=r"^[0-9a-f]{16}$")
    file_path: NonEmptyText
    base_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    content: str
    saved_at: AwareDatetime


class MetricVerificationDetail(_StrictModel):
    binding_status: Literal["bound", "ambiguous", "legacy"] = "legacy"
    experiment: str | None = None
    candidate_count: int = Field(default=0, ge=0)
    table_id: NonEmptyText
    row_id: NonEmptyText
    metric_key: NonEmptyText
    claimed_value: float
    claimed_unit: str = ""
    claimed_stat_method: str = ""
    table_value: float | None = None
    table_unit: str | None = None
    table_stat_method: str | None = None


class SynthesisRiskType(StrEnum):
    ASSUMPTION_MISMATCH = "assumption_mismatch"
    OMITTED_LIMITATION = "omitted_limitation"
    LOGICAL_LEAP = "logical_leap"


class SynthesisRiskDetail(_StrictModel):
    risk_type: SynthesisRiskType
    reviewer_question: NonEmptyText
    suggested_fix: NonEmptyText
    one_click_prompt: NonEmptyText


class AuditCounts(_StrictModel):
    verified: int = Field(default=0, ge=0)
    warning: int = Field(default=0, ge=0)
    mismatch: int = Field(default=0, ge=0)
    risk: int = Field(default=0, ge=0)


class AuditSkippedMetricItem(_StrictModel):
    """Metric claim or table column skipped from deterministic comparison."""

    table_id: str
    row_id: str | None = None
    metric_key: NonEmptyText
    target_text: NonEmptyText
    file_path: NonEmptyText
    section_id: str | None = None
    reason: Literal["missing_unit", "missing_stat_method", "missing_metadata", "invalid_value"]
    detail: NonEmptyText


class AuditMetricCoverage(_StrictModel):
    """Explicit metric audit coverage metrics separated from pass rate."""

    denominator_claims: int = Field(default=0, ge=0)
    numerator_compared: int = Field(default=0, ge=0)
    coverage_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    verified_count: int = Field(default=0, ge=0)
    mismatch_count: int = Field(default=0, ge=0)
    warning_count: int = Field(default=0, ge=0)
    ambiguous_count: int = Field(default=0, ge=0)
    skipped_missing_metadata_count: int = Field(default=0, ge=0)
    skipped_invalid_value_count: int = Field(default=0, ge=0)
    pass_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    tables_total: int = Field(default=0, ge=0)
    tables_ready: int = Field(default=0, ge=0)
    total_metric_cells: int = Field(default=0, ge=0)
    verifiable_cells: int = Field(default=0, ge=0)
    status: Literal["covered", "partial", "zero_coverage", "no_claims", "no_tables"] = "no_tables"
    summary_message: str = ""
    skipped_items: list[AuditSkippedMetricItem] = Field(default_factory=list)


class AuditAnnotation(_StrictModel):
    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                {
                    "if": {"properties": {"kind": {"const": "citation"}}},
                    "then": {
                        "required": ["cite_key"],
                        "properties": {"cite_key": {"type": "string", "minLength": 1}},
                        "if": {
                            "required": ["physical_page"],
                            "properties": {"physical_page": {"type": "integer"}},
                        },
                        "then": {
                            "required": ["pdf_sha256"],
                            "properties": {"pdf_sha256": {"type": "string"}},
                        },
                    },
                },
                {
                    "if": {"properties": {"kind": {"const": "metric"}}},
                    "then": {
                        "required": ["metric_ref"],
                        "properties": {"metric_ref": {"type": "object"}},
                    },
                },
                {
                    "if": {"properties": {"kind": {"const": "synthesis_risk"}}},
                    "then": {
                        "required": ["risk_detail"],
                        "properties": {"risk_detail": {"type": "object"}},
                    },
                },
            ],
        },
    )

    annotation_id: NonEmptyText
    file_path: NonEmptyText
    section_id: str | None = None
    block_id: NonEmptyText
    doc_sha256: Sha256Hex
    evidence_version_key: NonEmptyText
    claim_key: NonEmptyText
    target_text: NonEmptyText
    context_before: str = Field(default="", max_length=80)
    context_after: str = Field(default="", max_length=80)
    char_start: int = Field(ge=0)
    char_end: int = Field(ge=0)
    fact_fingerprint: Sha256Hex
    recheck_recommended: bool = False
    kind: AuditAnnotationKind
    status: AuditAnnotationStatus
    summary: NonEmptyText
    cite_key: str | None = None
    physical_page: int | None = Field(default=None, ge=1)
    pdf_sha256: Sha256Hex | None = None
    matched_pdf_excerpt: str | None = None
    match_score: float | None = Field(default=None, ge=0.0, le=100.0)
    page_image_url: str | None = None
    page_image_cached: bool = False
    highlight_boxes: list[PdfHighlightBox] = Field(default_factory=list)
    metric_ref: MetricVerificationDetail | None = None
    risk_detail: SynthesisRiskDetail | None = None
    created_at: NonEmptyText
    updated_at: NonEmptyText

    @model_validator(mode="after")
    def _validate_kind_and_bounds(self) -> AuditAnnotation:
        if self.char_end < self.char_start:
            raise ValueError("char_end must be >= char_start")
        if self.kind is AuditAnnotationKind.CITATION:
            if not self.cite_key:
                raise ValueError("cite_key is required for citation audit annotations")
            if self.physical_page is not None and not self.pdf_sha256:
                raise ValueError("pdf_sha256 is required when physical_page is set")
        elif self.kind is AuditAnnotationKind.METRIC:
            if self.metric_ref is None:
                raise ValueError("metric_ref is required for metric audit annotations")
        elif self.kind is AuditAnnotationKind.SYNTHESIS_RISK and self.risk_detail is None:
            raise ValueError("risk_detail is required for synthesis_risk audit annotations")
        return self


class ReviewAnnotationColor(StrEnum):
    YELLOW = "yellow"
    BLUE = "blue"
    GREEN = "green"
    RED = "red"
    PURPLE = "purple"


class ReviewAnnotationStatus(StrEnum):
    OPEN = "open"
    BUNDLED = "bundled"
    RESOLVED = "resolved"
    ORPHANED = "orphaned"


class ReviewAnnotation(_StrictModel):
    annotation_id: NonEmptyText
    file_path: NonEmptyText
    doc_sha256: Sha256Hex
    color: ReviewAnnotationColor
    selected_text: NonEmptyText
    context_before: str = Field(default="", max_length=120)
    context_after: str = Field(default="", max_length=120)
    char_start: int = Field(ge=0)
    char_end: int = Field(gt=0)
    comment: NonEmptyText
    status: ReviewAnnotationStatus = ReviewAnnotationStatus.OPEN
    linked_task_id: str | None = None
    created_at: NonEmptyText
    updated_at: NonEmptyText

    @model_validator(mode="after")
    def _validate_span(self) -> ReviewAnnotation:
        if self.char_end <= self.char_start:
            raise ValueError("char_end must be > char_start")
        return self


def _validate_metrics_cell_scalar(value: object) -> int | float | str:
    if isinstance(value, bool):
        raise ValueError("metrics cell value cannot be a boolean")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("metrics cell numeric value must be finite")
        return value
    if isinstance(value, str):
        return value
    raise ValueError("metrics cell value must be a finite number or string")


class MetricsColumn(_StrictModel):
    """Column definition and metadata for an M4 experiment metrics table."""

    key: NonEmptyText
    unit: str = ""
    stat_method: str = ""

    @field_validator("key")
    @classmethod
    def _strip_key(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("column key must not be blank")
        return stripped


class MetricsRow(_StrictModel):
    """One persisted row inside an M4 experiment metrics table."""

    row_id: NonEmptyText
    values: dict[str, int | float | str] = Field(default_factory=dict)

    @field_validator("row_id")
    @classmethod
    def _strip_row_id(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("row_id must not be blank")
        return stripped

    @field_validator("values", mode="before")
    @classmethod
    def _validate_values(cls, raw: object) -> dict[str, int | float | str]:
        if not isinstance(raw, dict):
            raise ValueError("values must be an object")
        cleaned: dict[str, int | float | str] = {}
        for k, v in raw.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError("cell column key must be a non-empty string")
            cleaned[k] = _validate_metrics_cell_scalar(v)
        return cleaned


class MetricsTable(_StrictModel):
    """Logical experiment metrics table stored in SQLite and materialized manifest."""

    table_id: NonEmptyText
    name: NonEmptyText
    source_filename: str | None = None
    columns: list[MetricsColumn] = Field(default_factory=list)
    rows: list[MetricsRow] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None

    @model_validator(mode="after")
    def _validate_unique_identifiers(self) -> MetricsTable:
        col_keys = [col.key for col in self.columns]
        if len(col_keys) != len(set(col_keys)):
            raise ValueError("metrics column keys must be unique within a table")
        row_ids = [row.row_id for row in self.rows]
        if len(row_ids) != len(set(row_ids)):
            raise ValueError("metrics row_id values must be unique within a table")
        return self


MetricsUnitKind = Literal[
    "missing_unit",
    "dimensionless",
    "percentage",
    "decimal",
    "physical_unit",
    "not_applicable",
]


class MetricsColumnReadiness(_StrictModel):
    """Explainable per-column verification readiness for an experiment metrics table."""

    column_key: NonEmptyText
    role: Literal["identifier", "metric", "text"]
    unit: str = ""
    stat_method: str = ""
    unit_classification: MetricsUnitKind = "missing_unit"
    verifiable: bool = False
    numeric_cells: int = Field(default=0, ge=0)
    invalid_cells: int = Field(default=0, ge=0)
    verifiable_cells: int = Field(default=0, ge=0)
    skip_reasons: list[str] = Field(default_factory=list)
    detail: str = ""


class MetricsTableReadiness(_StrictModel):
    """Structured readiness summary showing verifiable vs skipped columns and reasons."""

    status: Literal["ready", "partial", "not_ready"] = "not_ready"
    has_explicit_object_column: bool = False
    total_metric_columns: int = Field(default=0, ge=0)
    verifiable_metric_columns: int = Field(default=0, ge=0)
    total_metric_cells: int = Field(default=0, ge=0)
    verifiable_cells: int = Field(default=0, ge=0)
    skipped_cells: int = Field(default=0, ge=0)
    skip_reasons: list[str] = Field(default_factory=list)
    summary: str = ""
    columns: list[MetricsColumnReadiness] = Field(default_factory=list)


class MetricsTableSummary(_StrictModel):
    """Lightweight summary returned by ``GET /api/metrics/tables``."""

    table_id: NonEmptyText
    name: NonEmptyText
    row_count: int = Field(ge=0)
    source_filename: str | None = None
    updated_at: str | None = None
    readiness_status: Literal["ready", "partial", "not_ready"] | None = None
    verifiable_metric_columns: int = Field(default=0, ge=0)
    total_metric_columns: int = Field(default=0, ge=0)
    verifiable_cells: int = Field(default=0, ge=0)
    total_metric_cells: int = Field(default=0, ge=0)


class AffectedReference(_StrictModel):
    """Manuscript reference affected by a metrics table import or update."""

    file_path: NonEmptyText
    block_id: NonEmptyText
    table_id: NonEmptyText
    row_id: NonEmptyText
    metric_key: NonEmptyText
    doc_sha256: Sha256Hex


class MetricsManifestV2(_StrictModel):
    """Canonical v2 experiment metrics manifest materialized from SQLite."""

    version: Literal[2] = 2
    tables: list[MetricsTable] = Field(default_factory=list)


class MetricsTablesListResponse(_StrictModel):
    """Response payload for ``GET /api/metrics/tables``."""

    ok: Literal[True] = True
    tables: list[MetricsTableSummary] = Field(default_factory=list)
    manifest_sha256: Sha256Hex | None = None
    event_cursor: EventCursor


class MetricsImportResponse(_StrictModel):
    """Response payload for import, get-table, and patch metrics endpoints."""

    ok: Literal[True] = True
    table: MetricsTable
    manifest_sha256: Sha256Hex
    projection_pending: bool = False
    affected_references: list[AffectedReference] = Field(default_factory=list)
    readiness: MetricsTableReadiness | None = None


MetricsTableResponse = MetricsImportResponse


class MetricsCellUpdate(_StrictModel):
    """Single cell/column metadata update inside ``PATCH /api/metrics/tables/{table_id}``."""

    row_id: NonEmptyText
    column: NonEmptyText
    value: int | float | str
    unit: str | None = None
    stat_method: str | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _validate_value(cls, raw: object) -> int | float | str:
        return _validate_metrics_cell_scalar(raw)


class MetricsPatchRequest(_StrictModel):
    """Request payload for ``PATCH /api/metrics/tables/{table_id}``."""

    expected_manifest_sha256: Sha256Hex
    updates: list[MetricsCellUpdate] = Field(min_length=1)


class ExpansionRequest(_StrictModel):
    dry_run: StrictBool = True
    preview_only: StrictBool = False
    preview_sha256: Sha256Hex | None = None


class DispatchPreview(_StrictModel):
    preview_only: StrictBool = False
    preview_sha256: Sha256Hex | None = None
    materials: MaterialScope = Field(default_factory=MaterialScope)


class MetricsSyncDiffRequest(DispatchPreview):
    """Request payload for ``POST /api/metrics/sync-diff``."""

    table_id: NonEmptyText
    runner: AgentRunnerKind | None = None
    model: str | None = None


FigureKey = Annotated[
    str,
    Field(
        min_length=5,
        pattern=r"^fig:[a-z0-9][a-z0-9_-]*$",
        description="Immutable figure identifier in ``fig:<slug>`` format.",
    ),
]


class FigureRecord(_StrictModel):
    """Persisted paper figure metadata and dynamic display order."""

    fig_key: FigureKey
    file_path: NonEmptyText
    original_filename: NonEmptyText
    caption: str = ""
    mime_type: NonEmptyText
    width: int | None = Field(default=None, ge=1)
    height: int | None = Field(default=None, ge=1)
    dpi_x: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    dpi_y: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    file_size: int = Field(ge=0)
    gallery_order: int = Field(ge=0)
    display_number: int | None = Field(default=None, ge=1)
    ai_summary: str = ""
    created_at: NonEmptyText
    updated_at: NonEmptyText


class FigureUpdateRequest(_StrictModel):
    """Request payload for ``PATCH /api/figures/{key}``."""

    caption: str | None = None
    ai_summary: str | None = None

    @model_validator(mode="after")
    def _require_any_field(self) -> FigureUpdateRequest:
        if self.caption is None and self.ai_summary is None:
            raise ValueError("at least one of caption or ai_summary must be provided")
        return self


class FigureReorderRequest(_StrictModel):
    """Request payload for ``PUT /api/figures/reorder``."""

    fig_keys: list[FigureKey] = Field(min_length=1)

    @model_validator(mode="after")
    def _require_unique_keys(self) -> FigureReorderRequest:
        if len(self.fig_keys) != len(set(self.fig_keys)):
            raise ValueError("fig_keys must be unique")
        return self


class FiguresListResponse(_StrictModel):
    """Response payload for ``GET /api/figures``."""

    ok: Literal[True] = True
    figures: list[FigureRecord] = Field(default_factory=list)


class FigureResponse(_StrictModel):
    """Response payload for single-figure upload and update."""

    ok: Literal[True] = True
    figure: FigureRecord


class FigureDeleteResponse(_StrictModel):
    """Response payload for ``DELETE /api/figures/{key}``."""

    ok: Literal[True] = True
    deleted_key: FigureKey
    figures: list[FigureRecord] = Field(default_factory=list)


class TaskRetryRequest(_StrictModel):
    """Request payload for ``POST /api/tasks/{task_id}/retry``."""
    preview_sha256: Sha256Hex | None = None

    runner: AgentRunnerKind | None = None
    model: str | None = None
    effort: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    instruction: str | None = None
    file_path: str | None = None
    selection: AgentSelectionRange | None = None


class CatalogModel(_StrictModel):
    id: NonEmptyText
    label: NonEmptyText
    efforts: list[str]
    variants: dict[str, str]


class CatalogEntry(_StrictModel):
    runner: AgentRunnerKind
    label: NonEmptyText
    status: Literal["available", "missing", "unconfigured", "failed", "timeout", "unauthorized"]
    models: list[CatalogModel]


class ModelCatalog(_StrictModel):
    ok: Literal[True]
    entries: list[CatalogEntry]


class AgentRunnerOption(_StrictModel):
    """Availability and model list for one configured/supported runner."""

    runner: AgentRunnerKind
    label: NonEmptyText
    kind: Literal["cli", "api"]
    available: bool
    executable: str | None = None
    models: list[str] = Field(default_factory=list)
    detail: str = ""


class AgentOptionsSelection(_StrictModel):
    """Active runner and model selection for the workspace."""

    runner: AgentRunnerKind
    model: str | None = None
    executable: str | None = None
    openai_compat: OpenAICompatibleConfig | None = None


class AgentOptionsResponse(_StrictModel):
    """Response payload for ``GET /api/agent/options``."""

    ok: Literal[True] = True
    runners: list[AgentRunnerOption] = Field(default_factory=list)
    agents: list[str] = Field(default_factory=list)
    default_runner: AgentRunnerKind | None = None
    default_model: str | None = None
    runner_models: dict[str, str] = Field(default_factory=dict)
    selection: AgentOptionsSelection | dict[str, Any] | None = None
    openai_compat: OpenAICompatibleConfig | None = None


class AgentOptionsUpdateRequest(_StrictModel):
    """Request payload for ``PUT /api/agent/options``."""
    scope: Literal["workspace", "machine"] = "workspace"
    mode: Literal["exec", "app_server", "acp"] | None = None
    revision: Sha256Hex | None = None
    inherit: bool = False

    runner: AgentRunnerKind | None = None
    agent: ProtocolAgent | None = None
    model: str | None = None
    executable: str | None = None
    openai_compat: OpenAICompatibleConfig | None = None


class AgentProbeRequest(_StrictModel):
    """Request payload for ``POST /api/agent/probe``."""
    refresh: bool = False
    online: bool = True

    runner: AgentRunnerKind | None = None
    agent: ProtocolAgent | None = None
    model: str | None = None
    executable: str | None = None
    openai_compat: OpenAICompatibleConfig | None = None


class AgentProbeResponse(_StrictModel):
    """Response payload for ``POST /api/agent/probe``."""

    ok: Literal[True] = True
    runner: AgentRunnerKind
    available: bool
    executable: str | None = None
    models: list[str] = Field(default_factory=list)
    default_model: str | None = None
    detail: str = ""


__all__ = [
    "AffectedReference",
    "AgentDeliveryMode",
    "AgentOptionsResponse",
    "AgentOptionsSelection",
    "AgentOptionsUpdateRequest",
    "AgentOutputFormat",
    "AgentOutputMode",
    "AgentProbeRequest",
    "AgentProbeResponse",
    "AgentPromptMode",
    "AgentRunnerKind",
    "AgentRunnerOption",
    "AgentRuntimeConfig",
    "AgentSelectionRange",
    "AgentSkill",
    "AgentTask",
    "AgentTaskPermissionPrompt",
    "AgentTaskScope",
    "AgentTaskStatus",
    "ArtifactEvidenceCardInput",
    "ArtifactInput",
    "ArtifactRef",
    "AuditAnnotation",
    "AuditAnnotationKind",
    "AuditAnnotationStatus",
    "AuditCounts",
    "AuditStatus",
    "BasisType",
    "BlockDiffDocument",
    "BookmarkName",
    "ClaimJudgment",
    "ContentHash",
    "DiffHunk",
    "DiffHunkComment",
    "DiffHunkOp",
    "DiffHunkStatus",
    "DocumentSection",
    "DocumentSourceMode",
    "ErrorCategory",
    "EventCursor",
    "EvidenceCardInput",
    "EvidenceCardRecord",
    "EvidenceStatus",
    "FigureDeleteResponse",
    "FigureKey",
    "FigureRecord",
    "FigureReorderRequest",
    "FigureResponse",
    "FigureUpdateRequest",
    "FiguresListResponse",
    "LiteratureEvidenceCardInput",
    "LiteratureInput",
    "ManifestAsset",
    "ManifestMetric",
    "MetricVerificationDetail",
    "MetricsCellUpdate",
    "MetricsColumn",
    "MetricsImportResponse",
    "MetricsManifestV2",
    "MetricsPatchRequest",
    "MetricsRow",
    "MetricsSyncDiffRequest",
    "MetricsTable",
    "MetricsTableResponse",
    "MetricsTableSummary",
    "MetricsTablesListResponse",
    "MigrationCompile",
    "MigrationCounts",
    "MigrationDifference",
    "MigrationLogIssue",
    "MigrationReport",
    "OpenAICompatibleConfig",
    "OutlineBaseline",
    "OutlineInput",
    "OutlineSlotInput",
    "PapilotLoadCheck",
    "PdfHighlightBox",
    "PdfSha256",
    "QuoteMatch",
    "RebuttalAnchorInput",
    "RebuttalAnchorRecord",
    "RebuttalConcurrentConflict",
    "RebuttalDiffArtifact",
    "RebuttalDiffCommand",
    "RebuttalDiffFailure",
    "RebuttalDiffReport",
    "RebuttalDiffTool",
    "RebuttalDraftRecord",
    "RebuttalExportBlocker",
    "RebuttalItemHistory",
    "RebuttalItemInput",
    "RebuttalItemRecord",
    "RebuttalItemUpdate",
    "RebuttalLetterExportAnchor",
    "RebuttalLetterExportItem",
    "RebuttalLetterExportRecord",
    "RebuttalLetterMode",
    "RebuttalLocationCandidate",
    "RebuttalLocationConfirmInput",
    "RebuttalLocationRecord",
    "RebuttalLocationRefreshResult",
    "RebuttalLocationSource",
    "RebuttalLocationStatus",
    "RebuttalLocationView",
    "RebuttalPdfSpan",
    "RebuttalRoundInput",
    "RebuttalRoundRecord",
    "RebuttalStatus",
    "RebuttalTreatment",
    "RefChunk",
    "RefPage",
    "ReferenceMeta",
    "ResultsManifest",
    "ReviewAnnotation",
    "ReviewAnnotationColor",
    "ReviewAnnotationStatus",
    "RiskType",
    "Sha256Hex",
    "SlotAuditRecord",
    "SlotId",
    "SlotLanguage",
    "SynthesisEvidenceCardInput",
    "SynthesisInput",
    "SynthesisRiskDetail",
    "SynthesisRiskType",
    "SynthesisTarget",
    "SystemMetaEntry",
    "TaskErrorDetail",
    "TaskRetryRequest",
    "WordExportBaseline",
    "WordExportEmbeddedFigure",
    "WordExportFigureLocation",
    "WordExportMissingFigure",
    "WordExportSlot",
    "WordExportV2Anchor",
    "WordMappingStatus",
    "WordProposalComment",
    "WordProposalKind",
    "WordProposalRecord",
    "WordProposalStatus",
    "WordProposalTargetBlock",
    "WorktreeStatus",
    "WorktreeTask",
]
