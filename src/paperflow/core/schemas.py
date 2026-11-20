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
    EvidenceCardInput,
    EvidenceCardRecord,
    RefChunk,
    ReferenceMeta,
    RefPage,
    SlotAuditRecord,
)

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"
SCHEMA_DIRECTORY = Path(__file__).resolve().parents[3] / "schemas"

_MODELS: dict[str, type[BaseModel]] = {
    "reference_meta": ReferenceMeta,
    "ref_page": RefPage,
    "ref_chunk": RefChunk,
    "evidence_card_record": EvidenceCardRecord,
    "slot_audit_record": SlotAuditRecord,
}

_TITLES = {
    "reference_meta": "ReferenceMeta",
    "ref_page": "RefPage",
    "ref_chunk": "RefChunk",
    "evidence_card_input": "EvidenceCardInput",
    "evidence_card_record": "EvidenceCardRecord",
    "slot_audit_record": "SlotAuditRecord",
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
