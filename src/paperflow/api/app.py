"""FastAPI application for the local workbench."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from paperflow import __version__
from paperflow.agents.tasks import TaskManager
from paperflow.api.agent import agent_router, is_agent_job_control
from paperflow.api.annotations import annotations_router
from paperflow.api.assets import assets_router
from paperflow.api.audit import audit_router
from paperflow.api.audits import audits_router
from paperflow.api.binding import (
    WorkspaceBinding,
    host_header_allowed,
    origin_allowed,
)
from paperflow.api.document import document_router
from paperflow.api.errors import ApiError, apply_response_headers, install_error_handlers
from paperflow.api.events import events_router
from paperflow.api.figures import figures_router
from paperflow.api.jobs import JobManager
from paperflow.api.metrics import metrics_router
from paperflow.api.migrations import migrations_router
from paperflow.api.models import (
    BaselineApproval,
    HealthResponse,
    SlotResponse,
    SlotsResponse,
    WorkspaceSnapshot,
)
from paperflow.api.rebuttal import rebuttal_router
from paperflow.api.refs import refs_router
from paperflow.api.review import review_router
from paperflow.api.search import search_router
from paperflow.api.search_runtime import SearchRuntime
from paperflow.api.static import install_spa
from paperflow.api.tasks import is_v2_task_abort, is_v2_task_permission, tasks_router
from paperflow.api.views import slot_snapshot, slots_snapshot, workspace_snapshot
from paperflow.api.worktrees import worktrees_router
from paperflow.audit_async import AuditManager, annotation_bookkeeping, audit_evidence_versions
from paperflow.core.db_migrate import (
    database_maintenance_pending,
    recover_interrupted_db_migration,
)
from paperflow.core.doctor import run_doctor
from paperflow.core.events import WorkspaceEventBus
from paperflow.core.models import DoctorResponse
from paperflow.drafting import DocumentError, load_document
from paperflow.engines.outline import (
    DEFAULT_OUTLINE_BASELINE_PATH,
    OutlineCompileError,
    compile_outline,
    preview_outline_protection,
    read_outline_baseline,
    write_outline_baseline,
)
from paperflow.metrics import recover_metrics_projection
from paperflow.worktree import recover_pending_publish


def _binding(request: Request) -> WorkspaceBinding:
    value = request.app.state.binding
    if not isinstance(value, WorkspaceBinding):  # pragma: no cover - wiring guard
        raise RuntimeError("The application is missing its workspace binding.")
    return value


async def _unload_idle_model(runtime: SearchRuntime) -> None:
    while True:
        await asyncio.sleep(5)
        await asyncio.to_thread(runtime.maybe_unload)


def _sample_workspace_doc_state(workspace: Path) -> tuple[str | None, str | None]:
    try:
        state = load_document(workspace)
        return state.doc_sha256, state.head_commit
    except DocumentError:
        return None, None


def _deprecated_replacement(path: str, method: str) -> str | None:
    if path == "/api/slots":
        return "/api/document"
    if path.startswith("/api/slots/") and path.endswith("/expand"):
        return "/api/tasks"
    if path.startswith("/api/slots/") and path.endswith("/expand/latest"):
        return "/api/tasks"
    if path.startswith("/api/slots/") and path.count("/") == 3:
        return "/api/document/sections/{section_id}"
    if path == "/api/outline/baseline":
        return "/api/worktrees/{task_id}/accept" if method == "POST" else "/api/worktrees"
    if path.startswith("/api/agent/jobs/") and path.endswith("/confirm"):
        return "/api/worktrees/{task_id}/accept"
    if path == "/api/assets":
        return "/api/metrics/tables"
    if path == "/api/assets/register":
        return "/api/metrics/import"
    if path.startswith("/api/assets/"):
        return "/api/metrics/tables/{table_id}"
    return None


def create_app(
    workspace: str | Path | None = None,
    *,
    port: int = 8765,
    dist_dir: Path | None = None,
    offline: bool = False,
    papilot_source: str | Path | None = None,
    desktop_mode: bool = False,
) -> FastAPI:
    """Build the workbench app with a workspace bound at construction time."""

    binding = WorkspaceBinding.create(workspace, port=port)
    runtime = SearchRuntime(binding.workspace, offline=offline)
    jobs = JobManager()
    event_bus = WorkspaceEventBus(binding.workspace)
    audit_manager = AuditManager(binding.workspace, event_bus)
    task_manager = TaskManager(
        binding.workspace, event_bus, on_diff_ready=audit_manager.schedule_candidate
    )
    last_doc_state: list[tuple[str | None, str | None]] = [
        _sample_workspace_doc_state(binding.workspace)
    ]
    last_evidence: tuple[dict[str, str], str | None] | None = None
    with annotation_bookkeeping():
        last_evidence = audit_evidence_versions(binding.workspace)

    def _refresh_known_doc_state() -> None:
        last_doc_state[0] = _sample_workspace_doc_state(binding.workspace)

    def _check_external_changes() -> None:
        nonlocal last_evidence
        with event_bus.barrier():
            if database_maintenance_pending(binding.workspace):
                return
            current = _sample_workspace_doc_state(binding.workspace)
            evidence = audit_evidence_versions(binding.workspace)
            paths: list[str] = []
            if current != last_doc_state[0]:
                last_doc_state[0] = current
                paths.extend([
                    "/api/document", "/api/document/outline",
                    "/api/document/history", "/api/annotations",
                ])
            evidence_changed = evidence != last_evidence
            if paths or evidence_changed:
                last_evidence = evidence
                paths.append("/api/audit/annotations")
                event_bus.publish_invalidated(paths)
                audit_manager.schedule_debounced(delay_seconds=0.01 if evidence_changed else None)

    async def _watch_external_changes() -> None:
        while True:
            await asyncio.sleep(1.5)
            with annotation_bookkeeping():
                await asyncio.to_thread(_check_external_changes)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        recover_interrupted_db_migration(binding.workspace)
        with suppress(Exception):
            if not database_maintenance_pending(binding.workspace):
                recover_metrics_projection(binding.workspace)
        with suppress(Exception):
            if (binding.workspace / ".git").exists():
                recover_pending_publish(binding.workspace)
        with suppress(Exception):
            task_manager.recover_stale_tasks()
        _refresh_known_doc_state()
        idle_task = asyncio.create_task(_unload_idle_model(runtime))
        watch_task = asyncio.create_task(_watch_external_changes())
        try:
            yield
        finally:
            watch_task.cancel()
            idle_task.cancel()
            with suppress(asyncio.CancelledError):
                await watch_task
            with suppress(asyncio.CancelledError):
                await idle_task
            event_bus.close_all()
            audit_manager.shutdown()
            task_manager.shutdown()
            jobs.shutdown()
            runtime.close()

    app = FastAPI(
        title="PaperFlow Web",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.binding = binding
    app.state.search_runtime = runtime
    app.state.jobs = jobs
    app.state.event_bus = event_bus
    app.state.task_manager = task_manager
    app.state.audit_manager = audit_manager
    app.state.offline = offline
    app.state.started_at = time.monotonic()
    install_error_handlers(app)

    @app.middleware("http")
    async def _local_guard(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response: Response
        host = request.headers.get("host", "")
        if not host_header_allowed(host):
            response = JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error_code": "ERR_HOST_FORBIDDEN",
                    "message": "This server only accepts loopback Host headers.",
                    "hint": "Open http://127.0.0.1:<port>/ from this machine.",
                },
            )
        elif not origin_allowed(
            request.headers.get("origin"), scheme=request.scope["scheme"], host=host
        ):
            response = JSONResponse(
                status_code=403,
                content={
                    "ok": False,
                    "error_code": "ERR_ORIGIN_FORBIDDEN",
                    "message": "Cross-origin requests are not allowed.",
                    "hint": "Use the workbench page served from this server.",
                },
            )
        elif database_maintenance_pending(binding.workspace) and (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            or request.url.path.startswith("/api/audit/")
        ):
            response = JSONResponse(
                status_code=409,
                content={
                    "ok": False,
                    "error_code": "ERR_DB_MIGRATION_BUSY",
                    "message": "请在数据库维护完成后重试。",
                    "hint": "维护未完成时请关闭工作台并验证数据库与迁移备份。",
                },
            )
        elif desktop_mode and request.method not in {"GET", "HEAD", "OPTIONS"}:
            if jobs.try_begin_write(
                allow_paused=is_agent_job_control(request)
                or is_v2_task_abort(request)
                or is_v2_task_permission(request)
            ):
                try:
                    response = await call_next(request)
                finally:
                    jobs.end_write()
            else:
                response = JSONResponse(
                    status_code=409,
                    content={
                        "ok": False,
                        "error_code": "ERR_WORKSPACE_SWITCH_PENDING",
                        "message": "工作区正在切换或关闭。暂时无法提交修改。",
                    },
                )
        else:
            response = await call_next(request)
        replacement = _deprecated_replacement(request.url.path, request.method)
        if replacement is not None and response.status_code < 500:
            response.headers["Deprecation"] = "true"
            response.headers["X-PaperFlow-Replaced-By"] = replacement
        return apply_response_headers(response)

    @app.get("/api/health", response_model=HealthResponse)
    def health(request: Request) -> HealthResponse:
        uptime = time.monotonic() - float(request.app.state.started_at)
        return HealthResponse(
            version=__version__,
            workspace=str(_binding(request).workspace),
            uptime_seconds=round(uptime, 3),
        )

    @app.get("/api/workspace", response_model=WorkspaceSnapshot)
    def get_workspace(request: Request) -> WorkspaceSnapshot:
        return workspace_snapshot(_binding(request))

    @app.get("/api/slots", response_model=SlotsResponse)
    def slots(request: Request) -> SlotsResponse:
        return slots_snapshot(_binding(request))

    @app.get("/api/slots/{slot_id}", response_model=SlotResponse)
    def slot(request: Request, slot_id: str) -> SlotResponse:
        if not slot_id.strip() or "/" in slot_id or "\\" in slot_id:
            raise ApiError(
                "ERR_SLOT_ID_INVALID",
                "Slot ids must be non-empty and cannot contain path separators.",
                "Use a slot id returned by GET /api/slots.",
                status_code=422,
            )
        return SlotResponse(slot=slot_snapshot(_binding(request), slot_id))

    @app.post("/api/outline/compile")
    def compile_current_outline() -> dict[str, object]:
        return compile_outline(binding.workspace).to_dict()

    @app.get("/api/outline/baseline")
    def preview_baseline() -> dict[str, object]:
        root = binding.workspace
        draft_file, protected, protected_hash = preview_outline_protection(root)
        baseline_path = root / DEFAULT_OUTLINE_BASELINE_PATH
        approved_hash = None
        try:
            _, baseline = read_outline_baseline(root)
            approved_hash = baseline.protected_text_sha256
        except OutlineCompileError as exc:
            if exc.code != "ERR_OUTLINE_BASELINE_MISSING":
                raise
        return {
            "ok": True,
            "draft_file": str(draft_file),
            "baseline_path": str(baseline_path),
            "protected_text": protected,
            "protected_text_sha256": protected_hash,
            "approved_protected_text_sha256": approved_hash,
        }

    @app.post("/api/outline/baseline")
    def approve_baseline(
        request: Request, approval: BaselineApproval | None = None
    ) -> dict[str, object]:
        if (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            != "application/json"
            or approval is None
            or approval.confirm != "REFRESH"
            or not approval.force
            or not approval.draft_file
            or approval.protected_text_sha256 is None
        ):
            raise ApiError(
                "ERR_BASELINE_CONFIRMATION_REQUIRED",
                "Baseline approval requires REFRESH, force, the previewed draft and its hash.",
                "请先预览保护区并输入 REFRESH 确认。",
            )
        path, baseline = write_outline_baseline(
            binding.workspace,
            force=approval.force,
            expected_protected_text_sha256=approval.protected_text_sha256,
            expected_draft_file=approval.draft_file,
        )
        return {
            "ok": True,
            "baseline_path": str(path),
            "baseline": baseline.model_dump(mode="json"),
        }

    @app.get("/api/doctor")
    def doctor(strict: bool = False) -> DoctorResponse:
        report = run_doctor(
            binding.workspace, strict=strict, desktop=desktop_mode, papilot_source=papilot_source,
        )
        return DoctorResponse.model_validate({
            "ok": True, **asdict(report), "passed": report.ok, "exit_code": report.exit_code,
        })

    app.include_router(events_router(event_bus))
    app.include_router(
        document_router(
            binding,
            event_bus,
            on_document_mutated=_refresh_known_doc_state,
            audit_manager=audit_manager,
        )
    )
    app.include_router(
        worktrees_router(
            binding,
            event_bus,
            task_manager,
            on_document_mutated=_refresh_known_doc_state,
            audit_manager=audit_manager,
        )
    )
    app.include_router(tasks_router(event_bus, task_manager))
    app.include_router(metrics_router(binding, event_bus, task_manager))
    app.include_router(figures_router(binding, event_bus))
    app.include_router(audit_router(binding, event_bus, audit_manager))
    app.include_router(annotations_router(binding, event_bus, task_manager))
    app.include_router(
        refs_router(binding, event_bus=event_bus, audit_manager=audit_manager)
    )
    app.include_router(search_router(binding, runtime, jobs))
    app.include_router(
        assets_router(binding, event_bus=event_bus, audit_manager=audit_manager)
    )
    app.include_router(audits_router(binding, desktop_mode=desktop_mode))
    app.include_router(review_router(binding))
    app.include_router(agent_router(binding, jobs, desktop_mode=desktop_mode))
    app.include_router(migrations_router(binding, jobs, papilot_source))
    app.include_router(rebuttal_router(binding, jobs))
    install_spa(app, dist_dir)
    return app


__all__ = ["create_app"]
