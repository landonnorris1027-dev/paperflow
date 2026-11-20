# JSON Schemas

These files are generated from the Pydantic v2 models in
`src/paperflow/core/models.py`. Do not edit them by hand.

```powershell
uv run python scripts/export_schemas.py
uv run pytest -q tests/test_schemas.py
```

`evidence_card_input.schema.json` is the discriminated union accepted by the
future `emit_evidence_card` MCP tool (`basis_type` selects exactly one of the
literature, artifact or synthesis input shapes). The other files describe the
logical rows stored in SQLite.
