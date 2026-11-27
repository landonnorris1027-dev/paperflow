from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from paperflow.cli import app
from paperflow.core.db import init_workspace
from paperflow.engines.refs import import_library

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "bbt_export"
CITE_KEY = json.loads(
    (FIXTURE / "library.json").read_text(encoding="utf-8")
)["items"][0]["citationKey"]
CACHE = Path(
    os.environ.get(
        "FASTEMBED_CACHE_PATH",
        str(Path(tempfile.gettempdir()) / "fastembed_cache"),
    )
)
pytestmark = pytest.mark.skipif(
    not (CACHE / "models--intfloat--multilingual-e5-small").is_dir(),
    reason="FastEmbed E5-small cache is not pre-populated.",
)
runner = CliRunner()


def test_cli_index_and_search_with_whitelist(workspace: Path) -> None:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    import_library(workspace)

    indexed = runner.invoke(
        app, ["refs", "index", "--workspace", str(workspace), "--offline"]
    )
    assert indexed.exit_code == 0, indexed.output
    assert "Chunks: written=2" in indexed.output
    assert "Vectors: written=2" in indexed.output

    exact = runner.invoke(
        app,
        [
            "refs",
            "search",
            "composite temperature",
            "--workspace",
            str(workspace),
            "--allowed-ref",
            CITE_KEY,
            "--offline",
            "--json",
        ],
    )
    assert exact.exit_code == 0, exact.output
    exact_payload = json.loads(exact.output)
    assert exact_payload["applied_whitelist"] == [CITE_KEY]
    assert exact_payload["hits"][0]["page_num"] == 1
    assert exact_payload["hits"][0]["fts_rank"] is not None
    assert exact_payload["hits"][0]["vector_rank"] is not None

    paraphrase = runner.invoke(
        app,
        [
            "refs",
            "search",
            "short wind events hidden by monthly averaging",
            "--workspace",
            str(workspace),
            "--allowed-ref",
            CITE_KEY,
            "--offline",
            "--json",
        ],
    )
    assert paraphrase.exit_code == 0, paraphrase.output
    paraphrase_payload = json.loads(paraphrase.output)
    assert paraphrase_payload["hits"][0]["page_num"] == 2

    again = runner.invoke(
        app, ["refs", "index", "--workspace", str(workspace), "--offline"]
    )
    assert again.exit_code == 0, again.output
    assert "Vectors: written=0" in again.output
    assert "reused=2" in again.output
