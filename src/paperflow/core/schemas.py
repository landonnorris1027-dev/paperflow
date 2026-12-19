"""JSON Schema export for the models that form the public contract.

Run ``python scripts/export_schemas.py`` after changing a model.  The test suite
compares the generated documents byte-for-byte with ``schemas/`` so the checked
in contracts cannot silently drift.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter

from paperflow.core.models import (
    AgentPermissionPrompt,
    AgentPermissionReply,
    AgentRuntimeConfig,
    AgentTask,
    AgentTaskIdentity,
    AuditAnnotation,
    BlockDiffDocument,
    DesktopEvent,
    DoctorResponse,
    DocumentSection,
    EditorRecoveryDraft,
    EvidenceCardInput,
    EvidenceCardRecord,
    FigureRecord,
    MetricsTable,
    MigrationReport,
    ModelCatalog,
    OutlineBaseline,
    OutlineInput,
    PapilotEvidenceSelection,
    RebuttalAnchorInput,
    RebuttalAnchorRecord,
    RebuttalDiffReport,
    RebuttalDraftRecord,
    RebuttalItemHistory,
    RebuttalItemInput,
    RebuttalItemRecord,
    RebuttalItemUpdate,
    RebuttalLetterExportRecord,
    RebuttalLocationConfirmInput,
    RebuttalLocationRecord,
    RebuttalLocationRefreshResult,
    RebuttalRoundInput,
    RebuttalRoundRecord,
    RebuttalVersionPreview,
    RefChunk,
    ReferenceMeta,
    RefPage,
    ResultsManifest,
    ReviewAnnotation,
    SlotAuditRecord,
    SystemMetaEntry,
    TaskRetryRequest,
    WordExportBaseline,
    WordProposalRecord,
    WorktreeTask,
)

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
SCHEMA_DIRECTORY = Path(__file__).resolve().parents[3] / "schemas"

_MODELS: dict[str, type[BaseModel]] = {
    "reference_meta": ReferenceMeta,
    "ref_page": RefPage,
    "ref_chunk": RefChunk,
    "evidence_card_record": EvidenceCardRecord,
    "slot_audit_record": SlotAuditRecord,
    "system_meta_entry": SystemMetaEntry,
    "outline": OutlineInput,
    "outline_baseline": OutlineBaseline,
    "agent_runtime": AgentRuntimeConfig,
    "agent_task": AgentTask,
    "model_catalog": ModelCatalog,
    "task_retry": TaskRetryRequest,
    "agent_task_identity": AgentTaskIdentity,
    "audit_annotation": AuditAnnotation,
    "agent_permission_prompt": AgentPermissionPrompt,
    "agent_permission_reply": AgentPermissionReply,
    "block_diff_document": BlockDiffDocument,
    "document_section": DocumentSection,
    "editor_recovery_draft": EditorRecoveryDraft,
    "figure_record": FigureRecord,
    "metrics_table": MetricsTable,
    "papilot_evidence_selection": PapilotEvidenceSelection,
    "rebuttal_version_preview": RebuttalVersionPreview,
    "desktop_event": DesktopEvent,
    "doctor_response": DoctorResponse,
    "results_manifest": ResultsManifest,
    "migration_report": MigrationReport,
    "word_export_baseline": WordExportBaseline,
    "word_proposal": WordProposalRecord,
    "worktree_task": WorktreeTask,
    "review_annotation": ReviewAnnotation,
    "rebuttal_round_input": RebuttalRoundInput,
    "rebuttal_round_record": RebuttalRoundRecord,
    "rebuttal_anchor_input": RebuttalAnchorInput,
    "rebuttal_anchor_record": RebuttalAnchorRecord,
    "rebuttal_item_input": RebuttalItemInput,
    "rebuttal_item_update": RebuttalItemUpdate,
    "rebuttal_item_record": RebuttalItemRecord,
    "rebuttal_item_history": RebuttalItemHistory,
    "rebuttal_diff_report": RebuttalDiffReport,
    "rebuttal_draft_record": RebuttalDraftRecord,
    "rebuttal_location_record": RebuttalLocationRecord,
    "rebuttal_location_confirm_input": RebuttalLocationConfirmInput,
    "rebuttal_location_refresh_result": RebuttalLocationRefreshResult,
    "rebuttal_letter_export": RebuttalLetterExportRecord,
}

_TITLES = {
    "reference_meta": "ReferenceMeta",
    "ref_page": "RefPage",
    "ref_chunk": "RefChunk",
    "evidence_card_input": "EvidenceCardInput",
    "evidence_card_record": "EvidenceCardRecord",
    "slot_audit_record": "SlotAuditRecord",
    "system_meta_entry": "SystemMetaEntry",
    "outline": "OutlineInput",
    "outline_baseline": "OutlineBaseline",
    "agent_runtime": "AgentRuntimeConfig",
    "agent_task": "AgentTask",
    "model_catalog": "ModelCatalog",
    "task_retry": "TaskRetryRequest",
    "agent_task_identity": "AgentTaskIdentity",
    "audit_annotation": "AuditAnnotation",
    "agent_permission_prompt": "AgentPermissionPrompt",
    "agent_permission_reply": "AgentPermissionReply",
    "block_diff_document": "BlockDiffDocument",
    "document_section": "DocumentSection",
    "editor_recovery_draft": "EditorRecoveryDraft",
    "figure_record": "FigureRecord",
    "metrics_table": "MetricsTable",
    "papilot_evidence_selection": "PapilotEvidenceSelection",
    "rebuttal_version_preview": "RebuttalVersionPreview",
    "desktop_event": "DesktopEvent",
    "doctor_response": "DoctorResponse",
    "results_manifest": "ResultsManifest",
    "migration_report": "MigrationReport",
    "word_export_baseline": "WordExportBaseline",
    "word_proposal": "WordProposalRecord",
    "worktree_task": "WorktreeTask",
    "review_annotation": "ReviewAnnotation",
    "rebuttal_round_input": "RebuttalRoundInput",
    "rebuttal_round_record": "RebuttalRoundRecord",
    "rebuttal_anchor_input": "RebuttalAnchorInput",
    "rebuttal_anchor_record": "RebuttalAnchorRecord",
    "rebuttal_item_input": "RebuttalItemInput",
    "rebuttal_item_update": "RebuttalItemUpdate",
    "rebuttal_item_record": "RebuttalItemRecord",
    "rebuttal_item_history": "RebuttalItemHistory",
    "rebuttal_diff_report": "RebuttalDiffReport",
    "rebuttal_draft_record": "RebuttalDraftRecord",
    "rebuttal_location_record": "RebuttalLocationRecord",
    "rebuttal_location_confirm_input": "RebuttalLocationConfirmInput",
    "rebuttal_location_refresh_result": "RebuttalLocationRefreshResult",
    "rebuttal_letter_export": "RebuttalLetterExportRecord",
}


def _schema_document(name: str) -> dict[str, Any]:
    if name == "evidence_card_input":
        document = TypeAdapter(EvidenceCardInput).json_schema(mode="validation")
    else:
        document = _MODELS[name].model_json_schema(mode="validation")
    document["$schema"] = SCHEMA_DIALECT
    document["title"] = _TITLES[name]
    return document


def schema_documents() -> dict[str, dict[str, Any]]:
    return {name: _schema_document(name) for name in _TITLES}


def render_schema(name: str) -> str:
    document = _schema_document(name)
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def export_schemas(directory: Path = SCHEMA_DIRECTORY) -> list[Path]:
    directory.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in _TITLES:
        path = directory / f"{name}.schema.json"
        path.write_text(render_schema(name), encoding="utf-8", newline="\n")
        written.append(path)
    return written


__all__ = [
    "SCHEMA_DIRECTORY",
    "export_schemas",
    "render_schema",
    "schema_documents",
]
