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

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "word_review"
REPO = Path(__file__).resolve().parents[1]
runner = CliRunner()


def prepare(workspace: Path, docx_name: str = "reviewed.docx") -> None:
    init_workspace(workspace)
    shutil.copytree(FIXTURE / "prewrite", workspace / "prewrite", dirs_exist_ok=True)
    shutil.copytree(FIXTURE / "draft_md", workspace / "draft_md", dirs_exist_ok=True)
    baseline = workspace / ".paperflow" / "word_baselines" / "draft_advisor.json"
    baseline.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE / "baseline.json", baseline)
    (workspace / "submissions").mkdir(exist_ok=True)
    shutil.copyfile(FIXTURE / docx_name, workspace / "submissions" / docx_name)


def find_proposal(payload: dict[str, Any], **criteria: object) -> dict[str, Any]:
    for proposal in payload["proposals"]:
        if all(proposal.get(key) == value for key, value in criteria.items()):
            return proposal
    raise AssertionError(f"No proposal matched {criteria}")


def test_cli_word_import_proposals_approve_and_reject(workspace: Path) -> None:
    prepare(workspace)
    imported = runner.invoke(
        app,
        [
            "word",
            "import",
            "--workspace",
            str(workspace),
            "--docx",
            "submissions/reviewed.docx",
            "--json",
        ],
    )
    assert imported.exit_code == 0, imported.output
    report = json.loads(imported.output)
    assert report["ok"] is True
    assert report["inserted"] == 8
    assert report["mapped"] == 6
    assert report["protected"] == 2
    assert report["unmapped"] == 0

    listed = runner.invoke(
        app,
        ["word", "proposals", "--workspace", str(workspace), "--json"],
    )
    assert listed.exit_code == 0, listed.output
    proposals = json.loads(listed.output)
    assert len(proposals["proposals"]) == 8
    a_replace = find_proposal(
        proposals,
        kind="replace",
        original_text="12%",
    )
    approved = runner.invoke(
        app,
        [
            "word",
            "approve",
            "--workspace",
            str(workspace),
            "--proposal",
            a_replace["proposal_id"],
            "--json",
        ],
    )
    assert approved.exit_code == 0, approved.output
    approval = json.loads(approved.output)
    assert approval["status"] == "accepted"
    assert approval["draft_changed"] is True
    assert approval["baseline_refreshed"] is False
    assert "15%" in (workspace / "draft_md" / "draft.md").read_text(encoding="utf-8")

    b_delete = find_proposal(proposals, kind="delete")
    rejected = runner.invoke(
        app,
        [
            "word",
            "reject",
            "--workspace",
            str(workspace),
            "--proposal",
            b_delete["proposal_id"],
            "--json",
        ],
    )
    assert rejected.exit_code == 0, rejected.output
    assert json.loads(rejected.output)["status"] == "rejected"

    pending = runner.invoke(
        app,
        [
            "word",
            "proposals",
            "--workspace",
            str(workspace),
            "--status",
            "pending",
            "--json",
        ],
    )
    assert pending.exit_code == 0, pending.output
    assert len(json.loads(pending.output)["proposals"]) == 6


def test_cli_protected_edit_requires_explicit_refresh(workspace: Path) -> None:
    prepare(workspace)
    imported = runner.invoke(
        app,
        [
            "word",
            "import",
            "--workspace",
            str(workspace),
            "--docx",
            "submissions/reviewed.docx",
            "--json",
        ],
    )
    assert imported.exit_code == 0, imported.output
    proposals = json.loads(
        runner.invoke(
            app,
            ["word", "proposals", "--workspace", str(workspace), "--json"],
        ).output
    )
    topic = find_proposal(proposals, kind="replace", original_text="primary test region")

    denied = runner.invoke(
        app,
        [
            "word",
            "approve",
            "--workspace",
            str(workspace),
            "--proposal",
            topic["proposal_id"],
            "--json",
        ],
    )
    assert denied.exit_code == 1
    assert json.loads(denied.output)["error_code"] == "ERR_WORD_BASELINE_REFRESH_REQUIRED"

    accepted = runner.invoke(
        app,
        [
            "word",
            "approve",
            "--workspace",
            str(workspace),
            "--proposal",
            topic["proposal_id"],
            "--refresh-baseline",
            "--json",
        ],
    )
    assert accepted.exit_code == 0, accepted.output
    payload = json.loads(accepted.output)
    assert payload["outline_changed"] is True
    assert payload["baseline_refreshed"] is True
    outline = (workspace / "prewrite" / "outline.yaml").read_text(encoding="utf-8")
    assert "topic_sentence: The northern basin was the primary validation region." in outline


def test_cli_no_bookmarks_preserves_unmapped(workspace: Path) -> None:
    prepare(workspace, "reviewed_no_bookmarks.docx")
    imported = runner.invoke(
        app,
        [
            "word",
            "import",
            "--workspace",
            str(workspace),
            "--docx",
            "submissions/reviewed_no_bookmarks.docx",
            "--json",
        ],
    )
    assert imported.exit_code == 0, imported.output
    report = json.loads(imported.output)
    assert report["unmapped"] == 4

    proposals = json.loads(
        runner.invoke(
            app,
            ["word", "proposals", "--workspace", str(workspace), "--json"],
        ).output
    )
    ambiguous = find_proposal(
        proposals,
        original_text="southern basin remained stable",
    )
    denied = runner.invoke(
        app,
        [
            "word",
            "approve",
            "--workspace",
            str(workspace),
            "--proposal",
            ambiguous["proposal_id"],
            "--json",
        ],
    )
    assert denied.exit_code == 1
    assert json.loads(denied.output)["error_code"] == "ERR_WORD_PROPOSAL_UNMAPPED"

    rejected = runner.invoke(
        app,
        [
            "word",
            "reject",
            "--workspace",
            str(workspace),
            "--proposal",
            ambiguous["proposal_id"],
            "--json",
        ],
    )
    assert rejected.exit_code == 0, rejected.output
    assert json.loads(rejected.output)["status"] == "rejected"


def test_real_process_word_import_is_read_only(workspace: Path) -> None:
    prepare(workspace)
    draft_path = workspace / "draft_md" / "draft.md"
    baseline_path = workspace / ".paperflow" / "word_baselines" / "draft_advisor.json"
    draft_before = draft_path.read_bytes()
    baseline_before = baseline_path.read_bytes()
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "paperflow",
            "word",
            "import",
            "--workspace",
            str(workspace),
            "--docx",
            "submissions/reviewed.docx",
            "--json",
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["inserted"] == 8
    assert draft_path.read_bytes() == draft_before
    assert baseline_path.read_bytes() == baseline_before
