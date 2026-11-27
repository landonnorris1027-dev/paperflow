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



def test_evidence_card_contract_exposes_basis_constraints() -> None:
    documents = schema_documents()
    card_input = documents["evidence_card_input"]
    for basis in ("literature", "artifact", "synthesis"):
        reference = card_input["discriminator"]["mapping"][basis].rsplit("/", 1)[-1]
        properties = card_input["$defs"][reference]["properties"]
        if basis == "synthesis":
            assert properties["status"]["const"] == "orange"
            assert properties["error_category"]["const"] == "synthesis_risk"
        else:
            assert set(properties["status"]["enum"]) == {"green", "yellow", "red"}
            assert "synthesis_risk" not in properties["error_category"]["enum"]

    record_branches = documents["evidence_card_record"]["oneOf"]
    by_basis = {branch["properties"]["basis_type"]["const"]: branch for branch in record_branches}
    assert by_basis["literature"]["required"] == ["quote_match"]
    assert by_basis["artifact"]["required"] == ["artifact_ref"]
    assert by_basis["synthesis"]["required"] == ["synthesis_target"]
    assert by_basis["synthesis"]["properties"]["quote_match"]["type"] == "null"
