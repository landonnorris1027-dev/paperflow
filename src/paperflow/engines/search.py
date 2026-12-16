"""Local chunking, FastEmbed indexing, FTS5/sqlite-vec retrieval and RRF.

B2 owns the search index.  The MCP server and slot-bound whitelist resolution
are B4; this module accepts an explicit ``allowed_refs`` collection and applies
it to both recall paths before ranking.
"""

# ruff: noqa: RUF001

from __future__ import annotations

import gc
import json
import math
import re
import sqlite3
import time
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, cast

import sqlite_vec  # type: ignore[import-untyped]
from fastembed import TextEmbedding
from fastembed.common.model_description import ModelSource, PoolingType

from paperflow.core.db import (
    DEFAULT_EMBEDDING_DIM,
    DEFAULT_EMBEDDING_MODEL,
    SCHEMA_VERSION,
    PaperFlowError,
    connect_database,
    database_path,
    resolve_workspace,
)
from paperflow.engines.refs import normalize_text

CHUNK_TARGET_CHARS = 450
CHUNK_OVERLAP_CHARS = 80
CHUNK_CONFIG_VERSION = "2"
VECTOR_TOP_K = 20
FTS_TOP_K = 20
RRF_K = 60
MAX_TOP_K = 15

_E5_MODEL = "intfloat/multilingual-e5-small"
_BGE_M3_MODEL = "BAAI/bge-m3"
_CUSTOM_MODELS = {
    _E5_MODEL: (DEFAULT_EMBEDDING_DIM, PoolingType.MEAN, [], None),
    _BGE_M3_MODEL: (1024, PoolingType.DISABLED, ["onnx/model.onnx_data"], "sentence_embedding"),
}


class SearchError(PaperFlowError):
    """Base class for B2 indexing and retrieval failures."""

    code = "ERR_SEARCH_FAILED"
    hint = "Run `pf doctor` and retry."


class IndexNotBuilt(SearchError):
    """No chunks or vectors exist yet for this workspace."""

    code = "ERR_INDEX_NOT_BUILT"
    hint = "Run the search index job (or `pf refs index`) before searching."


class IndexIncomplete(SearchError):
    """Chunks exist but the vector index is not complete."""

    code = "ERR_INDEX_INCOMPLETE"
    hint = "Run the search index job again to complete the vector index."


class IndexModelMismatch(SearchError):
    """The persisted embedding model/dimension does not match the query model."""

    code = "ERR_INDEX_MODEL_MISMATCH"
    hint = "Run the search index job to rebuild the index with the stored model."


class EmbeddingError(SearchError):
    """The local embedding model could not be loaded or produced bad vectors."""

    code = "ERR_EMBEDDING"
    hint = "Pre-cache the FastEmbed model once or enable network access for the first download."


@dataclass(frozen=True)
class ChunkSpan:
    chunk_index: int
    char_start: int
    char_end: int
    content: str


@dataclass
class IndexReport:
    workspace: Path
    model_name: str
    dimension: int
    chunk_target_chars: int
    chunk_overlap_chars: int
    pages_processed: int = 0
    chunks_written: int = 0
    chunks_reused: int = 0
    chunks_deleted: int = 0
    vectors_written: int = 0
    vectors_reused: int = 0
    fts_rebuilt: bool = False
    model_changed: bool = False
    dimension_changed: bool = False
    chunk_config_changed: bool = False
    forced: bool = False


@dataclass(frozen=True)
class SearchIndexStatus:
    """Read-only view of the persisted hybrid index."""

    workspace: Path
    state: str
    model_name: str | None = None
    dimension: int | None = None
    table_dimension: int | None = None
    chunk_target_chars: int | None = None
    chunk_overlap_chars: int | None = None
    chunk_config_version: str | None = None
    chunk_count: int = 0
    vector_count: int = 0
    page_count: int = 0
    reference_count: int = 0
    updated_at: str | None = None
    references_with_pdf: int = 0
    missing_pdf_refs: list[str] = field(default_factory=list)
    unindexed_pdf_refs: list[str] = field(default_factory=list)
    stale_pdf_refs: list[str] = field(default_factory=list)
    status_reason: str = ""


@dataclass(frozen=True)
class SearchHit:
    cite_key: str
    page_num: int
    section_hint: str
    snippet: str
    rrf_score: float
    pdf_sha256: str
    chunk_id: int
    vector_rank: int | None
    fts_rank: int | None
    title: str = ""
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str = ""
    char_start: int | None = None
    char_end: int | None = None
    pdf_path: str | None = None
    pdf_available: bool = False
    pdf_status: str = "missing"
    match_reason: str = ""
    cited_in_section: bool = False


@dataclass(frozen=True)
class SearchResponse:
    query: str
    applied_whitelist: list[str]
    hits: list[SearchHit]
    vector_candidates: int
    fts_candidates: int


class EmbeddingBackend(Protocol):
    model_name: str
    dimension: int

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...

    def close(self) -> None: ...


class FastEmbedBackend:
    """Lazy FastEmbed CPU backend for the A1 default E5-small model."""

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        dimension: int | None = None,
        cache_dir: str | Path | None = None,
        threads: int | None = None,
        batch_size: int = 32,
        offline: bool = False,
    ) -> None:
        self.model_name = model_name
        self.dimension = dimension or _model_dimension(model_name)
        self.cache_dir = str(cache_dir) if cache_dir is not None else None
        self.threads = threads
        self.batch_size = batch_size
        self._model: TextEmbedding | None = None
        self._last_used = 0.0
        self._query_prefix = "query: " if "e5" in model_name.lower() else ""
        self._passage_prefix = "passage: " if "e5" in model_name.lower() else ""
        self.offline = offline

    @property
    def model_loaded(self) -> bool:
        return self._model is not None

    def _ensure_model(self) -> TextEmbedding:
        if self._model is None:
            _register_model(self.model_name)
            try:
                self._model = TextEmbedding(
                    model_name=self.model_name,
                    cache_dir=self.cache_dir,
                    threads=self.threads,
                    local_files_only=self.offline,
                    providers=["CPUExecutionProvider"],
                )
            except Exception as exc:
                raise EmbeddingError(
                    f"Could not load FastEmbed model {self.model_name!r}. "
                    "Pre-cache it once with network access (pf refs index) or set "
                    "FASTEMBED_CACHE_PATH to the existing cache."
                ) from exc
        return self._model

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._ensure_model()
        prefixed = [f"{self._passage_prefix}{text}" for text in texts]
        try:
            vectors = [vector for vector in model.embed(prefixed, batch_size=self.batch_size)]
        except Exception as exc:
            raise EmbeddingError(f"FastEmbed passage embedding failed: {exc}") from exc
        self._last_used = time.monotonic()
        return _validate_vectors(vectors, self.dimension)

    def embed_query(self, text: str) -> list[float]:
        model = self._ensure_model()
        try:
            vectors = [
                vector for vector in model.embed([f"{self._query_prefix}{text}"], batch_size=1)
            ]
        except Exception as exc:
            raise EmbeddingError(f"FastEmbed query embedding failed: {exc}") from exc
        self._last_used = time.monotonic()
        validated = _validate_vectors(vectors, self.dimension)
        if not validated:
            raise EmbeddingError("FastEmbed returned no query vector.")
        return validated[0]

    def close(self) -> None:
        if self._model is not None:
            self._model = None
            gc.collect()

    def maybe_unload(self, idle_seconds: float = 300.0) -> None:
        if self._model is not None and time.monotonic() - self._last_used > idle_seconds:
            self.close()


def _register_model(model_name: str) -> None:
    custom = _CUSTOM_MODELS.get(model_name)
    if custom is None or any(
        str(item["model"]) == model_name for item in TextEmbedding.list_supported_models()
    ):
        return
    dimension, pooling, additional_files, output_name = custom
    TextEmbedding.add_custom_model(
        model=model_name,
        pooling=pooling,
        normalization=True,
        sources=ModelSource(hf=model_name),
        dim=dimension,
        model_file="onnx/model.onnx",
        additional_files=additional_files,
        output_name=output_name,
    )


def _model_dimension(model_name: str) -> int:
    if model_name in _CUSTOM_MODELS:
        return _CUSTOM_MODELS[model_name][0]
    for item in TextEmbedding.list_supported_models():
        if str(item["model"]) == model_name:
            return int(item["dim"])
    raise EmbeddingError(f"Unknown FastEmbed model {model_name!r}; use a supported model.")


def _validate_vectors(vectors: Sequence[Any], dimension: int) -> list[list[float]]:
    result: list[list[float]] = []
    for vector in vectors:
        values = [float(value) for value in vector]
        if len(values) != dimension:
            raise EmbeddingError(
                f"Embedding dimension mismatch: expected {dimension}, got {len(values)}."
            )
        if not all(math.isfinite(value) for value in values):
            raise EmbeddingError("Embedding contains a non-finite value.")
        result.append(values)
    return result


def chunk_page_text(
    text: str,
    *,
    target: int = CHUNK_TARGET_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
    paragraph_ends: Sequence[int] = (),
) -> list[ChunkSpan]:
    """Split one normalised page into overlapping, sentence-aware chunks.

    The function never crosses a page boundary; callers pass a single page's
    ``normalized_text``.  Offsets always satisfy ``content == text[start:end]``.
    """

    if target < 1:
        raise ValueError("target must be positive")
    if overlap < 0 or overlap >= target:
        raise ValueError("overlap must be in [0, target)")
    stripped = text.strip()
    if not stripped:
        return []

    first = len(text) - len(text.lstrip())
    last = len(text.rstrip())
    if last - first <= target:
        return [ChunkSpan(0, first, last, text[first:last])]

    chunks: list[ChunkSpan] = []
    start = first
    while start < last:
        hard_end = min(start + target, last)
        end = last if hard_end >= last else _find_boundary(text, start, hard_end, paragraph_ends)
        while end > start and text[end - 1].isspace():
            end -= 1
        while start < end and text[start].isspace():
            start += 1
        if end > start:
            chunks.append(ChunkSpan(len(chunks), start, end, text[start:end]))
        if end >= last:
            break
        next_start = max(start + 1, end - overlap)
        while next_start < last and text[next_start].isspace():
            next_start += 1
        if next_start <= start:
            next_start = min(start + 1, last)
        start = next_start

    return chunks


def _find_boundary(
    text: str, start: int, hard_end: int, paragraph_ends: Sequence[int]
) -> int:
    lower = start + max(1, (hard_end - start) // 2)
    paragraph = bisect_right(paragraph_ends, hard_end) - 1
    if paragraph >= 0 and paragraph_ends[paragraph] >= lower:
        return paragraph_ends[paragraph]
    marks = "\u3002\uff01\uff1f\uff1b.!?;"
    punctuation = max(text.rfind(mark, lower, hard_end) for mark in marks)
    if punctuation >= 0:
        return punctuation + 1
    space = text.rfind(" ", lower, hard_end)
    return space if space > start else hard_end


def _paragraph_ends(raw: str, normalized: str) -> list[int]:
    lines = raw.replace("\r\n", "\n").replace("\r", "\n")
    parts = [
        piece for part in re.split(r"\n[^\S\n]*\n", lines)
        if (piece := normalize_text(part))
    ]
    if " ".join(parts) != normalized:
        return []
    ends = []
    offset = 0
    for part in parts[:-1]:
        offset += len(part)
        ends.append(offset)
        offset += 1
    return ends


def index_library(
    workspace: str | Path | None = None,
    *,
    backend: EmbeddingBackend | None = None,
    force: bool = False,
    chunk_target: int = CHUNK_TARGET_CHARS,
    chunk_overlap: int = CHUNK_OVERLAP_CHARS,
    batch_size: int = 32,
) -> IndexReport:
    """Build or incrementally refresh chunks, FTS rows and sqlite-vec vectors."""

    root = resolve_workspace(workspace)
    _require_workspace(root)
    if chunk_target < 1 or chunk_overlap < 0 or chunk_overlap >= chunk_target:
        raise SearchError("chunk_target/chunk_overlap are invalid")
    owned_backend = backend is None
    active = backend or FastEmbedBackend(batch_size=batch_size)
    try:
        with _open_workspace_db(root) as connection:
            source_version = connection.execute("PRAGMA data_version").fetchone()[0]
            source_fingerprint = _search_tables_fingerprint(connection)
            _assert_fts_table(connection)
            stored_model = _read_meta(connection, "embedding_model")
            stored_dimension = _meta_int(connection, "embedding_dim")
            table_dimension = _vector_table_dimension(connection)
            dimension_changed = (
                table_dimension is None
                or table_dimension != active.dimension
                or (stored_dimension is not None and stored_dimension != active.dimension)
            )
            model_changed = stored_model is None or stored_model != active.model_name
            config_changed = (
                _meta_int(connection, "chunk_target_chars") != chunk_target
                or _meta_int(connection, "chunk_overlap_chars") != chunk_overlap
                or _read_meta(connection, "chunk_config_version") != CHUNK_CONFIG_VERSION
            )
            force_vectors = force or model_changed or dimension_changed

            pages = connection.execute(
                "SELECT id, cite_key, page_num, raw_text, normalized_text "
                "FROM ref_pages ORDER BY cite_key, page_num"
            ).fetchall()
            existing = connection.execute(
                "SELECT id, cite_key, page_num, chunk_index, section_hint, content, "
                "char_start, char_end FROM ref_chunks ORDER BY cite_key, page_num, chunk_index"
            ).fetchall()
            existing_by_page: dict[tuple[str, int], list[sqlite3.Row]] = {}
            for row in existing:
                page_key = (str(row["cite_key"]), int(row["page_num"]))
                existing_by_page.setdefault(page_key, []).append(row)
            page_keys = {(str(row["cite_key"]), int(row["page_num"])) for row in pages}

            indexed_pages = _indexed_page_counts(connection) if not config_changed else {}
            built_pages: list[tuple[int, int]] = []
            deleted_rows: list[sqlite3.Row] = []
            reused_rows: list[sqlite3.Row] = []
            new_chunks: list[tuple[str, int, int, str, str, int, int]] = []
            for page in pages:
                cite_key = str(page["cite_key"])
                page_num = int(page["page_num"])
                current_rows = existing_by_page.get((cite_key, page_num), [])
                page_id = int(page["id"])
                if indexed_pages.get(page_id) == len(current_rows):
                    reused_rows.extend(current_rows)
                    continue

                normalized = str(page["normalized_text"])
                desired = chunk_page_text(
                    normalized,
                    target=chunk_target,
                    overlap=chunk_overlap,
                    paragraph_ends=_paragraph_ends(str(page["raw_text"]), normalized),
                )
                built_pages.append((page_id, len(desired)))
                deleted_rows.extend(current_rows)
                for span in desired:
                    new_chunks.append(
                        (
                            cite_key,
                            page_num,
                            span.chunk_index,
                            "",
                            span.content,
                            span.char_start,
                            span.char_end,
                        )
                    )

            for key, rows in existing_by_page.items():
                if key not in page_keys:
                    deleted_rows.extend(rows)

            vector_ids = (
                {
                    int(row[0])
                    for row in connection.execute(
                        "SELECT chunk_id FROM ref_chunks_vec"
                    ).fetchall()
                }
                if table_dimension is not None
                else set()
            )
            embed_targets: list[tuple[str, object]] = []
            embed_texts: list[str] = []
            for row in reused_rows:
                chunk_id = int(row["id"])
                if force_vectors or chunk_id not in vector_ids:
                    embed_targets.append(("existing", chunk_id))
                    embed_texts.append(str(row["content"]))
            for cite_key, page_num, chunk_index, _section, content, _start, _end in new_chunks:
                embed_targets.append(("new", (cite_key, page_num, chunk_index)))
                embed_texts.append(content)

            vectors = active.embed_documents(embed_texts) if embed_texts else []
            if len(vectors) != len(embed_targets):
                raise EmbeddingError(
                    f"Embedding count mismatch: expected {len(embed_targets)}, got {len(vectors)}."
                )
            vector_by_target = dict(zip(embed_targets, vectors, strict=True))

            deleted_ids = [int(row["id"]) for row in deleted_rows]
            orphan_vectors = vector_ids - {int(row["id"]) for row in existing}
            report = IndexReport(
                workspace=root,
                model_name=active.model_name,
                dimension=active.dimension,
                chunk_target_chars=chunk_target,
                chunk_overlap_chars=chunk_overlap,
                pages_processed=len(pages),
                chunks_written=len(new_chunks),
                chunks_reused=len(reused_rows),
                chunks_deleted=len(deleted_rows),
                vectors_written=len(embed_targets),
                vectors_reused=sum(
                    1
                    for row in reused_rows
                    if not force_vectors and int(row["id"]) in vector_ids
                ),
                fts_rebuilt=bool(deleted_ids or new_chunks or config_changed or orphan_vectors),
                model_changed=model_changed,
                dimension_changed=dimension_changed,
                chunk_config_changed=config_changed,
                forced=force,
            )

            connection.execute("BEGIN IMMEDIATE")
            try:
                if (
                    connection.execute("PRAGMA data_version").fetchone()[0] != source_version
                    and _search_tables_fingerprint(connection) != source_fingerprint
                ):
                    raise SearchError(
                        "The workspace changed during indexing; rerun `pf refs index`."
                    )
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS ref_indexed_pages ("
                    "page_id INTEGER PRIMARY KEY REFERENCES ref_pages(id) ON DELETE CASCADE, "
                    "chunk_count INTEGER NOT NULL)"
                )
                connection.executemany(
                    "INSERT INTO ref_indexed_pages VALUES (?, ?) "
                    "ON CONFLICT(page_id) DO UPDATE SET chunk_count = excluded.chunk_count",
                    built_pages,
                )
                if dimension_changed:
                    _recreate_vector_table(connection, active.dimension)
                elif force_vectors:
                    connection.execute("DELETE FROM ref_chunks_vec")

                if not dimension_changed and not force_vectors:
                    connection.executemany(
                        "DELETE FROM ref_chunks_vec WHERE chunk_id = ?",
                        [(chunk_id,) for chunk_id in orphan_vectors.union(deleted_ids)],
                    )
                if deleted_ids:
                    connection.executemany(
                        "DELETE FROM ref_chunks WHERE id = ?",
                        [(chunk_id,) for chunk_id in deleted_ids],
                    )

                inserted: dict[tuple[str, int, int], int] = {}
                for (
                    cite_key,
                    page_num,
                    chunk_index,
                    section_hint,
                    content,
                    start,
                    end,
                ) in new_chunks:
                    cursor = connection.execute(
                        "INSERT INTO ref_chunks"
                        "(cite_key, page_num, chunk_index, section_hint, content, "
                        "char_start, char_end) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (
                            cite_key,
                            page_num,
                            chunk_index,
                            section_hint,
                            content,
                            start,
                            end,
                        ),
                    )
                    if cursor.lastrowid is None:
                        raise SearchError("SQLite did not return a chunk row id.")
                    inserted[(cite_key, page_num, chunk_index)] = int(cursor.lastrowid)

                if report.fts_rebuilt:
                    connection.execute(
                        "INSERT INTO ref_chunks_fts(ref_chunks_fts) VALUES('rebuild')"
                    )

                inserted_vectors = 0
                for row in reused_rows:
                    chunk_id = int(row["id"])
                    if force_vectors or chunk_id not in vector_ids:
                        vector = vector_by_target.get(("existing", chunk_id))
                        if vector is None:
                            raise EmbeddingError(f"Missing vector for reused chunk {chunk_id}.")
                        _insert_vector(connection, chunk_id, vector)
                        inserted_vectors += 1
                for inserted_key, chunk_id in inserted.items():
                    vector = vector_by_target.get(("new", inserted_key))
                    if vector is None:
                        raise EmbeddingError(f"Missing vector for new chunk {inserted_key}.")
                    _insert_vector(connection, chunk_id, vector)
                    inserted_vectors += 1
                report.vectors_written = inserted_vectors

                _write_meta(connection, "embedding_model", active.model_name)
                _write_meta(connection, "embedding_dim", str(active.dimension))
                _write_meta(connection, "chunk_target_chars", str(chunk_target))
                _write_meta(connection, "chunk_overlap_chars", str(chunk_overlap))
                _write_meta(connection, "chunk_config_version", CHUNK_CONFIG_VERSION)
                _write_meta(
                    connection,
                    "index_updated_at",
                    datetime.now(UTC).isoformat(timespec="microseconds"),
                )
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

            return report
    finally:
        if owned_backend:
            active.close()


def _pdf_status_for_row(
    root: Path,
    pdf_path_raw: object,
    pdf_sha_raw: object,
) -> tuple[str | None, bool, str]:
    pdf_path_str = str(pdf_path_raw or "").strip()
    pdf_sha = str(pdf_sha_raw or "").strip()
    if not pdf_sha:
        if pdf_path_str:
            candidate = Path(pdf_path_str)
            disk_path = candidate if candidate.is_absolute() else root / candidate
            return (pdf_path_str, False, "missing_file" if not disk_path.is_file() else "missing")
        return None, False, "missing"
    if pdf_path_str:
        candidate = Path(pdf_path_str)
        disk_path = candidate if candidate.is_absolute() else root / candidate
        if not disk_path.is_file():
            return pdf_path_str, False, "missing_file"
    return pdf_path_str or None, True, "available"


def inspect_search_index(workspace: str | Path | None = None) -> SearchIndexStatus:
    """Inspect chunk/vector metadata without loading an embedding model."""

    root = resolve_workspace(workspace)
    if not database_path(root).is_file():
        return SearchIndexStatus(
            workspace=root,
            state="uninitialized",
            status_reason="工作区文献数据库尚未初始化。",
        )

    with _open_workspace_db(root) as connection:
        connection.execute("BEGIN")
        _assert_fts_table(connection)
        stored_model = _read_meta(connection, "embedding_model")
        stored_dimension = _meta_int(connection, "embedding_dim")
        table_dimension = _vector_table_dimension(connection)
        chunk_count = int(connection.execute("SELECT count(*) FROM ref_chunks").fetchone()[0])
        vector_count = (
            int(connection.execute("SELECT count(*) FROM ref_chunks_vec").fetchone()[0])
            if table_dimension is not None
            else 0
        )
        page_count = int(connection.execute("SELECT count(*) FROM ref_pages").fetchone()[0])
        ref_rows = connection.execute(
            "SELECT cite_key, pdf_path, pdf_sha256 FROM references_meta ORDER BY cite_key"
        ).fetchall()
        reference_count = len(ref_rows)
        config_version = _read_meta(connection, "chunk_config_version")

        missing_pdf_refs: list[str] = []
        missing_disk_pdf_refs: set[str] = set()
        valid_pdf_sha_by_ref: dict[str, str] = {}
        meta_keys: set[str] = set()
        for row in ref_rows:
            cite_key = str(row["cite_key"])
            meta_keys.add(cite_key)
            _, pdf_ok, pdf_stat = _pdf_status_for_row(root, row["pdf_path"], row["pdf_sha256"])
            if pdf_ok:
                valid_pdf_sha_by_ref[cite_key] = str(row["pdf_sha256"] or "")
            else:
                missing_pdf_refs.append(cite_key)
                if pdf_stat == "missing_file":
                    missing_disk_pdf_refs.add(cite_key)

        references_with_pdf = len(valid_pdf_sha_by_ref)
        page_rows = connection.execute(
            "SELECT cite_key, page_num, pdf_sha256, trim(normalized_text) AS trimmed_text "
            "FROM ref_pages"
        ).fetchall()
        chunk_page_keys = {
            (str(row[0]), int(row[1]))
            for row in connection.execute(
                "SELECT DISTINCT cite_key, page_num FROM ref_chunks"
            ).fetchall()
        }
        chunk_refs = {key for key, _page in chunk_page_keys}
        page_shas_by_ref: dict[str, set[str]] = {}
        all_page_keys: set[tuple[str, int]] = set()
        pages_missing_chunks: set[str] = set()
        for row in page_rows:
            cite_key = str(row["cite_key"])
            page_num = int(row["page_num"])
            all_page_keys.add((cite_key, page_num))
            page_shas_by_ref.setdefault(cite_key, set()).add(str(row["pdf_sha256"] or ""))
            if str(row["trimmed_text"] or "") and (cite_key, page_num) not in chunk_page_keys:
                pages_missing_chunks.add(cite_key)

        unindexed_set: set[str] = set(pages_missing_chunks & meta_keys)
        for cite_key, expected_sha in valid_pdf_sha_by_ref.items():
            seen_shas = page_shas_by_ref.get(cite_key)
            if not seen_shas or expected_sha not in seen_shas:
                unindexed_set.add(cite_key)

        stale_set: set[str] = {
            cite_key
            for cite_key, page_num in chunk_page_keys
            if (cite_key, page_num) not in all_page_keys or cite_key not in meta_keys
        }
        stale_set.update(chunk_refs & missing_disk_pdf_refs)

        unindexed_pdf_refs = sorted(unindexed_set)
        stale_pdf_refs = sorted(stale_set)

        if chunk_count == 0:
            state = "empty"
            if reference_count == 0:
                reason = "资料库尚无已导入文献。"
            elif references_with_pdf == 0:
                reason = "已导入题录，但暂无有效本地 PDF。"
            else:
                reason = "文献索引尚未建立。"
        elif (
            stored_model is None
            or stored_dimension is None
            or table_dimension is None
            or stored_dimension != table_dimension
        ):
            state = "model_mismatch"
            reason = "当前向量维度与本地模型配置不一致，需要重建索引。"
        elif config_version != CHUNK_CONFIG_VERSION:
            state = "stale"
            reason = "分块参数已更新，需要重建索引。"
        elif vector_count != chunk_count:
            state = "incomplete"
            reason = "向量索引不完整，需要重新建立索引以补全缺漏向量。"
        elif unindexed_pdf_refs or stale_pdf_refs:
            state = "stale"
            reason = "部分新增、变更或已移除文献尚未同步至索引。"
        else:
            state = "ready"
            reason = "文献索引已就绪。"

        return SearchIndexStatus(
            workspace=root,
            state=state,
            model_name=stored_model,
            dimension=stored_dimension,
            table_dimension=table_dimension,
            chunk_target_chars=_meta_int(connection, "chunk_target_chars"),
            chunk_overlap_chars=_meta_int(connection, "chunk_overlap_chars"),
            chunk_config_version=config_version,
            chunk_count=chunk_count,
            vector_count=vector_count,
            page_count=page_count,
            reference_count=reference_count,
            updated_at=_read_meta(connection, "index_updated_at"),
            references_with_pdf=references_with_pdf,
            missing_pdf_refs=missing_pdf_refs,
            unindexed_pdf_refs=unindexed_pdf_refs,
            stale_pdf_refs=stale_pdf_refs,
            status_reason=reason,
        )


def search_library(
    workspace: str | Path | None,
    query: str,
    *,
    allowed_refs: Sequence[str] | None = None,
    top_k: int = 5,
    backend: EmbeddingBackend | None = None,
    section_cited_refs: Sequence[str] | None = None,
) -> SearchResponse:
    """Hybrid FTS5 + sqlite-vec retrieval fused by reciprocal rank fusion."""

    root = resolve_workspace(workspace)
    _require_workspace(root)
    if not query.strip():
        raise SearchError("Search query must not be empty.")
    if not 1 <= top_k <= MAX_TOP_K:
        raise SearchError(f"top_k must be between 1 and {MAX_TOP_K}.")

    if allowed_refs is not None and not allowed_refs:
        return SearchResponse(query, [], [], 0, 0)

    section_ref_set = set(section_cited_refs or ())
    owned_backend = backend is None
    active = backend or FastEmbedBackend()
    try:
        with _open_workspace_db(root) as connection:
            connection.execute("BEGIN")
            _assert_fts_table(connection)
            available = {
                str(row[0]) for row in connection.execute("SELECT cite_key FROM references_meta")
            }
            requested = set(allowed_refs) if allowed_refs is not None else None
            applied = sorted(available if requested is None else available & requested)
            if not applied:
                return SearchResponse(query, [], [], 0, 0)

            stored_model = _read_meta(connection, "embedding_model")
            stored_dimension = _meta_int(connection, "embedding_dim")
            table_dimension = _vector_table_dimension(connection)
            if stored_model != active.model_name or stored_dimension != active.dimension:
                raise IndexModelMismatch(
                    "The index was built with model "
                    f"{stored_model!r} ({stored_dimension} dims), but search requested "
                    f"{active.model_name!r} ({active.dimension} dims). Re-run `pf refs index`."
                )
            if table_dimension != active.dimension:
                raise IndexModelMismatch(
                    f"ref_chunks_vec has dimension {table_dimension}, expected {active.dimension}."
                )

            chunk_count = int(
                connection.execute("SELECT count(*) FROM ref_chunks").fetchone()[0]
            )
            if chunk_count == 0 or _read_meta(
                connection, "chunk_config_version"
            ) != CHUNK_CONFIG_VERSION:
                raise IndexNotBuilt("No current search index found. Run `pf refs index` first.")
            vector_count = int(
                connection.execute("SELECT count(*) FROM ref_chunks_vec").fetchone()[0]
            )
            if vector_count != chunk_count:
                raise IndexIncomplete(
                    f"Vector index has {vector_count} rows for {chunk_count} chunks. "
                    "Run `pf refs index` to complete it."
                )

            placeholders = ",".join("?" for _ in applied)
            fts_query = _build_fts_query(query)
            fts_rows = []
            if fts_query is not None:
                fts_sql = f"""
                    SELECT c.id AS chunk_id, c.cite_key, c.page_num, c.section_hint,
                           c.content, c.char_start, c.char_end,
                           r.title, r.authors_json, r.year, r.venue, r.pdf_path, r.pdf_sha256
                    FROM ref_chunks_fts
                    JOIN ref_chunks AS c ON c.id = ref_chunks_fts.rowid
                    JOIN references_meta AS r ON r.cite_key = c.cite_key
                    WHERE ref_chunks_fts MATCH ? AND c.cite_key IN ({placeholders})
                    ORDER BY bm25(ref_chunks_fts)
                    LIMIT ?
                """
                try:
                    fts_rows = connection.execute(
                        fts_sql, (fts_query, *applied, FTS_TOP_K)
                    ).fetchall()
                except sqlite3.OperationalError as exc:
                    raise SearchError(f"FTS5 query failed: {exc}") from exc

            query_vector = active.embed_query(query)
            vector_sql = f"""
                SELECT v.chunk_id, v.distance, c.cite_key, c.page_num,
                       c.section_hint, c.content, c.char_start, c.char_end,
                       r.title, r.authors_json, r.year, r.venue, r.pdf_path, r.pdf_sha256
                FROM ref_chunks_vec AS v
                JOIN ref_chunks AS c ON c.id = v.chunk_id
                JOIN references_meta AS r ON r.cite_key = c.cite_key
                WHERE v.embedding MATCH ? AND k = ?
                  AND v.chunk_id IN (
                      SELECT id FROM ref_chunks WHERE cite_key IN ({placeholders})
                  )
                ORDER BY v.distance
                LIMIT ?
            """
            try:
                vector_rows = connection.execute(
                    vector_sql,
                    (
                        sqlite_vec.serialize_float32(query_vector),
                        VECTOR_TOP_K,
                        *applied,
                        VECTOR_TOP_K,
                    ),
                ).fetchall()
            except sqlite3.OperationalError as exc:
                raise SearchError(f"sqlite-vec query failed: {exc}") from exc

            combined: dict[int, dict[str, object]] = {}
            for rank, row in enumerate(fts_rows, 1):
                chunk_id = int(row["chunk_id"])
                entry = combined.setdefault(chunk_id, _hit_fields(row, root, section_ref_set))
                entry["fts_rank"] = rank
                entry["rrf_score"] = cast(float, entry["rrf_score"]) + 1.0 / (RRF_K + rank)
            for rank, row in enumerate(vector_rows, 1):
                chunk_id = int(row["chunk_id"])
                entry = combined.setdefault(chunk_id, _hit_fields(row, root, section_ref_set))
                entry["vector_rank"] = rank
                entry["rrf_score"] = cast(float, entry["rrf_score"]) + 1.0 / (RRF_K + rank)

            hits = [
                SearchHit(
                    cite_key=str(entry["cite_key"]),
                    page_num=cast(int, entry["page_num"]),
                    section_hint=cast(str, entry["section_hint"]),
                    snippet=cast(str, entry["snippet"]),
                    rrf_score=cast(float, entry["rrf_score"]),
                    pdf_sha256=cast(str, entry["pdf_sha256"]),
                    chunk_id=cast(int, entry["chunk_id"]),
                    vector_rank=cast(int | None, entry["vector_rank"]),
                    fts_rank=cast(int | None, entry["fts_rank"]),
                    title=cast(str, entry["title"]),
                    authors=cast(list[str], entry["authors"]),
                    year=cast(int | None, entry["year"]),
                    venue=cast(str, entry["venue"]),
                    char_start=cast(int | None, entry["char_start"]),
                    char_end=cast(int | None, entry["char_end"]),
                    pdf_path=cast(str | None, entry["pdf_path"]),
                    pdf_available=cast(bool, entry["pdf_available"]),
                    pdf_status=cast(str, entry["pdf_status"]),
                    match_reason=_describe_match_reason(
                        cast(int | None, entry["vector_rank"]),
                        cast(int | None, entry["fts_rank"]),
                    ),
                    cited_in_section=cast(bool, entry["cited_in_section"]),
                )
                for entry in combined.values()
            ]
            hits.sort(
                key=lambda hit: (
                    -hit.rrf_score,
                    hit.cite_key,
                    hit.page_num,
                    hit.chunk_id,
                )
            )
            return SearchResponse(
                query=query,
                applied_whitelist=applied,
                hits=hits[:top_k],
                vector_candidates=len(vector_rows),
                fts_candidates=len(fts_rows),
            )
    finally:
        if owned_backend:
            active.close()


def _describe_match_reason(vector_rank: int | None, fts_rank: int | None) -> str:
    if vector_rank is not None and fts_rank is not None:
        return "关键词与语义联合命中"
    if fts_rank is not None:
        return "关键词全文命中"
    if vector_rank is not None:
        return "语义相似度命中"
    return ""


def _parse_authors(raw: object) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(str(raw))
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if str(item).strip()]


def _hit_fields(
    row: sqlite3.Row,
    root: Path,
    section_ref_set: set[str],
) -> dict[str, object]:
    cite_key = str(row["cite_key"])
    pdf_path, pdf_available, pdf_status = _pdf_status_for_row(
        root, row["pdf_path"], row["pdf_sha256"]
    )
    raw_year = row["year"]
    year_val: int | None = None
    if isinstance(raw_year, int):
        year_val = raw_year
    elif raw_year is not None and str(raw_year).strip().isdigit():
        year_val = int(str(raw_year).strip())
    return {
        "cite_key": cite_key,
        "page_num": int(row["page_num"]),
        "section_hint": str(row["section_hint"] or ""),
        "snippet": str(row["content"]),
        "rrf_score": 0.0,
        "pdf_sha256": str(row["pdf_sha256"] or ""),
        "chunk_id": int(row["chunk_id"]),
        "vector_rank": None,
        "fts_rank": None,
        "title": str(row["title"] or ""),
        "authors": _parse_authors(row["authors_json"]),
        "year": year_val,
        "venue": str(row["venue"] or ""),
        "char_start": int(row["char_start"]) if row["char_start"] is not None else None,
        "char_end": int(row["char_end"]) if row["char_end"] is not None else None,
        "pdf_path": pdf_path,
        "pdf_available": pdf_available,
        "pdf_status": pdf_status,
        "cited_in_section": cite_key in section_ref_set,
    }


def _build_fts_query(query: str) -> str | None:
    tokens = [token for token in re.split(r"\s+", query.strip()) if token]
    if not tokens:
        return None
    return " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)


def _insert_vector(connection: sqlite3.Connection, chunk_id: int, vector: Sequence[float]) -> None:
    connection.execute(
        "INSERT INTO ref_chunks_vec(chunk_id, embedding) VALUES (?, ?)",
        (chunk_id, sqlite_vec.serialize_float32([float(value) for value in vector])),
    )


def _require_workspace(root: Path) -> None:
    if not database_path(root).is_file():
        raise SearchError(
            f"Workspace is not initialized: {root}. Run `pf init --workspace` first."
        )


@contextmanager
def _open_workspace_db(root: Path) -> Iterator[sqlite3.Connection]:
    try:
        with closing(connect_database(database_path(root))) as connection:
            version = connection.execute(
                "SELECT value FROM system_meta WHERE key = 'schema_version'"
            ).fetchone()
            if version is None or version[0] != SCHEMA_VERSION:
                found = version[0] if version is not None else None
                raise SearchError(
                    f"Workspace schema version is {found!r}; expected {SCHEMA_VERSION!r}."
                )
            yield connection
    except sqlite3.Error as exc:
        raise SearchError(
            f"Search database operation failed at {database_path(root)}: {exc}"
        ) from exc


def _assert_fts_table(connection: sqlite3.Connection) -> None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ref_chunks_fts'"
    ).fetchone()
    if row is None:
        raise SearchError("ref_chunks_fts is missing; run `pf init` on this workspace.")


def _indexed_page_counts(connection: sqlite3.Connection) -> dict[int, int]:
    exists = connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'ref_indexed_pages'"
    ).fetchone()
    if exists is None:
        return {}
    return dict(connection.execute("SELECT page_id, chunk_count FROM ref_indexed_pages").fetchall())


def _search_tables_fingerprint(connection: sqlite3.Connection) -> tuple[Any, ...]:
    """Snapshot literature/index table state so unrelated DB writes do not abort indexing."""
    refs = tuple(
        (str(r[0]), str(r[1] or ""), str(r[2] or ""))
        for r in connection.execute(
            "SELECT cite_key, pdf_sha256, pdf_path FROM references_meta ORDER BY cite_key"
        ).fetchall()
    )
    pages = tuple(
        (int(r[0]), str(r[1]), int(r[2]), str(r[3]), hash(r[4]), hash(r[5]))
        for r in connection.execute(
            "SELECT id, cite_key, page_num, pdf_sha256, raw_text, normalized_text "
            "FROM ref_pages ORDER BY id"
        )
    )
    chunk_stat = tuple(
        int(x)
        for x in (
            connection.execute(
                "SELECT count(*), coalesce(max(id), 0) FROM ref_chunks"
            ).fetchone()
            or (0, 0)
        )
    )
    has_indexed = (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ref_indexed_pages'"
        ).fetchone()
        is not None
    )
    indexed_row = (
        connection.execute(
            "SELECT count(*), coalesce(sum(chunk_count), 0) FROM ref_indexed_pages"
        ).fetchone()
        if has_indexed
        else None
    )
    indexed_stat = tuple(int(x) for x in indexed_row) if indexed_row is not None else ()
    meta_rows = tuple(
        (str(r[0]), str(r[1]))
        for r in connection.execute(
            "SELECT key, value FROM system_meta "
            "WHERE key IN ('embedding_model', 'embedding_dim', 'chunk_target_chars', "
            "'chunk_overlap_chars', 'chunk_config_version', 'index_updated_at') "
            "ORDER BY key"
        ).fetchall()
    )
    return (refs, pages, chunk_stat, indexed_stat, meta_rows)


def _read_meta(connection: sqlite3.Connection, key: str) -> str | None:
    row = connection.execute("SELECT value FROM system_meta WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row is not None else None


def _meta_int(connection: sqlite3.Connection, key: str) -> int | None:
    value = _read_meta(connection, key)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _write_meta(connection: sqlite3.Connection, key: str, value: str) -> None:
    connection.execute(
        "INSERT INTO system_meta(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')",
        (key, value),
    )


def _vector_table_dimension(connection: sqlite3.Connection) -> int | None:
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'ref_chunks_vec'"
    ).fetchone()
    if row is None or row[0] is None:
        return None
    match = re.search(r"\bembedding\s+float\[(\d+)\]", str(row[0]), re.I | re.S)
    if match is None:
        raise SearchError("ref_chunks_vec has no float embedding column.")
    return int(match.group(1))


def _recreate_vector_table(connection: sqlite3.Connection, dimension: int) -> None:
    connection.execute("DROP TABLE IF EXISTS ref_chunks_vec")
    connection.execute(
        "CREATE VIRTUAL TABLE ref_chunks_vec USING vec0("
        "chunk_id INTEGER PRIMARY KEY, "
        f"embedding float[{dimension}] distance_metric=cosine)"
    )


__all__ = [
    "CHUNK_OVERLAP_CHARS",
    "CHUNK_TARGET_CHARS",
    "FTS_TOP_K",
    "MAX_TOP_K",
    "RRF_K",
    "VECTOR_TOP_K",
    "ChunkSpan",
    "EmbeddingBackend",
    "EmbeddingError",
    "FastEmbedBackend",
    "IndexIncomplete",
    "IndexModelMismatch",
    "IndexNotBuilt",
    "IndexReport",
    "SearchError",
    "SearchHit",
    "SearchIndexStatus",
    "SearchResponse",
    "chunk_page_text",
    "index_library",
    "inspect_search_index",
    "search_library",
]
