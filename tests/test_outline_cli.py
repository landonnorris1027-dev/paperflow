from __future__ import annotations

import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from paperflow.cli import app

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "e1"
runner = CliRunner()


def prepare(workspace: Path) -> None:
    shutil.copytree(FIXTURE, workspace, dirs_exist_ok=True)


def write_english_body(workspace: Path, words: int) -> None:
    path = workspace / "draft_md" / "draft.md"
    text = path.read_text(encoding="utf-8")
    path.write_text(
        text.replace(
            "The measured effect was stable across the primary window [@alpha2020].",
            " ".join(f"word{i}" for i in range(words)),
        ),
        encoding="utf-8",
        newline="\n",
    )


def test_cli_baseline_then_compile_json(workspace: Path) -> None:
    prepare(workspace)
    baseline = runner.invoke(
        app,
        ["outline", "baseline", "--workspace", str(workspace), "--json"],
    )
    assert baseline.exit_code == 0, baseline.output
    payload = json.loads(baseline.output)
    assert payload["ok"] is True
    assert (workspace / ".paperflow" / "outline_baseline.json").is_file()

    compiled = runner.invoke(
        app,
        ["outline", "compile", "--workspace", str(workspace), "--json"],
    )
    assert compiled.exit_code == 0, compiled.output
    result = json.loads(compiled.output)
    assert result["ok"] is True
    assert result["slot_count"] == 2
    assert {slot["slot_id"] for slot in result["slots"]} == {
        "english_slot",
        "chinese_slot",
    }
    assert result["slots"][0]["content_hash"]
    assert result["protected_text_sha256"]


def test_cli_compile_requires_baseline(workspace: Path) -> None:
    prepare(workspace)
    compiled = runner.invoke(
        app,
        ["outline", "compile", "--workspace", str(workspace), "--json"],
    )

    assert compiled.exit_code == 1
    result = json.loads(compiled.output)
    assert result["ok"] is False
    assert result["error_code"] == "ERR_OUTLINE_BASELINE_MISSING"


def test_cli_compile_rejects_281_english_words(workspace: Path) -> None:
    prepare(workspace)
    baseline = runner.invoke(
        app,
        ["outline", "baseline", "--workspace", str(workspace)],
    )
    assert baseline.exit_code == 0, baseline.output
    write_english_body(workspace, 281)

    compiled = runner.invoke(
        app,
        ["outline", "compile", "--workspace", str(workspace), "--json"],
    )

    assert compiled.exit_code == 1
    result = json.loads(compiled.output)
    assert result["ok"] is False
    assert result["error_code"] == "ERR_SLOT_BUDGET_EXCEEDED"
    assert result["details"]["slots"][0]["slot_id"] == "english_slot"
    assert result["details"]["slots"][0]["count"] == 281


def test_cli_baseline_refresh_requires_force(workspace: Path) -> None:
    prepare(workspace)
    first = runner.invoke(
        app,
        ["outline", "baseline", "--workspace", str(workspace)],
    )
    assert first.exit_code == 0, first.output

    second = runner.invoke(
        app,
        ["outline", "baseline", "--workspace", str(workspace), "--json"],
    )
    assert second.exit_code == 1
    result = json.loads(second.output)
    assert result["error_code"] == "ERR_OUTLINE_BASELINE_EXISTS"

    refreshed = runner.invoke(
        app,
        [
            "outline",
            "baseline",
            "--workspace",
            str(workspace),
            "--force",
            "--json",
        ],
    )
    assert refreshed.exit_code == 0, refreshed.output
    assert json.loads(refreshed.output)["ok"] is True
