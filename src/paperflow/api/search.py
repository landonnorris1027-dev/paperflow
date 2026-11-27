"""HTTP adapters for index jobs and slot-bound hybrid search."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import JobManager
from paperflow.api.search_runtime import SearchRuntime
from paperflow.engines.outline import (
    DEFAULT_OUTLINE_PATH,
    OutlineError,
    load_outline,
)

SlotId = Annotated[
    str,
    StringConstraints(min_length=1, strip_whitespace=True, pattern=r"^[^/\\]+$"),
]
QueryText = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]
RefKey = Annotated[str, StringConstraints(min_length=1, strip_whitespace=True)]


class IndexRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = False


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot_id: SlotId
    query: QueryText
    allowed_refs: list[RefKey] | None = None
    top_k: int = Field(default=5, ge=1, le=15)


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
        requested = None if body.allowed_refs is None else list(dict.fromkeys(body.allowed_refs))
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
            "query": response.query,
            "top_k": body.top_k,
            "slot_whitelist": whitelist,
            "requested_allowed_refs": requested,
            "ignored_allowed_refs": ignored,
            "narrowed_by_client": requested is not None,
            "applied_whitelist": response.applied_whitelist,
            "vector_candidates": response.vector_candidates,
            "fts_candidates": response.fts_candidates,
            "hits": [asdict(hit) for hit in response.hits],
        }

    return router


__all__ = ["IndexRequest", "SearchRequest", "search_router"]
