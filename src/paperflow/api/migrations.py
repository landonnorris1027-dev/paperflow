"""Web entry points for the F1 migration checklist and its local reports."""

from pathlib import Path
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

from paperflow.api.binding import WorkspaceBinding
from paperflow.api.errors import ApiError
from paperflow.api.jobs import Job, JobConflict, JobManager
from paperflow.core.models import MigrationReport, PapilotLoadCheck
from paperflow.engines.migrator import MigrationError, run_migration

_KIND = "migration"
_CONFIRM = "FORCE"


class MigrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch: str
    template: str
    force: StrictBool = False
    confirm: str | None = None


def _unconfigured_papilot(_root: Path, _main: str) -> PapilotLoadCheck:
    return PapilotLoadCheck(
        ok=False, method="unavailable", detail="Start pf web serve with --papilot-source."
    )


def migrations_router(
    binding: WorkspaceBinding, jobs: JobManager, papilot_source: str | Path | None
) -> APIRouter:
    router = APIRouter(prefix="/api/migrations", tags=["migrations"])
    root = binding.workspace
    source = Path(papilot_source).expanduser().resolve() if papilot_source is not None else None
    templates = root / "templates"
    records = root / ".paperflow" / "migrations"

    def template_path(name: str) -> Path:
        path = templates / name
        if (
            Path(name).name != name or "/" in name or "\\" in name
            or Path(name).suffix.lower() != ".tex"
            or not path.is_file() or path.resolve() != path
        ):
            raise MigrationError(
                "ERR_MIGRATION_TEMPLATE", f"Unknown migration template: {name}",
                "Choose a .tex file from the workspace templates directory.",
            )
        return path

    def read_report(migration_id: UUID) -> MigrationReport:
        path = records / f"{migration_id}.json"
        if path.resolve() != path or not path.is_file():
            raise ApiError(
                "ERR_MIGRATION_NOT_FOUND", "Migration report not found.", status_code=404
            )
        try:
            report = MigrationReport.model_validate_json(path.read_text(encoding="utf-8"))
            if report.migration_id != migration_id:
                raise ValueError("Migration ID does not match report filename")
        except (OSError, ValueError, ValidationError) as exc:
            raise ApiError(
                "ERR_MIGRATION_REPORT", "Migration report is unreadable or invalid.",
                status_code=422,
            ) from exc
        return report

    @router.get("/options")
    def options() -> dict[str, object]:
        choices = []
        for candidate in sorted(templates.glob("*")):
            try:
                template_path(candidate.name)
            except MigrationError:
                continue
            choices.append(candidate.name)
        return {
            "ok": True, "templates": choices, "papilot_source_bound": source is not None,
            "force_confirmation": _CONFIRM, "last_job": jobs.latest(_KIND),
        }

    @router.post("", status_code=202)
    def start(body: MigrationRequest) -> dict[str, object]:
        if body.force and body.confirm != _CONFIRM:
            raise ApiError(
                "ERR_MIGRATION_CONFIRMATION_REQUIRED", f"Force requires confirmation {_CONFIRM}."
            )

        def migrate(job: Job) -> dict[str, object]:
            run = run_migration(
                root, branch=body.branch, template=template_path(body.template), force=body.force,
                papilot_source=source,
                papilot_probe=_unconfigured_papilot if source is None else None,
                log=job.log,
            )
            if not run.ok:
                code = run.report.failure_reasons[0].split(":", 1)[0]
                raise MigrationError(
                    code, "Migration checklist failed. Markdown remains the source of truth.",
                    "Inspect the migration report to locate the issues.", details=run.to_dict(),
                )
            return run.to_dict()

        try:
            return {"ok": True, "job": jobs.submit(_KIND, migrate, exclusive_key=_KIND)}
        except JobConflict as exc:
            raise ApiError(
                "ERR_MIGRATION_BUSY", "A migration is already queued or running.",
                status_code=409, details={"job_id": exc.job_id},
            ) from exc

    @router.get("")
    def history() -> dict[str, object]:
        summaries = []
        unreadable = []
        for path in records.glob("*.json"):
            try:
                migration_id = UUID(path.stem)
            except ValueError:
                continue
            try:
                report = read_report(migration_id)
            except ApiError:
                unreadable.append(str(migration_id))
                continue
            summaries.append({
                "migration_id": str(report.migration_id), "created_at": report.created_at,
                "branch": report.branch, "handoff_commit": report.handoff_commit,
                "markdown_source_of_truth": report.markdown_source_of_truth,
            })
        summaries.sort(key=lambda item: str(item["created_at"]), reverse=True)
        return {"ok": True, "migrations": summaries, "unreadable": sorted(unreadable)}

    @router.get("/{migration_id}")
    def detail(migration_id: UUID) -> dict[str, object]:
        return {"ok": True, "report": read_report(migration_id)}

    return router
