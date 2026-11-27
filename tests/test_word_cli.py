from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from paperflow.cli import app
from paperflow.core.db import init_workspace

WORD_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "word"
REPO = Path(__file__).resolve().parents[1]
runner = CliRunner()


def _find_pandoc() -> Path | None:
    found = shutil.which("pandoc")
    if found is not None:
        return Path(found)
    candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Pandoc" / "pandoc.exe"
    return candidate if candidate.is_file() else None


PANDOC = _find_pandoc()
requires_pandoc = pytest.mark.skipif(
    PANDOC is None,
    reason="Pandoc is not installed or not on PATH.",
)


def pandoc_path() -> Path:
    assert PANDOC is not None
    return PANDOC


def prepare(workspace: Path) -> None:
    init_workspace(workspace)
    shutil.copytree(WORD_FIXTURE, workspace, dirs_exist_ok=True)


@requires_pandoc
def test_cli_word_export_json_and_default_paths(workspace: Path) -> None:
    prepare(workspace)
    result = runner.invoke(
        app,
        [
            "word",
            "export",
            "--workspace",
            str(workspace),
            "--pandoc",
            str(pandoc_path()),
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["pandoc_version"].startswith("pandoc ")
    assert Path(payload["docx_path"]).is_file()
    assert Path(payload["baseline_path"]).is_file()
    assert [slot["slot_id"] for slot in payload["slots"]] == [
        "results_a",
        "results_b",
    ]
    assert payload["protected_text_sha256"]

    baseline = json.loads(Path(payload["baseline_path"]).read_text(encoding="utf-8"))
    assert baseline["docx_path"] == "submissions/draft_advisor.docx"
    assert baseline["slots"][0]["bookmark_name"] == "pf_slot_results_a"


@requires_pandoc
def test_cli_word_export_requires_force_to_overwrite(workspace: Path) -> None:
    prepare(workspace)
    first = runner.invoke(
        app,
        [
            "word",
            "export",
            "--workspace",
            str(workspace),
            "--pandoc",
            str(pandoc_path()),
        ],
    )
    assert first.exit_code == 0, first.output
    assert "Advisor DOCX exported." in first.output

    second = runner.invoke(
        app,
        [
            "word",
            "export",
            "--workspace",
            str(workspace),
            "--pandoc",
            str(pandoc_path()),
        ],
    )
    assert second.exit_code == 1
    assert "already exists" in second.output

    forced = runner.invoke(
        app,
        [
            "word",
            "export",
            "--workspace",
            str(workspace),
            "--pandoc",
            str(pandoc_path()),
            "--force",
        ],
    )
    assert forced.exit_code == 0, forced.output


def test_cli_word_export_reports_missing_pandoc(workspace: Path) -> None:
    prepare(workspace)
    result = runner.invoke(
        app,
        [
            "word",
            "export",
            "--workspace",
            str(workspace),
            "--pandoc",
            str(workspace / "missing-pandoc.exe"),
            "--json",
        ],
    )
    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["error_code"] == "ERR_PANDOC_MISSING"
    assert payload["hint"]


@requires_pandoc
def test_real_process_word_export_uses_unicode_workspace(workspace: Path) -> None:
    prepare(workspace)
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "paperflow",
            "word",
            "export",
            "--workspace",
            str(workspace),
            "--pandoc",
            str(pandoc_path()),
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    assert "Advisor DOCX exported." in completed.stdout
    assert (workspace / "submissions" / "draft_advisor.docx").is_file()
    assert (workspace / ".paperflow" / "word_baselines" / "draft_advisor.json").is_file()
