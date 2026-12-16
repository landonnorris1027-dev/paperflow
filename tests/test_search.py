from __future__ import annotations

import json
import math
import re
import shutil
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

import pymupdf
import pytest

from paperflow.core.db import connect_database, init_workspace
from paperflow.engines.refs import import_library
from paperflow.engines.search import (
    ChunkSpan,
    IndexModelMismatch,
    IndexNotBuilt,
    SearchError,
    chunk_page_text,
    index_library,
    search_library,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "bbt_export"
CITE_KEY = json.loads(
    (FIXTURE / "library.json").read_text(encoding="utf-8")
)["items"][0]["citationKey"]


class KeywordBackend:
    def __init__(self, model_name: str = "fake-keyword", dimension: int = 8) -> None:
        self.model_name = model_name
        self.dimension = dimension
        self.embed_calls = 0

    def _vector(self, text: str) -> list[float]:
        words = set(re.findall(r"[a-z0-9]+", text.lower()))
        vector = [0.0] * self.dimension
        for index, keyword in enumerate(
            ("temperature", "composite", "monthly", "wind", "mixing", "events", "aggregation")
        ):
            if keyword in words:
                vector[index % self.dimension] += 1.0
        if not any(vector):
            vector[-1] = 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls += 1
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)

    def close(self) -> None:
        pass


class FailingBackend(KeywordBackend):
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise AssertionError("embed_documents must not be called for a fully reused index")

    def embed_query(self, text: str) -> list[float]:
        raise AssertionError("embed_query must not be called for an empty whitelist")


class WhitelistBackend:
    model_name = "fake-whitelist"
    dimension = 4

    def _vector(self, text: str) -> list[float]:
        lowered = text.lower()
        if "allowed" in lowered:
            return [0.6, 0.8, 0.0, 0.0]
        if "decoy" in lowered:
            return [1.0, 0.0, 0.0, 0.0]
        return [0.0, 1.0, 0.0, 0.0]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0, 0.0, 0.0]

    def close(self) -> None:
        pass


def prepare(workspace: Path, *, import_twice: bool = False) -> None:
    init_workspace(workspace)
    shutil.copytree(FIXTURE, workspace / "refs", dirs_exist_ok=True)
    import_library(workspace)
    if import_twice:
        import_library(workspace)


def insert_decoy(workspace: Path) -> None:
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        connection.execute(
            "INSERT INTO references_meta"
            "(cite_key, title, authors_json, bibtex_raw, pdf_sha256, page_count) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("decoy_key", "Decoy", "[]", "@misc{decoy_key}", "b" * 64, 1),
        )
        connection.execute(
            "INSERT INTO ref_pages"
            "(cite_key, pdf_sha256, page_num, raw_text, normalized_text) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "decoy_key",
                "b" * 64,
                1,
                "composite temperature decoy",
                "composite temperature decoy",
            ),
        )


def test_chunk_page_text_has_exact_offsets_and_overlap() -> None:
    text = ("Alpha beta gamma delta epsilon. " * 80).strip()
    chunks = chunk_page_text(text, target=120, overlap=20)

    assert len(chunks) > 1
    assert all(chunk.char_end - chunk.char_start <= 120 for chunk in chunks)
    assert all(text[chunk.char_start : chunk.char_end] == chunk.content for chunk in chunks)
    assert all(
        chunks[index + 1].char_start < chunks[index].char_end
        for index in range(len(chunks) - 1)
    )
    assert chunks[0].char_start == 0
    assert chunks[-1].char_end == len(text)


def test_chunk_page_text_empty_and_short() -> None:
    assert chunk_page_text("") == []
    assert chunk_page_text("short page") == [ChunkSpan(0, 0, 10, "short page")]


def test_hybrid_search_uses_both_recall_paths(workspace: Path) -> None:
    prepare(workspace)
    backend = KeywordBackend()
    report = index_library(workspace, backend=backend)

    assert report.pages_processed == 2
    assert report.chunks_written == 2
    assert report.vectors_written == 2
    assert report.fts_rebuilt is True

    exact = search_library(
        workspace,
        "composite temperature",
        allowed_refs=[CITE_KEY],
        top_k=5,
        backend=backend,
    )
    assert exact.hits[0].page_num == 1
    assert exact.hits[0].vector_rank is not None
    assert exact.hits[0].fts_rank is not None
    assert exact.vector_candidates == 2
    assert exact.fts_candidates >= 1
    assert exact.hits[0].cite_key == CITE_KEY
    assert exact.hits[0].rrf_score > 0
    assert "composite temperature" in exact.hits[0].snippet.lower()

    paraphrase = search_library(
        workspace,
        "short wind events hidden by monthly averaging",
        allowed_refs=[CITE_KEY],
        top_k=5,
        backend=backend,
    )
    assert paraphrase.hits[0].page_num == 2
    assert paraphrase.hits[0].vector_rank is not None
    assert paraphrase.hits[0].fts_rank is not None
    assert paraphrase.vector_candidates == 2
    assert paraphrase.fts_candidates >= 1


def test_whitelist_applies_to_fts_and_vector_paths(workspace: Path) -> None:
    prepare(workspace)
    insert_decoy(workspace)
    backend = KeywordBackend()
    index_library(workspace, backend=backend)

    allowed = search_library(
        workspace,
        "composite temperature",
        allowed_refs=[CITE_KEY],
        top_k=5,
        backend=backend,
    )
    assert allowed.applied_whitelist == [CITE_KEY]
    assert allowed.vector_candidates == 2
    assert allowed.fts_candidates == 1
    assert {hit.cite_key for hit in allowed.hits} == {CITE_KEY}

    decoy_only = search_library(
        workspace,
        "composite temperature",
        allowed_refs=["decoy_key"],
        top_k=5,
        backend=backend,
    )
    assert decoy_only.hits
    assert {hit.cite_key for hit in decoy_only.hits} == {"decoy_key"}
    assert decoy_only.vector_candidates == 1
    assert decoy_only.fts_candidates == 1

    empty = search_library(
        workspace,
        "composite temperature",
        allowed_refs=[],
        top_k=5,
        backend=FailingBackend(),
    )
    assert empty.hits == []
    assert empty.vector_candidates == 0
    assert empty.fts_candidates == 0


def test_index_is_idempotent_and_reuses_vectors(
    workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepare(workspace, import_twice=True)
    backend = KeywordBackend()
    first = index_library(workspace, backend=backend)
    assert first.chunks_written == 2
    assert first.vectors_written == 2
    assert backend.embed_calls == 1

    def unexpected_chunking(*args: object, **kwargs: object) -> None:
        pytest.fail("unchanged pages must bypass the chunker")

    monkeypatch.setattr("paperflow.engines.search.chunk_page_text", unexpected_chunking)
    second = index_library(workspace, backend=FailingBackend())
    assert second.chunks_written == 0
    assert second.chunks_reused == 2
    assert second.chunks_deleted == 0
    assert second.vectors_written == 0
    assert second.vectors_reused == 2
    assert second.fts_rebuilt is False

    result = search_library(
        workspace,
        "composite temperature",
        allowed_refs=[CITE_KEY],
        backend=backend,
    )
    assert result.hits[0].page_num == 1


def test_pdf_update_replaces_chunks_and_vectors(workspace: Path) -> None:
    prepare(workspace)
    backend = KeywordBackend()
    index_library(workspace, backend=backend)

    source_pdf = workspace / "refs" / "attachments" / f"{CITE_KEY}.pdf"
    document = pymupdf.open()
    try:
        page_one = document.new_page(width=612, height=792)
        page_one.insert_textbox(
            pymupdf.Rect(72, 72, 540, 300),
            "UPDATED-PAGE-ONE\n\nMonthly composite temperature was revised.\n"
            "A new paragraph only exists after the PDF update.",
            fontsize=13,
            fontname="helv",
        )
        page_two = document.new_page(width=612, height=792)
        page_two.insert_textbox(
            pymupdf.Rect(72, 72, 540, 300),
            "UPDATED-PAGE-TWO\n\nWind mixing aggregation remains on page two.",
            fontsize=13,
            fontname="helv",
        )
        changed = source_pdf.with_name("changed.pdf")
        document.save(str(changed), garbage=4, deflate=True)
    finally:
        document.close()
    changed.replace(source_pdf)

    import_library(workspace)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        assert connection.execute("SELECT count(*) FROM ref_chunks").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM ref_chunks_vec").fetchone()[0] == 0
        assert connection.execute(
            "SELECT count(*) FROM ref_chunks_fts WHERE ref_chunks_fts MATCH 'temperature'"
        ).fetchone()[0] == 0
    with pytest.raises(IndexNotBuilt):
        search_library(workspace, "composite temperature", backend=backend)

    report = index_library(workspace, backend=backend)
    assert report.chunks_deleted == 0
    assert report.chunks_written == 2
    assert report.vectors_written == 2
    assert report.fts_rebuilt is True
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        rows = connection.execute("SELECT content FROM ref_chunks ORDER BY id").fetchall()
    assert len(rows) == 2
    assert all("PAGE-ONE-TOKEN" not in str(row[0]) for row in rows)
    assert all("PAGE-TWO-TOKEN" not in str(row[0]) for row in rows)
    assert any("UPDATED-PAGE-ONE" in str(row[0]) for row in rows)

    updated = search_library(
        workspace,
        "revised composite temperature",
        allowed_refs=[CITE_KEY],
        backend=backend,
    )
    assert updated.hits[0].page_num == 1
    assert "UPDATED-PAGE-ONE" in updated.hits[0].snippet


def test_model_and_dimension_change_rebuild_vectors(workspace: Path) -> None:
    prepare(workspace)
    first = index_library(workspace, backend=KeywordBackend("fake-a", 8))
    assert first.model_changed is True
    assert first.dimension_changed is True

    same_dim = index_library(workspace, backend=KeywordBackend("fake-b", 8))
    assert same_dim.model_changed is True
    assert same_dim.dimension_changed is False
    assert same_dim.chunks_reused == 2
    assert same_dim.chunks_written == 0
    assert same_dim.vectors_written == 2
    assert same_dim.vectors_reused == 0

    with pytest.raises(IndexModelMismatch):
        search_library(workspace, "temperature", backend=KeywordBackend("fake-a", 8))

    new_dim = index_library(workspace, backend=KeywordBackend("fake-c", 4))
    assert new_dim.dimension_changed is True
    assert new_dim.chunks_reused == 2
    assert new_dim.vectors_written == 2
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'ref_chunks_vec'"
        ).fetchone()[0]
        meta = {
            str(row[0]): str(row[1])
            for row in connection.execute(
                "SELECT key, value FROM system_meta "
                "WHERE key IN ('embedding_model', 'embedding_dim')"
            ).fetchall()
        }
    assert "float[4]" in str(sql)
    assert meta["embedding_model"] == "fake-c"
    assert meta["embedding_dim"] == "4"
    result = search_library(
        workspace,
        "composite temperature",
        allowed_refs=[CITE_KEY],
        backend=KeywordBackend("fake-c", 4),
    )
    assert result.hits


def test_search_requires_index(workspace: Path) -> None:
    prepare(workspace)
    with pytest.raises(IndexNotBuilt):
        search_library(
            workspace,
            "temperature",
            backend=KeywordBackend("intfloat/multilingual-e5-small", 384),
        )


def test_fts_trigram_recalls_chinese_terms(workspace: Path) -> None:
    init_workspace(workspace)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        connection.execute(
            "INSERT INTO references_meta(cite_key, title, authors_json, bibtex_raw) "
            "VALUES (?, ?, ?, ?)",
            ("cn_ref", "中文文献", "[]", "@misc{cn_ref}"),
        )
        connection.execute(
            "INSERT INTO ref_pages"
            "(cite_key, pdf_sha256, page_num, raw_text, normalized_text) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "cn_ref",
                "e" * 64,
                1,
                "月均值 温度 合成 掩盖 短周期 风场 事件",
                "月均值 温度 合成 掩盖 短周期 风场 事件",
            ),
        )
    backend = KeywordBackend()
    index_library(workspace, backend=backend)

    result = search_library(
        workspace,
        "月均值",
        allowed_refs=["cn_ref"],
        top_k=5,
        backend=backend,
    )

    assert result.hits
    assert result.hits[0].cite_key == "cn_ref"
    assert result.hits[0].fts_rank is not None
    assert result.fts_candidates >= 1


def test_index_splits_long_page_into_multiple_chunks(workspace: Path) -> None:
    init_workspace(workspace)
    long_text = ("Monthly composite temperature. " * 60).strip()
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        connection.execute(
            "INSERT INTO references_meta(cite_key, title, authors_json, bibtex_raw) "
            "VALUES (?, ?, ?, ?)",
            ("long_ref", "Long page", "[]", "@misc{long_ref}"),
        )
        connection.execute(
            "INSERT INTO ref_pages"
            "(cite_key, pdf_sha256, page_num, raw_text, normalized_text) "
            "VALUES (?, ?, ?, ?, ?)",
            ("long_ref", "f" * 64, 1, long_text, long_text),
        )

    backend = KeywordBackend()
    report = index_library(workspace, backend=backend)
    assert report.chunks_written > 1
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        rows = connection.execute(
            "SELECT page_num, content, char_start, char_end FROM ref_chunks "
            "WHERE cite_key = 'long_ref' ORDER BY chunk_index"
        ).fetchall()
    assert len(rows) > 1
    for row in rows:
        assert int(row["page_num"]) == 1
        assert long_text[int(row["char_start"]) : int(row["char_end"])] == str(row["content"])
    assert rows[-1]["char_end"] == len(long_text)


def test_whitelist_filters_before_vector_top_k(workspace: Path) -> None:
    init_workspace(workspace)
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        for index in range(25):
            cite_key = f"decoy_{index:02d}"
            connection.execute(
                "INSERT INTO references_meta(cite_key, title, authors_json, bibtex_raw) "
                "VALUES (?, ?, ?, ?)",
                (cite_key, "Decoy", "[]", f"@misc{{{cite_key}}}"),
            )
            connection.execute(
                "INSERT INTO ref_pages"
                "(cite_key, pdf_sha256, page_num, raw_text, normalized_text) "
                "VALUES (?, ?, ?, ?, ?)",
                (cite_key, "c" * 64, 1, "DECOY needle", "DECOY needle"),
            )
        connection.execute(
            "INSERT INTO references_meta(cite_key, title, authors_json, bibtex_raw) "
            "VALUES (?, ?, ?, ?)",
            ("allowed_ref", "Allowed", "[]", "@misc{allowed_ref}"),
        )
        connection.execute(
            "INSERT INTO ref_pages"
            "(cite_key, pdf_sha256, page_num, raw_text, normalized_text) "
            "VALUES (?, ?, ?, ?, ?)",
            ("allowed_ref", "d" * 64, 1, "ALLOWED needle", "ALLOWED needle"),
        )

    backend = WhitelistBackend()
    index_library(workspace, backend=backend)
    result = search_library(
        workspace,
        "needle",
        allowed_refs=["allowed_ref"],
        top_k=15,
        backend=backend,
    )

    assert result.vector_candidates == 1
    assert result.fts_candidates == 1
    assert {hit.cite_key for hit in result.hits} == {"allowed_ref"}
    assert result.hits[0].vector_rank == 1
    assert result.hits[0].fts_rank == 1


def test_index_report_detects_chunk_config_change(workspace: Path) -> None:
    prepare(workspace)
    backend = KeywordBackend()
    first = index_library(workspace, backend=backend, chunk_target=120, chunk_overlap=20)
    assert first.chunks_written > 2
    second = index_library(workspace, backend=backend, chunk_target=120, chunk_overlap=20)
    assert second.chunks_written == 0
    assert second.chunks_reused == first.chunks_written
    third = index_library(workspace, backend=backend, chunk_target=100, chunk_overlap=10)
    assert third.chunk_config_changed is True
    assert third.chunks_written > 0
    assert third.chunks_deleted == first.chunks_written



def test_chunk_page_prefers_paragraphs_and_overlaps_continuous_cjk() -> None:
    text = "甲" * 330 + " " + "乙" * 470
    spans = chunk_page_text(text, paragraph_ends=(330,))
    spans_offsets = [(span.char_start, span.char_end) for span in spans]
    assert spans_offsets == [(0, 330), (250, 700), (620, 801)]
    assert all(span.content == text[span.char_start:span.char_end] for span in spans)


def test_interleaved_index_does_not_commit_duplicate_chunks(workspace: Path) -> None:
    prepare(workspace)

    class InterleavingBackend(KeywordBackend):
        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            index_library(workspace, backend=KeywordBackend())
            return super().embed_documents(texts)

    with pytest.raises(SearchError, match="workspace changed during indexing"):
        index_library(workspace, backend=InterleavingBackend())
    with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as connection:
        assert connection.execute("SELECT count(*) FROM ref_chunks").fetchone()[0] == 2
        assert connection.execute("SELECT count(*) FROM ref_chunks_vec").fetchone()[0] == 2



def test_hybrid_recall_uses_one_snapshot_across_model_switch(workspace: Path) -> None:
    prepare(workspace)
    index_library(workspace, backend=KeywordBackend("old", 8))

    class SwitchingBackend(KeywordBackend):
        def embed_query(self, text: str) -> list[float]:
            index_library(workspace, backend=KeywordBackend("new", 4))
            return super().embed_query(text)

    result = search_library(
        workspace, "composite temperature", backend=SwitchingBackend("old", 8)
    )
    assert result.hits[0].page_num == 1
    assert result.hits[0].fts_rank == result.hits[0].vector_rank == 1
    with pytest.raises(IndexModelMismatch):
        search_library(workspace, "temperature", backend=KeywordBackend("old", 8))


@pytest.mark.parametrize("literature", [False, True])
def test_index_interleaved_page_or_unrelated_write(workspace: Path, literature: bool) -> None:
    prepare(workspace)

    class Writer(KeywordBackend):
        def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
            with closing(connect_database(workspace / ".paperflow" / "state.sqlite")) as conn:
                if literature:
                    conn.execute("UPDATE ref_pages SET raw_text = raw_text || ' revised'")
                else:
                    conn.execute("CREATE TABLE unrelated_heartbeat (id INTEGER)")
                    conn.execute("INSERT INTO unrelated_heartbeat VALUES (1)")
                conn.commit()
            return super().embed_documents(texts)

    if literature:
        with pytest.raises(SearchError, match="workspace changed during indexing"):
            index_library(workspace, backend=Writer())
    else:
        index_library(workspace, backend=Writer())
