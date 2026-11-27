# JSON Schemas

These files are generated from the Pydantic v2 models in
`src/paperflow/core/models.py`. Do not edit them by hand.

```powershell
uv run python scripts/export_schemas.py
uv run pytest -q tests/test_schemas.py
```

`evidence_card_input.schema.json` is the discriminated union accepted by the
`emit_evidence_card` MCP tool (`basis_type` selects exactly one of the
literature, artifact or synthesis input shapes). `results_manifest.schema.json`
describes the locked `artifacts/results_manifest.json` experiment facts.
`outline_baseline.schema.json` describes the human-approved E1 protected-text
baseline.
`agent_runtime.schema.json` describes the E2 local Agent CLI configuration in
`.paperflow/runtime.yaml`.
`migration_report.schema.json` describes the F1 Markdown-to-LaTeX migration and
Papilot handoff report.
`word_export_baseline.schema.json` describes the D1 DOCX export baseline.
`word_proposal.schema.json` describes a D2 imported comment/revision proposal.
The eight `rebuttal_*.schema.json` files describe R1 round creation and records,
anchor inputs and records, item creation and updates, stored items, and
versioned history snapshots.
`rebuttal_diff_report.schema.json` describes an R2 build, its pinned commits,
tool and compile logs, artifact fingerprints, and revised-source input map.
The four `rebuttal_location_*.schema.json` and `rebuttal_letter_export.schema.json`
files describe R3 location refresh records, human confirmations, and versioned
rebuttal letter exports.
The other files describe logical rows stored in SQLite or workspace configuration.
