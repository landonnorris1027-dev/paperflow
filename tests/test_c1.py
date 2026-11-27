from __future__ import annotations

import json
import shutil
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from paperflow.core.db import connect_database, init_workspace
from paperflow.engines.assets import (
    META_PATH,
    META_SHA256,
    AssetError,
    get_asset_facts,
    load_locked_manifest,
    register_results_manifest,
)
from paperflow.engines.outline import read_slot_body
from paperflow.engines.verifier import emit_evidence_card

C1_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "c1"
STAT_METHOD = "OLS monthly composite (n=240, p<0.001)"


def prepare(workspace: Path, *, lock: bool = True) -> None:
    init_workspace(workspace)
    shutil.copytree(C1_FIXTURE / "artifacts", workspace / "artifacts", dirs_exist_ok=True)
    (workspace / "prewrite" / "outline.yaml").write_text(
        "version: 1\nslots:\n  results_1: {}\n", encoding="utf-8"
    )
    (workspace / "draft_md" / "draft.md").write_text(
        "<!-- SLOT_START: results_1 -->\n"
        f"Table: temperature R2, {STAT_METHOD}.\n"
        "| metric | dimensionless |\n"
        "| --- | --- |\n"
        "| temperature R2 | 0.68 |\n"
        f"The monthly composite temperature R2 was 0.68006 dimensionless, {STAT_METHOD}.\n"
        "The monthly precipitation result was 12mg (monthly mean).\n"
        "The result was 0 mm (mean bias).\n"
        "<!-- SLOT_END: results_1 -->\n",
        encoding="utf-8",
    )
    if lock:
        register_results_manifest(workspace)


def artifact_card(
    workspace: Path,
    *,
    asset_id: str = "tbl_threshold_metrics",
    metric_key: str = "temp_r2_monthly",
    claimed_value: float = 0.68,
    claimed_unit: str = "dimensionless",
    claimed_stat_method: str = STAT_METHOD,
    claim_text: str = (
        f"Table: temperature R2, {STAT_METHOD}.\n"
        "| metric | dimensionless |\n"
        "| --- | --- |\n"
        "| temperature R2 | 0.68 |"
    ),
    slot: str = "results_1",
) -> dict[str, Any]:
    return {
        "slot_id": slot,
        "content_hash": read_slot_body(workspace, slot).content_hash,
        "basis_type": "artifact",
        "status": "green",
        "error_category": "none",
        "claim_text": claim_text,
        "claim_judgment": {
            "supports_claim": True,
            "reasoning": "The locked manifest reports the same value and aggregation.",
        },
        "artifact_input": {
            "asset_id": asset_id,
            "metric_key": metric_key,
            "claimed_value": claimed_value,
            "claimed_unit": claimed_unit,
            "claimed_stat_method": claimed_stat_method,
        },
    }


def test_register_locks_manifest_and_is_idempotent(workspace: Path) -> None:
    prepare(workspace, lock=False)

    first = register_results_manifest(workspace)
    assert first.asset_count == 1
    assert first.metric_count == 4
    assert first.already_locked is False
    assert first.relocked is False
    assert first.manifest_path == "artifacts/results_manifest.json"
    assert len(first.manifest_sha256) == 64

    second = register_results_manifest(workspace)
    assert second.already_locked is True
    assert second.manifest_sha256 == first.manifest_sha256

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        rows = {
            str(row["key"]): str(row["value"])
            for row in connection.execute(
                "SELECT key, value FROM system_meta WHERE key IN (?, ?)",
                (META_PATH, META_SHA256),
            )
        }
    assert rows[META_PATH] == "artifacts/results_manifest.json"
    assert rows[META_SHA256] == first.manifest_sha256


def test_changed_manifest_is_rejected_then_can_be_force_relocked(workspace: Path) -> None:
    prepare(workspace)
    path = workspace / "artifacts" / "results_manifest.json"
    original = path.read_text(encoding="utf-8")
    path.write_text(
        original.replace('"value": 0.68', '"value": 0.69'),
        encoding="utf-8",
        newline="\n",
    )

    with pytest.raises(AssetError) as locked:
        register_results_manifest(workspace)
    assert locked.value.code == "ERR_MANIFEST_ALREADY_LOCKED"

    with pytest.raises(AssetError) as changed:
        load_locked_manifest(workspace)
    assert changed.value.code == "ERR_MANIFEST_CHANGED"

    denied = emit_evidence_card(workspace, artifact_card(workspace))
    assert denied.ok is False
    assert denied.error_code == "ERR_MANIFEST_CHANGED"

    forced = register_results_manifest(workspace, force=True)
    assert forced.relocked is True
    locked_again = load_locked_manifest(workspace)
    assert locked_again.manifest_sha256 == forced.manifest_sha256


def test_get_asset_facts_by_id_and_query_return_same_metric(workspace: Path) -> None:
    prepare(workspace)

    by_id = get_asset_facts(workspace, asset_id="tbl_threshold_metrics")
    by_query = get_asset_facts(workspace, query="monthly composite temperature")
    by_metric = get_asset_facts(workspace, query="temp_r2_monthly")
    assert by_id.manifest_locked is True
    assert len(by_id.assets) == 1
    assert len(by_query.assets) == 1
    assert len(by_metric.assets) == 1

    id_metrics = {metric["metric_key"]: metric for metric in by_id.assets[0]["metrics"]}
    query_metrics = {
        metric["metric_key"]: metric for metric in by_query.assets[0]["metrics"]
    }
    metric_metrics = {
        metric["metric_key"]: metric for metric in by_metric.assets[0]["metrics"]
    }
    assert id_metrics["temp_r2_monthly"] == query_metrics["temp_r2_monthly"]
    assert id_metrics["temp_r2_monthly"] == metric_metrics["temp_r2_monthly"]
    assert id_metrics["temp_r2_monthly"]["value"] == 0.68
    assert id_metrics["temp_r2_monthly"]["unit"] == "dimensionless"
    assert id_metrics["temp_r2_monthly"]["stat_method"] == STAT_METHOD

    missing = get_asset_facts(workspace, query="not a real metric")
    assert missing.assets == []

    with pytest.raises(AssetError) as not_found:
        get_asset_facts(workspace, asset_id="missing_asset")
    assert not_found.value.code == "ERR_ASSET_NOT_FOUND"


def test_get_asset_facts_requires_a_lock(workspace: Path) -> None:
    prepare(workspace, lock=False)
    with pytest.raises(AssetError) as error:
        get_asset_facts(workspace, asset_id="tbl_threshold_metrics")
    assert error.value.code == "ERR_MANIFEST_NOT_LOCKED"


def test_manifest_validation_rejects_duplicate_assets_and_bad_json(workspace: Path) -> None:
    prepare(workspace, lock=False)
    path = workspace / "artifacts" / "results_manifest.json"
    duplicate = {
        "version": 1,
        "assets": [
            {"asset_id": "same", "source_file": "a.csv", "metrics": []},
            {"asset_id": "same", "source_file": "b.csv", "metrics": []},
        ],
    }
    path.write_text(json.dumps(duplicate), encoding="utf-8", newline="\n")

    with pytest.raises(AssetError) as invalid:
        register_results_manifest(workspace)
    assert invalid.value.code == "ERR_MANIFEST_INVALID"
    assert "unique" in invalid.value.message

    path.write_text("{", encoding="utf-8", newline="\n")
    with pytest.raises(AssetError) as malformed:
        register_results_manifest(workspace)
    assert malformed.value.code == "ERR_MANIFEST_INVALID"

    outside = workspace.parent / "outside-manifest.json"
    outside.write_text("{}", encoding="utf-8", newline="\n")
    with pytest.raises(AssetError) as escaped:
        register_results_manifest(workspace, outside)
    assert escaped.value.code == "ERR_MANIFEST_OUTSIDE"


def test_manifest_hash_ignores_line_endings(workspace: Path) -> None:
    prepare(workspace)
    path = workspace / "artifacts" / "results_manifest.json"
    text = path.read_text(encoding="utf-8")
    path.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))

    locked = load_locked_manifest(workspace)
    assert locked.manifest.assets[0].asset_id == "tbl_threshold_metrics"
    assert register_results_manifest(workspace).already_locked is True


def test_register_supports_an_alternate_in_workspace_path(workspace: Path) -> None:
    prepare(workspace, lock=False)
    alternate = workspace / "artifacts" / "alternate_manifest.json"
    shutil.copyfile(
        C1_FIXTURE / "artifacts" / "results_manifest.json",
        alternate,
    )

    registration = register_results_manifest(workspace, alternate)
    assert registration.manifest_path == "artifacts/alternate_manifest.json"
    loaded = load_locked_manifest(workspace)
    assert loaded.relative_path == "artifacts/alternate_manifest.json"
    assert get_asset_facts(workspace, asset_id="tbl_threshold_metrics").assets


def test_force_repairs_incomplete_lock_metadata(workspace: Path) -> None:
    prepare(workspace)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        connection.execute(
            "DELETE FROM system_meta WHERE key IN (?, ?)",
            (META_PATH, META_SHA256),
        )
        connection.execute(
            "INSERT INTO system_meta(key, value) VALUES (?, ?)",
            (META_PATH, "artifacts/results_manifest.json"),
        )

    with pytest.raises(AssetError) as corrupt:
        load_locked_manifest(workspace)
    assert corrupt.value.code == "ERR_MANIFEST_LOCK_CORRUPT"

    with pytest.raises(AssetError) as denied:
        register_results_manifest(workspace)
    assert denied.value.code == "ERR_MANIFEST_LOCK_CORRUPT"

    repaired = register_results_manifest(workspace, force=True)
    assert repaired.relocked is True
    assert load_locked_manifest(workspace).manifest.assets


def test_artifact_card_persists_claimed_and_manifest_values(workspace: Path) -> None:
    prepare(workspace)
    result = emit_evidence_card(workspace, artifact_card(workspace))

    assert result.ok is True
    assert result.basis_type == "artifact"
    assert result.status == "green"
    assert result.artifact_ref is not None
    assert result.artifact_ref.manifest_value == 0.68
    assert result.artifact_ref.claimed_value == 0.68
    assert result.artifact_ref.manifest_unit == "dimensionless"
    assert result.artifact_ref.source_file == "artifacts/threshold_summary.csv"
    assert result.to_dict()["artifact_ref"]["verified"] is True

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        card = connection.execute(
            "SELECT basis_type, status, quote_match_json, artifact_ref_json, "
            "synthesis_target_json FROM evidence_cards WHERE card_id = ?",
            (str(result.card_id),),
        ).fetchone()
        audit = connection.execute(
            "SELECT total_cards, green_count, orange_count FROM slot_audits "
            "WHERE audit_id = ?",
            (str(result.audit_id),),
        ).fetchone()
    assert card is not None
    assert card["basis_type"] == "artifact"
    assert card["status"] == "green"
    assert card["quote_match_json"] is None
    assert card["synthesis_target_json"] is None
    artifact_ref = json.loads(card["artifact_ref_json"])
    assert artifact_ref["manifest_value"] == 0.68
    assert artifact_ref["claimed_stat_method"] == STAT_METHOD
    assert artifact_ref["source_file"] == "artifacts/threshold_summary.csv"
    assert audit is not None
    assert int(audit["total_cards"]) == 1
    assert int(audit["green_count"]) == 1


def test_artifact_card_rejects_same_value_with_wrong_unit_or_stat_method(
    workspace: Path,
) -> None:
    prepare(workspace)

    wrong_unit = emit_evidence_card(
        workspace,
        artifact_card(workspace, claimed_unit="percent"),
    )
    assert wrong_unit.ok is False
    assert wrong_unit.error_code == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert wrong_unit.conflict_fields == ("claimed_unit",)

    wrong_stat = emit_evidence_card(
        workspace,
        artifact_card(workspace, claimed_stat_method="annual mean"),
    )
    assert wrong_stat.ok is False
    assert wrong_stat.error_code == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert wrong_stat.conflict_fields == ("claimed_stat_method",)

    wrong_value = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            claimed_value=0.69,
            claim_text="The monthly composite temperature R2 was 0.69.",
        ),
    )
    assert wrong_value.ok is False
    assert wrong_value.error_code == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert wrong_value.conflict_fields == ("claimed_value",)

    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        count = connection.execute(
            "SELECT count(*) FROM evidence_cards WHERE basis_type = 'artifact'"
        ).fetchone()
    assert count is not None and int(count[0]) == 0


def test_artifact_card_regression_12mg_monthly_mean(workspace: Path) -> None:
    prepare(workspace)
    correct = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            metric_key="precip_mean_monthly",
            claimed_value=12,
            claimed_unit="mg",
            claimed_stat_method="monthly mean",
            claim_text="The monthly precipitation result was 12mg (monthly mean).",
        ),
    )
    assert correct.ok is True

    wrong_unit = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            metric_key="precip_mean_monthly",
            claimed_value=12,
            claimed_unit="g",
            claimed_stat_method="monthly mean",
            claim_text="The monthly precipitation mean was 12 g.",
        ),
    )
    assert wrong_unit.ok is False
    assert wrong_unit.error_code == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert wrong_unit.conflict_fields == ("claimed_unit",)

    wrong_stat = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            metric_key="precip_mean_monthly",
            claimed_value=12,
            claimed_unit="mg",
            claimed_stat_method="annual mean",
            claim_text="The monthly precipitation result was 12mg (monthly mean).",
        ),
    )
    assert wrong_stat.ok is False
    assert wrong_stat.error_code == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert wrong_stat.conflict_fields == ("claimed_stat_method",)

    wrong_value = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            metric_key="precip_mean_monthly",
            claimed_value=13,
            claimed_unit="mg",
            claimed_stat_method="monthly mean",
            claim_text="The monthly precipitation mean was 13 mg.",
        ),
    )
    assert wrong_value.ok is False
    assert wrong_value.error_code == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert wrong_value.conflict_fields == ("claimed_value",)


def test_artifact_card_requires_the_claim_text_to_declare_the_value(
    workspace: Path,
) -> None:
    prepare(workspace)
    result = emit_evidence_card(
        workspace,
        artifact_card(workspace, claim_text="The monthly composite temperature was high."),
    )
    assert result.ok is False
    assert result.error_code == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert result.conflict_fields == ("claim_text.claimed_value",)


def test_artifact_tolerance_boundary_and_zero_rule(workspace: Path) -> None:
    prepare(workspace)

    inside = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            claimed_value=0.68006,
            claim_text=(
                f"The monthly composite temperature R2 was 0.68006 dimensionless, {STAT_METHOD}."
            ),
        ),
    )
    assert inside.ok is True

    outside = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            claimed_value=0.68007,
            claim_text="The monthly composite temperature R2 was 0.68007.",
        ),
    )
    assert outside.ok is False
    assert outside.conflict_fields == ("claimed_value",)

    zero = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            metric_key="bias_zero",
            claimed_value=0,
            claimed_unit="mm",
            claimed_stat_method="mean bias",
            claim_text="The result was 0 mm (mean bias).",
        ),
    )
    assert zero.ok is True

    nonzero = emit_evidence_card(
        workspace,
        artifact_card(
            workspace,
            metric_key="bias_zero",
            claimed_value=0.0001,
            claimed_unit="mm",
            claimed_stat_method="mean bias",
            claim_text="The mean bias was 0.0001 mm.",
        ),
    )
    assert nonzero.ok is False
    assert nonzero.conflict_fields == ("claimed_value",)


def test_artifact_card_rejects_unknown_asset_and_metric(workspace: Path) -> None:
    prepare(workspace)

    missing_asset = emit_evidence_card(
        workspace,
        artifact_card(workspace, asset_id="missing_asset"),
    )
    assert missing_asset.ok is False
    assert missing_asset.error_code == "ERR_ASSET_NOT_FOUND"

    missing_metric = emit_evidence_card(
        workspace,
        artifact_card(workspace, metric_key="missing_metric"),
    )
    assert missing_metric.ok is False
    assert missing_metric.error_code == "ERR_METRIC_NOT_FOUND"
