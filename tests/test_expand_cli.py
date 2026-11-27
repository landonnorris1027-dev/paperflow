from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import yaml
from typer.testing import CliRunner

from paperflow.cli import app
from paperflow.core.db import init_workspace
from paperflow.engines.outline import write_outline_baseline

REPO = Path(__file__).resolve().parents[1]
E1_FIXTURE = REPO / "tests" / "fixtures" / "e1"
FAKE_AGENT = REPO / "tests" / "fixtures" / "e2" / "fake_agent.py"
runner = CliRunner()


def prepare(workspace: Path, mode: str = "body", *, timeout: int = 10) -> None:
    init_workspace(workspace)
    shutil.copytree(E1_FIXTURE, workspace, dirs_exist_ok=True)
    write_outline_baseline(workspace)
    (workspace / ".paperflow" / "runtime.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "command": [sys.executable, str(FAKE_AGENT), mode],
                "prompt_mode": "stdin",
                "output_mode": "stdout",
                "delivery_mode": "slot_body",
                "output_format": "markers",
                "timeout_seconds": timeout,
                "working_directory": ".",
            },
            sort_keys=False,
            allow_unicode=True,
        ),
        encoding="utf-8",
        newline="\n",
    )


def test_cli_expand_publishes_validated_candidate(workspace: Path) -> None:
    prepare(workspace)

    result = runner.invoke(
        app,
        ["agent", "expand", "english_slot", "--workspace", str(workspace), "--json"],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["published"] is True
    assert payload["slot_id"] == "english_slot"
    assert payload["agent"]["exit_code"] == 0
    assert "both basins" in (workspace / "draft_md" / "draft.md").read_text(
        encoding="utf-8"
    )


def test_cli_expand_dry_run_keeps_draft(workspace: Path) -> None:
    prepare(workspace)
    before = (workspace / "draft_md" / "draft.md").read_bytes()

    result = runner.invoke(
        app,
        [
            "agent",
            "expand",
            "english_slot",
            "--workspace",
            str(workspace),
            "--dry-run",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["published"] is False
    assert payload["dry_run"] is True
    assert (workspace / "draft_md" / "draft.md").read_bytes() == before


def test_cli_expand_reports_timeout(workspace: Path) -> None:
    prepare(workspace, mode="sleep", timeout=1)
    before = (workspace / "draft_md" / "draft.md").read_bytes()

    result = runner.invoke(
        app,
        ["agent", "expand", "english_slot", "--workspace", str(workspace), "--json"],
    )

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["error_code"] == "ERR_AGENT_TIMEOUT"
    assert payload["details"]["timed_out"] is True
    assert (workspace / "draft_md" / "draft.md").read_bytes() == before


def test_cli_expand_reports_nonzero_exit(workspace: Path) -> None:
    prepare(workspace, mode="fail")
    before = (workspace / "draft_md" / "draft.md").read_bytes()

    result = runner.invoke(
        app,
        ["agent", "expand", "english_slot", "--workspace", str(workspace), "--json"],
    )

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["error_code"] == "ERR_AGENT_EXIT"
    assert payload["details"]["exit_code"] == 7
    assert (workspace / "draft_md" / "draft.md").read_bytes() == before
