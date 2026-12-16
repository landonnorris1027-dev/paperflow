"""HTTP adapters for index jobs and v1/v2 hybrid literature search."""

# ruff: noqa: RUF001

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import JobManager
from paperflow.api.search_runtime import SearchRuntime
from paperflow.audit_async import _extract_cite_keys
from paperflow.core.models import DocumentSourceMode
from paperflow.drafting import DocumentError, DocumentState, load_document
from paperflow.engines.outline import (
    DEFAULT_OUTLINE_PATH,
    OutlineError,
    load_outline,
)
from paperflow.engines.refs import list_references
from paperflow.engines.search import inspect_search_index

SlotId = Annotated[
    str,
    StringConstraints(min_length=1, strip_whitespace=True, pattern=r"^[^/\\]+$"),
]
SectionId = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
QueryText = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
RefKey = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
SearchScope = Literal["workspace", "selected", "section", "slot"]


class IndexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot_id: SlotId | None = None
    scope: SearchScope | None = None
    section_id: SectionId | None = None
    query: QueryText
    allowed_refs: list[RefKey] | None = None
    top_k: int = Field(default=5, ge=1, le=15)


def _load_doc_optional(root: WorkspaceBinding) -> DocumentState | None:
    try:
        return load_document(root.workspace)
    except DocumentError:
        return None


def _extract_section_refs(doc: DocumentState, section_id: str, known_keys: set[str]) -> list[str]:
    target = next((sec for sec in doc.sections if sec.section_id == section_id), None)
    if target is None:
        raise ApiError(
            "ERR_DOC_SECTION_NOT_FOUND",
            f"未找到章节：{section_id!r}。",
            "请刷新文稿大纲后重新选择章节。",
            status_code=404,
            details={"section_id": section_id},
        )
    text = doc.file_contents.get(target.file_path, "")
    lines = text.split("\n")
    chunk = "\n".join(lines[target.start_line - 1 : target.end_line])
    return [key for key in _extract_cite_keys(chunk) if key in known_keys]


def search_router(
    binding: WorkspaceBinding,
    runtime: SearchRuntime,
    jobs: JobManager,
) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["search"])

    @router.post("/search/index", status_code=202)
    def start_index(body: IndexRequest | None = None) -> dict[str, object]:
        force = body.force if body is not None else False
        job = jobs.submit(
            "search_index",
            lambda current: runtime.index(force=force, job=current),
        )
        return {"ok": True, "job": job}

    @router.get("/jobs/{job_id}")
    def job_status(job_id: str) -> dict[str, object]:
        job = jobs.get(job_id)
        if job is None:
            raise ApiError(
                "ERR_JOB_NOT_FOUND",
                f"Job {job_id!r} is not known to this server process.",
                "Start a new index job from /search; jobs do not survive a restart.",
                status_code=404,
            )
        return {"ok": True, "job": job}

    @router.get("/search/status")
    def search_status() -> dict[str, object]:
        return {
            "ok": True,
            **runtime.snapshot(),
            "last_job": jobs.latest("search_index"),
        }

    @router.post("/search")
    def search(body: SearchRequest) -> dict[str, object]:
        root = binding.workspace
        if body.slot_id is not None:
            if body.scope is not None and body.scope != "slot":
                raise ApiError(
                    "ERR_SEARCH_SCOPE_CONFLICT",
                    "slot_id 不能与非 slot 检索范围混用。",
                    "新版文稿检索请省略 slot_id；旧稿槽位检索请使用 scope='slot'。",
                    status_code=422,
                )
            try:
                outline = load_outline(root)
            except OutlineError as exc:
                exists = (root / DEFAULT_OUTLINE_PATH).is_file()
                raise ApiError(
                    "ERR_OUTLINE_INVALID" if exists else "ERR_OUTLINE_MISSING",
                    str(exc),
                    "修复 prewrite/outline.yaml 后重新检索。",
                    status_code=422 if exists else 404,
                ) from exc
            slot = outline.slots.get(body.slot_id)
            if slot is None:
                raise ApiError(
                    "ERR_SLOT_NOT_FOUND",
                    f"Slot {body.slot_id!r} is not declared in prewrite/outline.yaml.",
                    "Use a slot id returned by GET /api/slots.",
                    status_code=404,
                    details={"slot_id": body.slot_id},
                )

            whitelist = list(slot.allowed_refs)
            requested = (
                None if body.allowed_refs is None else list(dict.fromkeys(body.allowed_refs))
            )
            if requested is None:
                applied = whitelist
            else:
                requested_set = set(requested)
                applied = [key for key in whitelist if key in requested_set]
            ignored = sorted(set(requested or ()) - set(whitelist))

            response = runtime.search(body.query, allowed_refs=applied, top_k=body.top_k)
            return {
                "ok": True,
                "slot_id": body.slot_id,
                "scope": "slot",
                "section_id": None,
                "query": response.query,
                "top_k": body.top_k,
                "slot_whitelist": whitelist,
                "requested_allowed_refs": requested,
                "ignored_allowed_refs": ignored,
                "narrowed_by_client": requested is not None,
                "applied_whitelist": response.applied_whitelist,
                "section_cited_refs": [],
                "missing_pdf_refs": [],
                "unindexed_pdf_refs": [],
                "stale_pdf_refs": [],
                "index_state": (
                    "ready"
                    if response.applied_whitelist
                    else inspect_search_index(root).state
                ),
                "status_reason": "ok" if response.hits else "no_hits",
                "total_hits": len(response.hits),
                "vector_candidates": response.vector_candidates,
                "fts_candidates": response.fts_candidates,
                "hits": [asdict(hit) for hit in response.hits],
            }

        # Pure v2 manuscript / workspace search (reject legacy v1 without slot_id)
        doc = _load_doc_optional(binding)
        if doc is not None and doc.source_mode is DocumentSourceMode.V1_READONLY_COMPAT:
            raise ApiError(
                "ERR_SLOT_CONTEXT",
                "旧稿只读兼容模式仍执行槽位白名单授权，必须传入 slot_id。",
                "请传入 slot_id 进行槽位文献检索，或迁移至 manuscript/ 后使用全文文献检索。",
                status_code=422,
            )
        if doc is None and (root / DEFAULT_OUTLINE_PATH).is_file():
            raise ApiError(
                "ERR_SLOT_CONTEXT",
                "当前仅检测到旧版大纲 prewrite/outline.yaml，检索必须传入 slot_id。",
                "请传入 slot_id 进行槽位白名单检索。",
                status_code=422,
            )
        if body.scope == "slot":
            raise ApiError(
                "ERR_SLOT_CONTEXT",
                "scope='slot' 时必须提供 slot_id。",
                "请传入 slot_id 或切换为 workspace / selected / section。",
                status_code=422,
            )

        requested = None if body.allowed_refs is None else list(dict.fromkeys(body.allowed_refs))
        effective_scope: Literal["workspace", "selected", "section"]
        if body.scope is not None:
            effective_scope = body.scope
        elif requested is not None:
            effective_scope = "selected"
        elif body.section_id is not None:
            effective_scope = "section"
        else:
            effective_scope = "workspace"

        if effective_scope == "section" and body.section_id is None:
            raise ApiError(
                "ERR_REQUEST_INVALID",
                "按章节检索时必须提供 section_id。",
                "请选择要检索的章节或改用全部文献范围。",
                status_code=422,
            )

        index_status = inspect_search_index(root)
        all_refs = (
            [ref.cite_key for ref in list_references(root)]
            if index_status.state != "uninitialized"
            else []
        )
        all_ref_set = set(all_refs)

        section_cited_refs: list[str] = []
        if body.section_id is not None:
            if doc is None:
                raise ApiError(
                    "ERR_DOC_SECTION_NOT_FOUND",
                    f"未找到章节：{body.section_id!r}。",
                    "当前工作区尚未创建文稿章节。",
                    status_code=404,
                    details={"section_id": body.section_id},
                )
            section_cited_refs = _extract_section_refs(doc, body.section_id, all_ref_set)

        pool = list(section_cited_refs) if effective_scope == "section" else list(all_refs)

        if effective_scope == "selected" and requested is None:
            requested = []
        if requested is None:
            applied = list(pool)
            ignored_refs: list[str] = []
        else:
            pool_set = set(pool)
            applied = [key for key in requested if key in pool_set]
            ignored_refs = sorted(set(requested) - pool_set)

        def _empty_payload(
            status_reason: str,
            *,
            missing_refs: list[str] | None = None,
        ) -> dict[str, object]:
            return {
                "ok": True,
                "slot_id": None,
                "scope": effective_scope,
                "section_id": body.section_id,
                "query": body.query,
                "top_k": body.top_k,
                "slot_whitelist": pool,
                "requested_allowed_refs": requested,
                "ignored_allowed_refs": ignored_refs,
                "narrowed_by_client": requested is not None,
                "applied_whitelist": [],
                "section_cited_refs": section_cited_refs,
                "missing_pdf_refs": missing_refs or [],
                "unindexed_pdf_refs": index_status.unindexed_pdf_refs,
                "stale_pdf_refs": index_status.stale_pdf_refs,
                "index_state": index_status.state,
                "status_reason": status_reason,
                "total_hits": 0,
                "vector_candidates": 0,
                "fts_candidates": 0,
                "hits": [],
            }

        if not all_refs:
            return _empty_payload("no_references")
        if effective_scope == "section" and not section_cited_refs:
            return _empty_payload("no_section_refs")
        if not applied:
            return _empty_payload(
                "no_selected_refs" if not ignored_refs else "missing_selected_refs"
            )

        missing_set = set(index_status.missing_pdf_refs)
        missing_in_scope = [key for key in applied if key in missing_set]
        searchable = [key for key in applied if key not in missing_set]
        if not searchable:
            return _empty_payload("no_valid_pdf", missing_refs=missing_in_scope)

        response = runtime.search(
            body.query,
            allowed_refs=searchable,
            top_k=body.top_k,
            section_cited_refs=section_cited_refs,
        )
        unindexed_set = set(index_status.unindexed_pdf_refs)
        stale_set = set(index_status.stale_pdf_refs)
        scope_needs_reindex = any(k in unindexed_set or k in stale_set for k in searchable)
        if scope_needs_reindex or index_status.state == "stale":
            reason = "index_stale"
        elif response.hits:
            reason = "ok"
        else:
            reason = "no_hits"
        return {
            "ok": True,
            "slot_id": None,
            "scope": effective_scope,
            "section_id": body.section_id,
            "query": response.query,
            "top_k": body.top_k,
            "slot_whitelist": pool,
            "requested_allowed_refs": requested,
            "ignored_allowed_refs": ignored_refs,
            "narrowed_by_client": requested is not None,
            "applied_whitelist": response.applied_whitelist,
            "section_cited_refs": section_cited_refs,
            "missing_pdf_refs": missing_in_scope,
            "unindexed_pdf_refs": index_status.unindexed_pdf_refs,
            "stale_pdf_refs": index_status.stale_pdf_refs,
            "index_state": index_status.state,
            "status_reason": reason,
            "total_hits": len(response.hits),
            "vector_candidates": response.vector_candidates,
            "fts_candidates": response.fts_candidates,
            "hits": [asdict(hit) for hit in response.hits],
        }

    return router


__all__ = ["IndexRequest", "SearchRequest", "search_router"]
