"""R4 FastAPI routes reusing the R1-R3 rebuttal engines."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import Job, JobConflict, JobManager
from paperflow.core.models import (
    MigrationReport,
    RebuttalAnchorInput,
    RebuttalItemInput,
    RebuttalItemUpdate,
    RebuttalLetterMode,
    RebuttalLocationConfirmInput,
    RebuttalNumber,
    RebuttalRoundInput,
    RebuttalText,
    RebuttalTreatment,
)
from paperflow.engines import rebuttal
from paperflow.engines.rebuttal_diff import preview_versions

_DIFF_KIND = "rebuttal_diff"
_REFRESH_KIND = "rebuttal_refresh"
_ARTIFACT_MEDIA_TYPES = {
    "original_pdf": "application/pdf",
    "revised_pdf": "application/pdf",
    "changes_pdf": "application/pdf",
    "changes_tex": "text/plain; charset=utf-8",
    "revised_synctex": "application/gzip",
    "revised_recorder": "text/plain; charset=utf-8",
}
ArtifactKey = Literal[
    "original_pdf",
    "revised_pdf",
    "changes_tex",
    "changes_pdf",
    "revised_synctex",
    "revised_recorder",
]


class _StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RoundItemCreateBody(_StrictBody):
    reviewer: RebuttalText
    order: RebuttalNumber
    comment: RebuttalText
    reply: StrictStr = ""
    treatment: RebuttalTreatment = RebuttalTreatment.EXPLAIN_ONLY
    anchors: list[RebuttalAnchorInput] = Field(default_factory=list)


class DiffBuildBody(_StrictBody):
    migration_id: UUID
    base_ref: RebuttalText
    revised_ref: RebuttalText


class LocationRefreshBody(_StrictBody):
    run_id: UUID
    force: StrictBool = False


class LetterExportBody(_StrictBody):
    mode: RebuttalLetterMode
    run_id: UUID | None = None


class AssignDraftBody(_StrictBody):
    item_id: UUID
    expected_version: RebuttalNumber
    mode: Literal["replace", "append"] = "replace"


def _require_json(request: Request) -> None:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(
            "ERR_REBUTTAL_CONTENT_TYPE",
            "Use application/json for rebuttal write requests.",
            status_code=415,
        )


def rebuttal_router(binding: WorkspaceBinding, jobs: JobManager) -> APIRouter:
    router = APIRouter(prefix="/api/rebuttal", tags=["rebuttal"])
    root = binding.workspace
    migrations_dir = root / ".paperflow" / "migrations"

    @router.get("/options")
    def options() -> dict[str, object]:
        handoffs: list[dict[str, object]] = []
        if migrations_dir.is_dir():
            for path in migrations_dir.glob("*.json"):
                try:
                    report = MigrationReport.model_validate_json(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if report.latex_source_of_truth and report.handoff_commit:
                    handoffs.append(
                        {
                            "migration_id": str(report.migration_id),
                            "created_at": report.created_at.isoformat(),
                            "branch": report.branch,
                            "submission_dir": report.submission_dir,
                            "handoff_commit": report.handoff_commit,
                        }
                    )
        handoffs.sort(key=lambda entry: str(entry["created_at"]), reverse=True)
        return {
            "ok": True,
            "migrations": handoffs,
            "last_diff_job": jobs.latest(_DIFF_KIND),
            "last_refresh_job": jobs.latest(_REFRESH_KIND),
        }

    @router.get("/rounds")
    def list_rounds() -> dict[str, object]:
        return {
            "ok": True,
            "rounds": [r.model_dump(mode="json") for r in rebuttal.list_rounds(root)],
        }

    @router.post("/rounds", dependencies=[Depends(_require_json)])
    def create_round(body: RebuttalRoundInput) -> dict[str, object]:
        return {"ok": True, "round": rebuttal.create_round(root, body).model_dump(mode="json")}

    @router.get("/rounds/{round_id}/items")
    def list_items(round_id: UUID) -> dict[str, object]:
        return {
            "ok": True,
            "items": [item.model_dump(mode="json") for item in rebuttal.list_items(root, round_id)],
        }

    @router.post("/rounds/{round_id}/items", dependencies=[Depends(_require_json)])
    def add_item(round_id: UUID, body: RoundItemCreateBody) -> dict[str, object]:
        payload = RebuttalItemInput(
            round_id=round_id,
            reviewer=body.reviewer,
            order=body.order,
            comment=body.comment,
            reply=body.reply,
            treatment=body.treatment,
            anchors=body.anchors,
        )
        return {"ok": True, "item": rebuttal.add_item(root, payload).model_dump(mode="json")}

    @router.get("/items/{item_id}")
    def show_item(item_id: UUID) -> dict[str, object]:
        return {"ok": True, "item": rebuttal.show_item(root, item_id).model_dump(mode="json")}

    @router.patch("/items/{item_id}", dependencies=[Depends(_require_json)])
    def update_item(item_id: UUID, body: RebuttalItemUpdate) -> dict[str, object]:
        return {
            "ok": True,
            "item": rebuttal.update_item(root, item_id, body).model_dump(mode="json"),
        }

    @router.get("/items/{item_id}/history")
    def item_history(item_id: UUID) -> dict[str, object]:
        return {
            "ok": True,
            "history": [h.model_dump(mode="json") for h in rebuttal.item_history(root, item_id)],
        }

    @router.get("/rounds/{round_id}/runs")
    def list_runs(round_id: UUID) -> dict[str, object]:
        runs = [r.model_dump(mode="json") for r in rebuttal.list_diffs(root, round_id)]
        return {
            "ok": True,
            "runs": runs,
            "last_diff_job": jobs.latest(_DIFF_KIND, exclusive_key=f"{_DIFF_KIND}:{round_id}"),
        }

    @router.post("/versions/preview", dependencies=[Depends(_require_json)])
    def preview(body: DiffBuildBody) -> dict[str, object]:
        result = preview_versions(root, body.migration_id, body.base_ref, body.revised_ref)
        return {"ok": True, "versions": result.model_dump(mode="json")}

    @router.post("/rounds/{round_id}/diff", status_code=202, dependencies=[Depends(_require_json)])
    def start_diff(round_id: UUID, body: DiffBuildBody) -> dict[str, object]:
        def run_build(job: Job) -> dict[str, object]:
            job.log(f"开始构建双版本对比: {body.base_ref} -> {body.revised_ref}")
            report = rebuttal.build_diff(
                root,
                round_id,
                body.migration_id,
                body.base_ref,
                body.revised_ref,
            )
            serialized = report.model_dump(mode="json")
            if report.failure is not None:
                job.log(f"构建失败阶段: {report.failure.stage}")
                raise rebuttal.RebuttalError(
                    report.failure.code,
                    report.failure.message,
                    details={"run": serialized},
                )
            job.log(f"构建完成: {report.run_id}")
            return {"run": serialized}

        try:
            job = jobs.submit(_DIFF_KIND, run_build, exclusive_key=f"{_DIFF_KIND}:{round_id}")
        except JobConflict as exc:
            raise ApiError(
                "ERR_REBUTTAL_DIFF_BUSY",
                "A rebuttal diff build for this round is already queued or running.",
                status_code=409,
                details={"job_id": exc.job_id},
            ) from exc
        return {"ok": True, "job": job}

    @router.get("/runs/{run_id}")
    def show_run(run_id: UUID) -> dict[str, object]:
        return {"ok": True, "run": rebuttal.show_diff(root, run_id).model_dump(mode="json")}

    @router.get("/runs/{run_id}/logs")
    def read_run_log(run_id: UUID, path: str) -> dict[str, object]:
        content = rebuttal.read_diff_log(root, run_id, path)
        return {"ok": True, "run_id": str(run_id), "path": path, "content": content}

    @router.get("/runs/{run_id}/artifacts/{artifact_key}")
    def download_artifact(run_id: UUID, artifact_key: ArtifactKey) -> FileResponse:
        path = rebuttal.read_diff_artifact_path(root, run_id, artifact_key)
        return FileResponse(
            path,
            media_type=_ARTIFACT_MEDIA_TYPES[artifact_key],
            filename=path.name,
        )

    @router.get("/rounds/{round_id}/locations")
    def list_locations(
        round_id: UUID,
        run_id: UUID | None = None,
        include_stale: bool = True,
    ) -> dict[str, object]:
        views = rebuttal.list_locations(
            root,
            round_id,
            run_id=run_id,
            include_stale=include_stale,
        )
        return {
            "ok": True,
            "locations": [view.model_dump(mode="json") for view in views],
            "last_refresh_job": jobs.latest(
                _REFRESH_KIND, exclusive_key=f"{_REFRESH_KIND}:{round_id}"
            ),
        }

    @router.post(
        "/rounds/{round_id}/locations/refresh",
        status_code=202,
        dependencies=[Depends(_require_json)],
    )
    def start_refresh(round_id: UUID, body: LocationRefreshBody) -> dict[str, object]:
        def run_refresh(job: Job) -> dict[str, object]:
            job.log(f"开始刷新定位: run={body.run_id}")
            result = rebuttal.refresh_locations(
                root,
                round_id,
                body.run_id,
                force=body.force,
            )
            job.log(
                "定位刷新完成: "
                f"verified={result.summary.get('verified_line', 0)}, "
                f"page_only={result.summary.get('page_only', 0)}, "
                f"ambiguous={result.summary.get('ambiguous', 0)}, "
                f"unresolved={result.summary.get('unresolved', 0)}, "
                f"abandoned={result.summary.get('abandoned', 0)}"
            )
            return {"refresh": result.model_dump(mode="json")}

        try:
            job = jobs.submit(
                _REFRESH_KIND,
                run_refresh,
                exclusive_key=f"{_REFRESH_KIND}:{round_id}",
            )
        except JobConflict as exc:
            raise ApiError(
                "ERR_REBUTTAL_LOC_BUSY",
                "A location refresh for this round is already queued or running.",
                status_code=409,
                details={"job_id": exc.job_id},
            ) from exc
        return {"ok": True, "job": job}

    @router.post(
        "/rounds/{round_id}/locations/confirm",
        dependencies=[Depends(_require_json)],
    )
    def confirm_location(round_id: UUID, body: RebuttalLocationConfirmInput) -> dict[str, object]:
        view = rebuttal.confirm_location(root, round_id, body)
        return {"ok": True, "location": view.model_dump(mode="json")}

    @router.get("/rounds/{round_id}/exports")
    def list_exports(round_id: UUID) -> dict[str, object]:
        exports = rebuttal.list_exports(root, round_id)
        return {"ok": True, "exports": [ex.model_dump(mode="json") for ex in exports]}

    @router.post("/rounds/{round_id}/exports", dependencies=[Depends(_require_json)])
    def export_letter(round_id: UUID, body: LetterExportBody) -> dict[str, object]:
        record = rebuttal.export_letter(
            root,
            round_id,
            body.mode,
            run_id=body.run_id,
        )
        return {"ok": True, "export": record.model_dump(mode="json")}

    @router.get("/exports/{export_id}")
    def show_export(export_id: UUID) -> dict[str, object]:
        return {"ok": True, "export": rebuttal.show_export(root, export_id).model_dump(mode="json")}

    @router.get("/exports/{export_id}/download")
    def download_export(export_id: UUID) -> FileResponse:
        record, path = rebuttal.read_export_markdown_path(root, export_id)
        return FileResponse(
            path,
            media_type="text/markdown; charset=utf-8",
            filename=f"rebuttal-{record.mode.value}-{record.export_id}.md",
        )

    @router.get("/drafts")
    def list_drafts(
        status: Literal["unlinked", "linked", "conflict_preserved"] | None = None,
    ) -> dict[str, object]:
        drafts = rebuttal.list_rebuttal_drafts(root, status=status)
        return {"ok": True, "drafts": [d.model_dump(mode="json") for d in drafts]}

    @router.post("/drafts/{draft_id}/assign", dependencies=[Depends(_require_json)])
    def assign_draft(draft_id: str, body: AssignDraftBody) -> dict[str, object]:
        draft_rec, item_rec = rebuttal.assign_rebuttal_draft(
            root,
            draft_id,
            item_id=body.item_id,
            expected_version=body.expected_version,
            mode=body.mode,
        )
        return {
            "ok": True,
            "draft": draft_rec.model_dump(mode="json"),
            "item": item_rec.model_dump(mode="json"),
        }

    return router


__all__ = ["rebuttal_router"]
