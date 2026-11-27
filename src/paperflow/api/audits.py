"""Read stored audit history in the bound workspace."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query

from paperflow.api.binding import WorkspaceBinding
from paperflow.engines.audit import read_slot_audits


def audits_router(binding: WorkspaceBinding) -> APIRouter:
    router = APIRouter(prefix="/api/slots", tags=["audits"])

    @router.get("/{slot_id}/audits")
    def audits(
        slot_id: str,
        content_hash: Annotated[str | None, Query(pattern=r"^[0-9a-f]{64}$")] = None,
    ) -> dict[str, object]:
        snapshot = read_slot_audits(
            binding.workspace, slot_id, content_hash, include_cards=False
        )
        return {
            "ok": True,
            "slot_id": snapshot.slot_id,
            "current_content_hash": snapshot.current_content_hash,
            "body_error": snapshot.body_error,
            "audits": snapshot.audits,
        }

    @router.get("/{slot_id}/audits/{audit_id}/cards")
    def cards(slot_id: str, audit_id: UUID) -> dict[str, object]:
        snapshot = read_slot_audits(binding.workspace, slot_id, audit_id=str(audit_id))
        audit = snapshot.audits[0]
        return {
            "ok": True,
            "slot_id": snapshot.slot_id,
            "current_content_hash": snapshot.current_content_hash,
            "body_error": snapshot.body_error,
            "cards": audit.pop("cards"),
            "audit": audit,
        }

    return router
