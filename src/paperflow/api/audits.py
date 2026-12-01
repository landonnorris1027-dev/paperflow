"""Read stored audit history in the bound workspace."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import ValidationError

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.core.models import PapilotEvidenceItem, PapilotEvidenceSelection
from paperflow.engines.audit import read_slot_audits
from paperflow.engines.outline import _atomic_write_text


def audits_router(binding: WorkspaceBinding, *, desktop_mode: bool = False) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["audits"])

    @router.get("/slots/{slot_id}/audits")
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

    @router.get("/slots/{slot_id}/audits/{audit_id}/cards")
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

    if desktop_mode:
        selection_path = binding.workspace / ".paperflow" / "papilot-evidence.json"
        lock = threading.Lock()

        def load_selection(path: Path) -> PapilotEvidenceSelection:
            if path.resolve() != path:
                raise ApiError("ERR_PAPILOT_EVIDENCE_PATH", "Invalid evidence selection path.")
            if not path.exists():
                return PapilotEvidenceSelection()
            try:
                content = path.read_text(encoding="utf-8")
                return PapilotEvidenceSelection.model_validate_json(content)
            except (OSError, ValidationError) as exc:
                raise ApiError("ERR_PAPILOT_EVIDENCE", "Evidence selection is unreadable.") from exc

        @router.get("/papilot/evidence")
        def evidence() -> dict[str, object]:
            return {"ok": True, **load_selection(selection_path).model_dump(mode="json")}

        @router.put("/papilot/evidence/{slot_id}/{audit_id}/{card_id}")
        def select_evidence(slot_id: str, audit_id: UUID, card_id: UUID) -> dict[str, object]:
            snapshot = read_slot_audits(binding.workspace, slot_id, audit_id=str(audit_id))
            audit = snapshot.audits[0]
            selected = None
            card_rows = audit.get("cards")
            for row in card_rows if isinstance(card_rows, list) else []:
                if isinstance(row, dict) and str(row.get("card_id")) == str(card_id):
                    selected = row
                    break
            quote = selected.get("quote_match") if selected else None
            if not isinstance(quote, dict) or quote.get("verified") is not True or not selected:
                raise ApiError(
                    "ERR_PAPILOT_EVIDENCE", "Choose a literature card with a verified PDF excerpt.",
                )
            item = PapilotEvidenceItem.model_validate({
                "slot_id": slot_id, "audit_id": audit_id, "card_id": card_id,
                "content_hash": audit["content_hash"], "citation": quote["cite_key"],
                "page": quote["physical_page"], "pdf_sha256": quote["pdf_sha256"],
                "excerpt": quote["matched_pdf_excerpt"], "claim": selected["claim_text"],
                "judgment": selected["claim_judgment"],
            })
            with lock:
                current = load_selection(selection_path)
                items = [entry for entry in current.items if entry.card_id != card_id]
                if len(items) >= 50:
                    raise ApiError("ERR_PAPILOT_EVIDENCE", "Evidence selection is full.")
                updated = PapilotEvidenceSelection(items=[*items, item])
                _atomic_write_text(selection_path, updated.model_dump_json(indent=2), force=True)
            return {"ok": True}

        @router.delete("/papilot/evidence/{card_id}")
        def remove_evidence(card_id: UUID) -> dict[str, object]:
            with lock:
                current = load_selection(selection_path)
                updated = PapilotEvidenceSelection(
                    items=[item for item in current.items if item.card_id != card_id],
                )
                _atomic_write_text(selection_path, updated.model_dump_json(indent=2), force=True)
            return {"ok": True}

    return router
