"""Process-wide search runtime for the web workbench.

It mirrors the MCP server's model lifecycle: one lazily created
``FastEmbedBackend`` is reused across index jobs and searches, a model change
closes the old backend, and an idle model is released after the configured
timeout.  A re-entrant lock serialises model use because FastEmbed's ONNX
session is shared by the single-worker job executor and request threads.
"""

from __future__ import annotations

import threading
from dataclasses import asdict
from pathlib import Path

from paperflow.api.jobs import Job
from paperflow.core.db import DEFAULT_EMBEDDING_MODEL
from paperflow.engines.search import (
    FastEmbedBackend,
    IndexReport,
    SearchResponse,
    index_library,
    inspect_search_index,
    search_library,
)

MODEL_IDLE_SECONDS = 300.0


class SearchRuntime:
    """Reuse one embedding backend per bound workspace."""

    def __init__(
        self,
        workspace: Path,
        *,
        offline: bool = False,
        idle_seconds: float = MODEL_IDLE_SECONDS,
    ) -> None:
        self.workspace = workspace
        self.offline = offline
        self.idle_seconds = idle_seconds
        self._lock = threading.RLock()
        self._backend: FastEmbedBackend | None = None

    def snapshot(self) -> dict[str, object]:
        index = inspect_search_index(self.workspace)
        backend = self._backend
        loaded_model = backend.model_name if backend is not None and backend.model_loaded else None
        return {
            "offline": self.offline,
            "model_loaded": loaded_model is not None,
            "loaded_model": loaded_model,
            "idle_unload_seconds": self.idle_seconds,
            "index": {
                "state": index.state,
                "ready": index.state == "ready",
                "model_name": index.model_name,
                "dimension": index.dimension,
                "table_dimension": index.table_dimension,
                "chunk_target_chars": index.chunk_target_chars,
                "chunk_overlap_chars": index.chunk_overlap_chars,
                "chunk_config_version": index.chunk_config_version,
                "chunks": index.chunk_count,
                "vectors": index.vector_count,
                "pages": index.page_count,
                "references": index.reference_count,
                "references_with_pdf": index.references_with_pdf,
                "missing_pdf_refs": index.missing_pdf_refs,
                "unindexed_pdf_refs": index.unindexed_pdf_refs,
                "stale_pdf_refs": index.stale_pdf_refs,
                "status_reason": index.status_reason,
                "updated_at": index.updated_at,
            },
        }

    def index(self, *, force: bool = False, job: Job | None = None) -> dict[str, object]:
        with self._lock:
            model_name = self._current_model_name()
            if job is not None:
                job.log(f"使用模型 {model_name}。")
            backend = self._backend_for(model_name)
            report = index_library(self.workspace, backend=backend, force=force)
            if job is not None:
                job.log(_report_log(report))
            return _report_payload(report)

    def search(
        self,
        query: str,
        *,
        allowed_refs: list[str],
        top_k: int,
        section_cited_refs: list[str] | None = None,
    ) -> SearchResponse:
        if not allowed_refs:
            # The engine returns an empty response without loading the model.
            return search_library(
                self.workspace,
                query,
                allowed_refs=[],
                top_k=top_k,
                section_cited_refs=section_cited_refs,
            )
        with self._lock:
            backend = self._backend_for(self._current_model_name())
            return search_library(
                self.workspace,
                query,
                allowed_refs=allowed_refs,
                top_k=top_k,
                backend=backend,
                section_cited_refs=section_cited_refs,
            )

    def maybe_unload(self) -> None:
        if not self._lock.acquire(blocking=False):
            return
        try:
            if self._backend is not None:
                self._backend.maybe_unload(self.idle_seconds)
        finally:
            self._lock.release()

    def close(self) -> None:
        with self._lock:
            if self._backend is not None:
                self._backend.close()
                self._backend = None

    def _current_model_name(self) -> str:
        status = inspect_search_index(self.workspace)
        return status.model_name or DEFAULT_EMBEDDING_MODEL

    def _backend_for(self, model_name: str) -> FastEmbedBackend:
        if self._backend is None or self._backend.model_name != model_name:
            if self._backend is not None:
                self._backend.close()
            self._backend = FastEmbedBackend(model_name=model_name, offline=self.offline)
        return self._backend


def _report_payload(report: IndexReport) -> dict[str, object]:
    payload = asdict(report)
    payload["workspace"] = str(report.workspace)
    return payload


def _report_log(report: IndexReport) -> str:
    return (
        f"扫描 {report.pages_processed} 页; 切片写入 {report.chunks_written}, "
        f"复用 {report.chunks_reused}, 删除 {report.chunks_deleted}; "
        f"向量写入 {report.vectors_written}, 复用 {report.vectors_reused}; "
        f"模型 {report.model_name} ({report.dimension} 维)."
    )


__all__ = ["MODEL_IDLE_SECONDS", "SearchRuntime"]
