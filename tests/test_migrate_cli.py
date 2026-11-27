from __future__ import annotations

import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from paperflow.cli import app
from paperflow.core.db import init_workspace
from paperflow.core.models import PapilotLoadCheck

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / "tests" / "fixtures" / "f1" / "workspace"
TEMPLATE = REPO / "tests" / "fixtures" / "f1" / "elsarticle-pandoc.tex"
runner = CliRunner()


def prepare(workspace: Path) -> Path:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace, dirs_exist_ok=True)
    return workspace / "draft_md" / "draft.md"


def stub_papilot(_root: Path, **_kwargs: object) -> PapilotLoadCheck:
    return PapilotLoadCheck(
        ok=True,
        method="test-stub",
        detail="stub Papilot load",
        project_id="project-test",
    )


def test_cli_migrate_complete_sample(
    workspace: Path, monkeypatch, ) -> None:
    prepare(workspace)
    template = workspace / "prewrite" / "elsarticle-pandoc.tex"
    shutil.copyfile(TEMPLATE, template)
    from paperflow.engines import migrator

    monkeypatch.setattr(migrator, "probe_papilot", stub_papilot)

    result = runner.invoke(
        app,
        [
            "migrate",
            "run",
            "--workspace",
            str(workspace),
            "--branch",
            "submission/elsarticle",
            "--template",
            "prewrite/elsarticle-pandoc.tex",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["ok"] is True
    assert payload["report"]["latex_source_of_truth"] is True
    assert payload["report"]["compile"]["ok"] is True
    assert payload["handoff_commit"]
    assert (workspace / "submissions" / "submission-elsarticle" / "main.pdf").is_file()


def test_cli_migrate_unresolved_reference_exits_one(
    workspace: Path, monkeypatch, ) -> None:
    draft = prepare(workspace)
    draft.write_text(
        draft.read_text(encoding="utf-8") + "\nFigure \\ref{fig:missing}.\n",
        encoding="utf-8",
        newline="\n",
    )
    before = draft.read_bytes()
    from paperflow.engines import migrator

    monkeypatch.setattr(migrator, "probe_papilot", stub_papilot)

    result = runner.invoke(
        app,
        [
            "migrate",
            "run",
            "--workspace",
            str(workspace),
            "--branch",
            "submission/unresolved",
            "--template",
            str(TEMPLATE),
            "--json",
        ],
    )

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["report"]["markdown_source_of_truth"] is True
    assert payload["report"]["latex_source_of_truth"] is False
    issue = payload["report"]["compile"]["undefined_references"][0]
    assert issue["key"] == "fig:missing"
    assert issue["line"] is not None
    assert draft.read_bytes() == before
