from __future__ import annotations

import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from paperflow.cli import app
from paperflow.core.db import init_workspace

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "bbt_export"
CITE_KEY = "Hulse2009"
runner = CliRunner()


def prepare_workspace(workspace: Path) -> Path:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    return workspace


def test_cli_refs_import_list_and_page_json(workspace: Path) -> None:
    prepare_workspace(workspace)

    imported = runner.invoke(app, ["refs", "import", "--workspace", str(workspace)])
    assert imported.exit_code == 0, imported.output
    assert "Entries: 1" in imported.output
    assert "Pages written: 2" in imported.output

    listed = runner.invoke(app, ["refs", "list", "--workspace", str(workspace)])
    assert listed.exit_code == 0, listed.output
    assert CITE_KEY in listed.output
    assert "Imbalanced Data." in listed.output

    global_list = runner.invoke(app, ["--workspace", str(workspace), "refs", "list"])
    assert global_list.exit_code == 0, global_list.output
    assert CITE_KEY in global_list.output

    page = runner.invoke(
        app,
        [
            "refs",
            "page",
            CITE_KEY,
            "1",
            "--workspace",
            str(workspace),
            "--json",
            "--render",
        ],
    )
    assert page.exit_code == 0, page.output
    payload = json.loads(page.output)
    assert payload["ok"] is True
    assert payload["cite_key"] == CITE_KEY
    assert payload["page_num"] == 1
    assert payload["total_pages"] == 2
    assert "PAGE-ONE-TOKEN" in payload["raw_text"]
    assert "PAGE-TWO-TOKEN" not in payload["normalized_text"]
    assert Path(payload["image_path"]).is_file()

    again = runner.invoke(app, ["refs", "import", "--workspace", str(workspace)])
    assert again.exit_code == 0, again.output
    assert "Reused: 1" in again.output
    assert "Pages written: 0" in again.output


def test_cli_refs_page_text_and_errors(workspace: Path) -> None:
    prepare_workspace(workspace)
    assert runner.invoke(app, ["refs", "import", "--workspace", str(workspace)]).exit_code == 0

    page_two = runner.invoke(
        app, ["refs", "page", CITE_KEY, "2", "--workspace", str(workspace)]
    )
    assert page_two.exit_code == 0, page_two.output
    assert "PAGE-TWO-TOKEN" in page_two.output
    assert "PAGE-ONE-TOKEN" not in page_two.output

    missing = runner.invoke(
        app, ["refs", "page", CITE_KEY, "3", "--workspace", str(workspace)]
    )
    assert missing.exit_code == 1
    assert "not found" in missing.output

    unknown = runner.invoke(
        app, ["refs", "page", "missing_key", "1", "--workspace", str(workspace)]
    )
    assert unknown.exit_code == 1
    assert "Reference not found" in unknown.output


def test_cli_refs_directory_import(workspace: Path) -> None:
    init_workspace(workspace)
    refs = workspace / "refs"
    refs.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(FIXTURE / "references.bib", refs / "references.bib")
    (refs / "pdfs").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        FIXTURE / "attachments" / f"{CITE_KEY}.pdf",
        refs / "pdfs" / f"{CITE_KEY}.pdf",
    )

    result = runner.invoke(
        app, ["refs", "import", "--source", "dir", "--workspace", str(workspace)]
    )

    assert result.exit_code == 0, result.output
    assert "Source: dir" in result.output
    assert "Pages written: 2" in result.output
