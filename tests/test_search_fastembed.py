from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from paperflow.core.db import init_workspace
from paperflow.engines.refs import import_library
from paperflow.engines.search import FastEmbedBackend, index_library, search_library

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
    reason="FastEmbed E5-small cache is not pre-populated; run index once online.",
)


def test_fastembed_offline_index_and_hybrid_search(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    import_library(workspace)

    backend = FastEmbedBackend(offline=True)
    try:
        report = index_library(workspace, backend=backend)
        assert report.model_name == "intfloat/multilingual-e5-small"
        assert report.dimension == 384
        assert report.chunks_written == 2
        assert report.vectors_written == 2

        exact = search_library(
            workspace,
            "composite temperature",
            allowed_refs=[CITE_KEY],
            top_k=5,
            backend=backend,
        )
        assert exact.hits
        assert exact.hits[0].page_num == 1
        assert exact.hits[0].vector_rank is not None
        assert exact.hits[0].fts_rank is not None
        assert exact.vector_candidates >= 1
        assert exact.fts_candidates >= 1

        paraphrase = search_library(
            workspace,
            "summaries of extended periods obscure transient gusts",
            allowed_refs=[CITE_KEY],
            top_k=5,
            backend=backend,
        )
        assert paraphrase.hits
        assert paraphrase.hits[0].page_num == 2
        assert paraphrase.hits[0].vector_rank == 1
        assert paraphrase.hits[0].fts_rank is None
        assert paraphrase.vector_candidates >= 1
        assert paraphrase.fts_candidates == 0
    finally:
        backend.close()
