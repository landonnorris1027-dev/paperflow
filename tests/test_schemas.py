from __future__ import annotations

import json

from paperflow.core.schemas import SCHEMA_DIRECTORY, render_schema, schema_documents


def test_checked_in_schemas_match_models_exactly() -> None:
    for name, document in schema_documents().items():
        path = SCHEMA_DIRECTORY / f"{name}.schema.json"
        assert path.is_file(), f"missing schema file: {path}"
        assert path.read_text(encoding="utf-8") == render_schema(name)
        assert json.loads(path.read_text(encoding="utf-8")) == document


def test_evidence_card_input_schema_has_discriminator() -> None:
    document = schema_documents()["evidence_card_input"]

    assert document["discriminator"]["propertyName"] == "basis_type"
    assert set(document["discriminator"]["mapping"]) == {"literature", "artifact", "synthesis"}
    assert document["$schema"] == "https://json-schema.org/draft/2020-12/schema"


def test_schemas_are_utf8_json_without_ascii_escaping() -> None:
    path = SCHEMA_DIRECTORY / "reference_meta.schema.json"
    raw = path.read_text(encoding="utf-8")
    assert "\\u" not in raw
    assert json.loads(raw)["type"] == "object"
