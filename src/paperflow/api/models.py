"""HTTP response models for the W1 read-only workbench API.

These models are view contracts only.  They are not persisted and therefore do
not appear under ``schemas/``; every value is derived from the existing engine
entry points at request time.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

SlotStatus = Literal["ok", "missing", "error", "unavailable"]
BaselineStatus = Literal["match", "mismatch", "missing", "unavailable"]


class BaselineApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    confirm: str | None = None
    force: StrictBool = False
    draft_file: str | None = None
    protected_text_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class ErrorDetail(BaseModel):
    """The common error envelope shared by every API response."""

    error_code: str
    message: str
    hint: str = ""
    details: dict[str, object] | None = None


class HealthResponse(BaseModel):
    ok: Literal[True] = True
    name: str = "paperflow"
    version: str
    workspace: str
    mode: str = "workbench"
    capabilities: dict[str, bool] = Field(default_factory=dict)
    read_only: Literal[True] = True
    uptime_seconds: float
    degraded: bool = False
    warnings: list[str] = Field(default_factory=list)
    build_id: str = "dev"
    git_commit: str | None = None
    git_branch: str | None = None
    product_snapshot_sha256: str | None = None
    product_file_count: int | None = None
    built_at_utc: str | None = None
    identity_source: str = "development"


class DatabaseSnapshot(BaseModel):
    status: SlotStatus
    exists: bool
    path: str
    schema_version: str | None = None
    embedding_model: str | None = None
    embedding_dim: int | None = None
    journal_mode: str | None = None
    integrity: str | None = None
    tables: list[str] = Field(default_factory=list)
    error: ErrorDetail | None = None


class BaselineSnapshot(BaseModel):
    status: BaselineStatus
    exists: bool
    path: str
    protected_text_sha256: str | None = None
    approved_protected_text_sha256: str | None = None
    reason: str = ""


class OutlineSnapshot(BaseModel):
    status: SlotStatus
    exists: bool
    path: str
    draft_file: str | None = None
    slot_count: int = 0
    baseline: BaselineSnapshot
    error: ErrorDetail | None = None


class WorkspaceSnapshot(BaseModel):
    ok: Literal[True] = True
    name: str
    path: str
    initialized: bool
    document_available: bool = False
    database: DatabaseSnapshot
    outline: OutlineSnapshot
    warnings: list[str] = Field(default_factory=list)


class SlotSnapshot(BaseModel):
    slot_id: str
    language: str
    unit: str | None = None
    count: int | None = None
    budget: int | None = None
    limit: int | None = None
    content_hash: str | None = None
    topic_sentence: str = ""
    closing_bridge: str = ""
    allowed_refs: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    citations_outside_allowed_refs: list[str] = Field(default_factory=list)
    body: str | None = None
    fence_ok: bool
    error: ErrorDetail | None = None


class SlotsResponse(BaseModel):
    ok: Literal[True] = True
    slots: list[SlotSnapshot] = Field(default_factory=list)
    outline_status: SlotStatus
    outline_error: ErrorDetail | None = None


class SlotResponse(BaseModel):
    ok: Literal[True] = True
    slot: SlotSnapshot


__all__ = [
    "BaselineSnapshot",
    "DatabaseSnapshot",
    "ErrorDetail",
    "HealthResponse",
    "OutlineSnapshot",
    "SlotResponse",
    "SlotSnapshot",
    "SlotsResponse",
    "WorkspaceSnapshot",
]
