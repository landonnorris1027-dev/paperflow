from __future__ import annotations

import json
import os
import shutil
import tempfile
from contextlib import closing
from pathlib import Path

import pytest

from paperflow.core.db import connect_database, init_workspace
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


def _has_cached_model(model: str, *paths: str) -> bool:
    cache = CACHE / f"models--{model.replace('/', '--')}"
    ref = cache / "refs" / "main"
    if not ref.is_file():
        return False
    snapshot = cache / "snapshots" / ref.read_text(encoding="utf-8").strip()
    return all((snapshot / path).is_file() for path in paths)


pytestmark = pytest.mark.skipif(
    not (
        _has_cached_model("intfloat/multilingual-e5-small", "onnx/model.onnx", "tokenizer.json")
        and _has_cached_model(
            "BAAI/bge-m3", "onnx/model.onnx", "onnx/model.onnx_data", "tokenizer.json"
        )
    ),
    reason="Both E5-small and BGE-M3 must be cached.",
)


def test_switch_e5_small_to_bge_m3_offline(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    import_library(workspace)

    e5 = FastEmbedBackend(model_name="intfloat/multilingual-e5-small", offline=True)
    try:
        first = index_library(workspace, backend=e5)
        assert first.dimension == 384
        assert first.chunks_written == 2
        exact_e5 = search_library(
            workspace,
            "composite temperature",
            allowed_refs=[CITE_KEY],
            top_k=5,
            backend=e5,
        )
        assert exact_e5.hits[0].page_num == 1
        assert exact_e5.hits[0].vector_rank == 1
        assert exact_e5.hits[0].fts_rank == 1
    finally:
        e5.close()

    bge = FastEmbedBackend(model_name="BAAI/bge-m3", offline=True)
    try:
        second = index_library(workspace, backend=bge)
        assert second.model_changed is True
        assert second.dimension_changed is True
        assert second.chunks_reused == 2
        assert second.chunks_written == 0
        assert second.vectors_written == 2
        assert second.vectors_reused == 0

        with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
            meta = {
                str(row[0]): str(row[1])
                for row in connection.execute(
                    "SELECT key, value FROM system_meta "
                    "WHERE key IN ('embedding_model', 'embedding_dim')"
                ).fetchall()
            }
            vec_sql = connection.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'ref_chunks_vec'"
            ).fetchone()
            chunks = connection.execute("SELECT count(*) FROM ref_chunks").fetchone()
            vectors = connection.execute("SELECT count(*) FROM ref_chunks_vec").fetchone()

        assert meta["embedding_model"] == "BAAI/bge-m3"
        assert meta["embedding_dim"] == "1024"
        assert vec_sql is not None and "float[1024]" in str(vec_sql[0])
        assert chunks is not None and int(chunks[0]) == 2
        assert vectors is not None and int(vectors[0]) == 2

        exact = search_library(
            workspace,
            "composite temperature",
            allowed_refs=[CITE_KEY],
            top_k=5,
            backend=bge,
        )
        assert exact.hits[0].page_num == 1
        assert exact.hits[0].vector_rank == 1
        assert exact.hits[0].fts_rank == 1

        paraphrase = search_library(
            workspace,
            "summaries of extended periods obscure transient gusts",
            allowed_refs=[CITE_KEY],
            top_k=5,
            backend=bge,
        )
        assert paraphrase.hits[0].page_num == 2
        assert paraphrase.hits[0].vector_rank == 1
        assert paraphrase.hits[0].fts_rank is None
        assert paraphrase.fts_candidates == 0

        repeat = index_library(workspace, backend=bge)
        assert repeat.chunks_written == repeat.vectors_written == 0
        assert repeat.chunks_reused == repeat.vectors_reused == 2
    finally:
        bge.close()
