from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from paperflow.cli import app
from paperflow.core.db import init_workspace
from paperflow.engines.assets import register_results_manifest
from paperflow.engines.outline import read_slot_body

C1_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "c1"
REPO = Path(__file__).resolve().parents[1]
STAT_METHOD = "OLS monthly composite (n=240, p<0.001)"
runner = CliRunner()


def prepare(workspace: Path, *, lock: bool = True) -> None:
    init_workspace(workspace)
    shutil.copytree(C1_FIXTURE / "artifacts", workspace / "artifacts", dirs_exist_ok=True)
    if lock:
        register_results_manifest(workspace)


def artifact_card(workspace: Path, *, claimed_unit: str = "dimensionless") -> dict[str, Any]:
    return {
        "slot_id": "results_1",
        "content_hash": read_slot_body(workspace, "results_1").content_hash,
        "basis_type": "artifact",
        "status": "green",
        "error_category": "none",
        "claim_text": f"The temperature R2 was 0.68 dimensionless, {STAT_METHOD}.",
        "claim_judgment": {
            "supports_claim": True,
            "reasoning": "The locked manifest reports the same value and aggregation.",
        },
        "artifact_input": {
            "asset_id": "tbl_threshold_metrics",
            "metric_key": "temp_r2_monthly",
            "claimed_value": 0.68,
            "claimed_unit": claimed_unit,
            "claimed_stat_method": STAT_METHOD,
        },
    }


def test_cli_assets_register_and_show(workspace: Path) -> None:
    prepare(workspace, lock=False)

    registered = runner.invoke(
        app, ["assets", "register", "--workspace", str(workspace)]
    )
    assert registered.exit_code == 0, registered.output
    assert "registered and locked" in registered.output
    assert "Assets: 1" in registered.output
    assert "Metrics: 4" in registered.output

    again = runner.invoke(app, ["assets", "register", "--workspace", str(workspace)])
    assert again.exit_code == 0, again.output
    assert "already registered" in again.output

    shown = runner.invoke(
        app,
        [
            "assets",
            "show",
            "--workspace",
            str(workspace),
            "--query",
            "monthly composite temperature",
            "--json",
        ],
    )
    assert shown.exit_code == 0, shown.output
    payload = json.loads(shown.output)
    assert payload["ok"] is True
    assert payload["manifest_locked"] is True
    metrics = {
        metric["metric_key"]: metric
        for asset in payload["assets"]
        for metric in asset["metrics"]
    }
    assert metrics["temp_r2_monthly"]["value"] == 0.68
    assert metrics["temp_r2_monthly"]["stat_method"] == STAT_METHOD

    missing = runner.invoke(
        app,
        ["assets", "show", "--workspace", str(workspace), "--asset-id", "missing"],
    )
    assert missing.exit_code == 1
    assert "not present" in missing.output


def test_cli_assets_register_rejects_drift_without_force(workspace: Path) -> None:
    prepare(workspace)
    path = workspace / "artifacts" / "results_manifest.json"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace('"value": 0.68', '"value": 0.69'),
        encoding="utf-8",
        newline="\n",
    )

    denied = runner.invoke(app, ["assets", "register", "--workspace", str(workspace)])
    assert denied.exit_code == 1
    assert "already locked" in denied.output

    forced = runner.invoke(
        app, ["assets", "register", "--workspace", str(workspace), "--force"]
    )
    assert forced.exit_code == 0, forced.output
    assert "re-locked" in forced.output


def test_cli_refs_card_accepts_artifact_and_rejects_wrong_unit(
    workspace: Path,
) -> None:
    prepare(workspace)
    (workspace / "prewrite" / "outline.yaml").write_text(
        "version: 1\nslots:\n  results_1: {}\n", encoding="utf-8"
    )
    (workspace / "draft_md" / "draft.md").write_text(
        "<!-- SLOT_START: results_1 -->\n"
        f"The temperature R2 was 0.68 dimensionless, {STAT_METHOD}.\n"
        "<!-- SLOT_END: results_1 -->\n",
        encoding="utf-8",
    )
    card_path = workspace / "card.json"
    card_path.write_text(
        json.dumps(artifact_card(workspace), ensure_ascii=False),
        encoding="utf-8",
        newline="\n",
    )

    accepted = runner.invoke(
        app,
        [
            "refs",
            "card",
            "--card-file",
            str(card_path),
            "--workspace",
            str(workspace),
        ],
    )
    assert accepted.exit_code == 0, accepted.output
    payload = json.loads(accepted.output)
    assert payload["ok"] is True
    assert payload["basis_type"] == "artifact"
    assert payload["artifact_ref"]["manifest_value"] == 0.68
    assert payload["artifact_ref"]["claimed_unit"] == "dimensionless"

    card_path.write_text(
        json.dumps(artifact_card(workspace, claimed_unit="percent"), ensure_ascii=False),
        encoding="utf-8",
        newline="\n",
    )
    rejected = runner.invoke(
        app,
        [
            "refs",
            "card",
            "--card-file",
            str(card_path),
            "--workspace",
            str(workspace),
        ],
    )
    assert rejected.exit_code == 1
    rejected_payload = json.loads(rejected.output)
    assert rejected_payload["ok"] is False
    assert rejected_payload["error_code"] == "ERR_ARTIFACT_VALUE_CONFLICT"
    assert rejected_payload["conflict_fields"] == ["claimed_unit"]


def test_real_process_assets_register_uses_unicode_workspace(workspace: Path) -> None:
    prepare(workspace, lock=False)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "paperflow",
            "assets",
            "register",
            "--workspace",
            str(workspace),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "registered and locked" in completed.stdout
    assert "Assets: 1" in completed.stdout
    assert "Metrics: 4" in completed.stdout
